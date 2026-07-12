"""Upstream session pool: connect, catalog, invoke with per-server locks."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from meta_manager.audit.logger import AuditLogger
from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import CatalogStore, ToolRow
from meta_manager.config.models import McpConfig, ServerConfig, TransportType
from meta_manager.runtime.http_session import HttpSession, is_auth_failure
from meta_manager.runtime.ssrf import SsrfError, validate_outbound_url
from meta_manager.runtime.stdio_session import StdioSession

logger = logging.getLogger(__name__)

Upstream = StdioSession | HttpSession

# Errors that warrant reconnect + single retry
_TRANSPORT_MARKERS = (
    "closed",
    "disconnect",
    "connection reset",
    "broken pipe",
    "transport",
    "not connected",
    "cancelled",
    "timeout",
    "eof",
    "session",
)


def _looks_like_transport_error(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, ConnectionError, BrokenPipeError, OSError)):
        return True
    msg = str(exc).lower()
    return any(m in msg for m in _TRANSPORT_MARKERS)


class SessionPool:
    def __init__(
        self,
        store: CatalogStore,
        indexer: ToolIndexer,
        audit: AuditLogger,
        *,
        connect_concurrency: int = 8,
        auth_header_provider: Any | None = None,
        allow_private_urls: bool = True,
    ):
        self.store = store
        self.indexer = ToolIndexer() if indexer is None else indexer
        self.audit = audit
        self.connect_concurrency = connect_concurrency
        # async (server_id) -> "Bearer …" | None
        self.auth_header_provider = auth_header_provider
        self.allow_private_urls = allow_private_urls
        self._sessions: dict[str, Upstream] = {}
        self._locks: dict[str, asyncio.Lock] = {}  # connect / call exclusive for stdio
        self._call_sems: dict[str, asyncio.Semaphore] = {}  # HTTP concurrent tools/call
        self._http_max_inflight = 8
        self._config: McpConfig | None = None

    def _lock(self, server_id: str) -> asyncio.Lock:
        if server_id not in self._locks:
            self._locks[server_id] = asyncio.Lock()
        return self._locks[server_id]

    def _http_call_sem(self, server_id: str) -> asyncio.Semaphore:
        if server_id not in self._call_sems:
            self._call_sems[server_id] = asyncio.Semaphore(self._http_max_inflight)
        return self._call_sems[server_id]

    def _is_stdio(self, server_id: str) -> bool:
        if self._config and server_id in self._config.mcpServers:
            return self._config.mcpServers[server_id].transport == TransportType.STDIO
        sess = self._sessions.get(server_id)
        return isinstance(sess, StdioSession)

    async def _effective_config(self, server_id: str, cfg: ServerConfig) -> ServerConfig:
        """Merge vault OAuth token into HTTP headers when present."""
        if cfg.transport == TransportType.STDIO:
            return cfg
        if cfg.url:
            validate_outbound_url(cfg.url, allow_private=self.allow_private_urls)
        headers = dict(cfg.headers or {})
        if self.auth_header_provider is not None:
            try:
                auth = await self.auth_header_provider(server_id)
            except Exception:
                logger.debug("auth header provider failed for %s", server_id, exc_info=True)
                auth = None
            if auth:
                headers["Authorization"] = auth
        if headers == (cfg.headers or {}):
            return cfg
        return cfg.model_copy(update={"headers": headers})

    def _make_session(self, server_id: str, cfg: ServerConfig) -> Upstream:
        if cfg.transport == TransportType.STDIO:
            return StdioSession(server_id, cfg)
        return HttpSession(server_id, cfg)

    async def _connect_one(self, server_id: str, cfg: ServerConfig) -> None:
        try:
            cfg = await self._effective_config(server_id, cfg)
        except SsrfError as e:
            self.store.upsert_server(
                server_id,
                cfg.transport.value,
                "error",
                tool_count=0,
                last_error=str(e)[:500],
            )
            logger.warning("SSRF policy blocked %s: %s", server_id, e)
            return
        session = self._make_session(server_id, cfg)
        # Close previous under same logical slot
        old = self._sessions.get(server_id)
        if old is not None and old is not session:
            try:
                await old.close()
            except Exception:
                logger.debug("error closing old session %s", server_id, exc_info=True)
        self._sessions[server_id] = session
        try:
            await session.connect()
            tools_raw = await session.list_tools()
            tool_rows = [
                ToolRow(
                    id=f"{server_id}/{t['name']}",
                    server_id=server_id,
                    name=t["name"],
                    description=t.get("description") or "",
                    input_schema=t.get("inputSchema") or {},
                )
                for t in tools_raw
            ]
            self.store.upsert_server(
                server_id,
                cfg.transport.value,
                session.status,
                tool_count=len(tool_rows),
            )
            self.store.replace_tools(server_id, tool_rows)
        except BaseException as e:
            # ExceptionGroup (anyio) is BaseException, not Exception
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            status = getattr(session, "status", None) or "error"
            err = str(e)
            if is_auth_failure(e) or "401" in err or "Unauthorized" in err:
                status = "auth_required"
                session.status = status
                err = "HTTP 401 Unauthorized — OAuth or API token required"
            self.store.upsert_server(
                server_id,
                cfg.transport.value,
                status,
                tool_count=0,
                last_error=err[:500],
            )
            logger.warning("failed to connect %s: %s", server_id, e)

    async def load_config(self, config: McpConfig) -> None:
        """Connect all enabled servers (warm). Waits for inflight calls per server."""
        new_ids = set(config.enabled_servers().keys())
        for sid in list(self._sessions.keys()):
            if sid not in new_ids:
                async with self._lock(sid):
                    if sid in self._sessions:
                        await self._sessions[sid].close()
                        del self._sessions[sid]
                    self.store.remove_server(sid)

        self._config = config
        servers = config.enabled_servers()
        sem = asyncio.Semaphore(self.connect_concurrency)

        async def bounded(sid: str, cfg: ServerConfig) -> None:
            async with sem:
                async with self._lock(sid):
                    if sid in self._sessions:
                        await self._sessions[sid].close()
                    await self._connect_one(sid, cfg)

        await asyncio.gather(
            *[bounded(sid, cfg) for sid, cfg in servers.items()],
            return_exceptions=True,
        )
        self.indexer.rebuild_from_store(self.store)

    async def reload(self, config: McpConfig) -> None:
        await self.load_config(config)

    async def upsert_and_connect(self, server_id: str, cfg: ServerConfig) -> None:
        """Add or replace a single upstream and connect it (warm)."""
        if self._config is None:
            self._config = McpConfig(mcpServers={})
        self._config.mcpServers[server_id] = cfg
        async with self._lock(server_id):
            if server_id in self._sessions:
                await self._sessions[server_id].close()
            if not cfg.enabled:
                self.store.remove_server(server_id)
                self.indexer.rebuild_from_store(self.store)
                return
            await self._connect_one(server_id, cfg)
            self.indexer.rebuild_from_store(self.store)

    async def remove_server(self, server_id: str) -> None:
        async with self._lock(server_id):
            if server_id in self._sessions:
                await self._sessions[server_id].close()
                del self._sessions[server_id]
            self.store.remove_server(server_id)
            self.indexer.rebuild_from_store(self.store)
        if self._config and server_id in self._config.mcpServers:
            del self._config.mcpServers[server_id]

    async def ensure_ready(
        self, server_id: str, *, _holding_lock: bool = False
    ) -> Upstream:
        """Ensure upstream session is ready. Pass _holding_lock=True if caller owns lock."""
        session = self._sessions.get(server_id)
        if session is None:
            raise KeyError(f"Unknown server: {server_id}")
        if session.status == "ready" and session.session is not None:
            return session
        cfg = None
        if self._config and server_id in self._config.mcpServers:
            cfg = self._config.mcpServers[server_id]
        if cfg is None:
            raise RuntimeError(f"No config for server {server_id}")

        async def _reconnect() -> Upstream:
            # Double-check under lock
            sess = self._sessions.get(server_id)
            if sess is not None and sess.status == "ready" and sess.session is not None:
                return sess
            await self._connect_one(server_id, cfg)
            self.indexer.rebuild_from_store(self.store)
            sess = self._sessions[server_id]
            if sess.status != "ready":
                raise RuntimeError(
                    f"Server {server_id} not ready: {sess.last_error or sess.status}"
                )
            return sess

        if _holding_lock:
            return await _reconnect()
        async with self._lock(server_id):
            return await _reconnect()

    async def _invoke(
        self, session: Upstream, tool_name: str, arguments: dict[str, Any]
    ) -> Any:
        return await asyncio.wait_for(
            session.call_tool(tool_name, arguments),
            timeout=120,
        )

    def _normalize_result(self, result: Any) -> dict[str, Any]:
        content = []
        if hasattr(result, "content"):
            for block in result.content:
                if hasattr(block, "text"):
                    content.append({"type": "text", "text": block.text})
                else:
                    content.append({"type": "unknown", "raw": str(block)})
        is_error = bool(getattr(result, "isError", False))
        return {
            "content": content,
            "isError": is_error,
            "structuredContent": getattr(result, "structuredContent", None),
        }

    async def call_tool(
        self, tool_id: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        arguments = arguments or {}
        if "/" not in tool_id:
            raise ValueError("tool_id must be 'server/tool_name'")
        server_id, tool_name = tool_id.split("/", 1)
        t0 = time.perf_counter()
        ok = False
        error: str | None = None
        result_payload: Any = None
        try:
            if self._is_stdio(server_id):
                # ADR-003: serialize entire connect+call for stdio (single JSON-RPC stream)
                async with self._lock(server_id):
                    session = await self.ensure_ready(server_id, _holding_lock=True)
                    result = await self._invoke(session, tool_name, arguments)
            else:
                # HTTP: exclusive reconnect, then limited concurrent calls
                async with self._lock(server_id):
                    session = await self.ensure_ready(server_id, _holding_lock=True)
                async with self._http_call_sem(server_id):
                    result = await self._invoke(session, tool_name, arguments)
            result_payload = self._normalize_result(result)
            ok = not result_payload["isError"]
            if not ok:
                error = str(result_payload["content"])
            return result_payload
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            error = str(e)
            # Retry once only on transport/session failures (not tool isError / bad args)
            if not _looks_like_transport_error(e):
                raise RuntimeError(error) from e
            try:
                if self._is_stdio(server_id):
                    async with self._lock(server_id):
                        if self._config and server_id in self._config.mcpServers:
                            await self._connect_one(
                                server_id, self._config.mcpServers[server_id]
                            )
                            self.indexer.rebuild_from_store(self.store)
                        session = await self.ensure_ready(
                            server_id, _holding_lock=True
                        )
                        result = await self._invoke(session, tool_name, arguments)
                else:
                    async with self._lock(server_id):
                        if self._config and server_id in self._config.mcpServers:
                            await self._connect_one(
                                server_id, self._config.mcpServers[server_id]
                            )
                            self.indexer.rebuild_from_store(self.store)
                        session = await self.ensure_ready(
                            server_id, _holding_lock=True
                        )
                    async with self._http_call_sem(server_id):
                        result = await self._invoke(session, tool_name, arguments)
                result_payload = self._normalize_result(result)
                ok = not result_payload["isError"]
                if not ok:
                    error = str(result_payload["content"])
                return result_payload
            except BaseException as e2:
                if isinstance(e2, (KeyboardInterrupt, SystemExit)):
                    raise
                error = str(e2)
            raise RuntimeError(error) from e
        finally:
            duration_ms = (time.perf_counter() - t0) * 1000
            self.audit.log_call(
                server_id=server_id,
                tool_name=tool_name,
                tool_id=tool_id,
                duration_ms=duration_ms,
                ok=ok,
                error=error,
                args_keys=list(arguments.keys()),
            )

    async def close(self) -> None:
        for sid, session in list(self._sessions.items()):
            try:
                await asyncio.wait_for(session.close(), timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                logger.debug("timeout/error closing %s", sid, exc_info=True)
        self._sessions.clear()
