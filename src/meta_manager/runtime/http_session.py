"""HTTP / Streamable HTTP upstream MCP session."""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from meta_manager.config.models import ServerConfig, TransportType

logger = logging.getLogger(__name__)


def is_auth_failure(exc: BaseException) -> bool:
    """True if exception tree looks like HTTP 401 / OAuth required."""
    chunks: list[str] = []

    def walk(e: BaseException | None) -> None:
        if e is None:
            return
        chunks.append(str(e).lower())
        resp = getattr(e, "response", None)
        if resp is not None:
            chunks.append(str(getattr(resp, "status_code", "")))
            chunks.append(str(getattr(resp, "text", ""))[:200].lower())
        if isinstance(e, BaseExceptionGroup):
            for sub in e.exceptions:
                walk(sub)
        walk(getattr(e, "__cause__", None))
        walk(getattr(e, "__context__", None))

    walk(exc)
    blob = " ".join(chunks)
    needles = (
        "401",
        "unauthorized",
        "invalid_token",
        "authentication failed",
        "www-authenticate",
        "auth_required",
    )
    return any(n in blob for n in needles)


class HttpSession:
    def __init__(self, server_id: str, config: ServerConfig):
        self.server_id = server_id
        self.config = config
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self.status = "disconnected"
        self.last_error: str | None = None

    @property
    def session(self) -> ClientSession | None:
        return self._session

    def _headers(self) -> dict[str, str]:
        return dict(self.config.headers or {})

    async def _preflight(self, url: str, headers: dict[str, str]) -> None:
        """Detect 401 before opening a long-lived MCP stream (cleaner auth_required)."""
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "meta-manager", "version": "0.1.0"},
                        },
                    },
                    headers={
                        **headers,
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                )
                if resp.status_code == 401:
                    raise PermissionError(
                        f"HTTP 401 Unauthorized — OAuth or API token required "
                        f"({resp.headers.get('www-authenticate', '')[:200]})"
                    )
        except PermissionError:
            raise
        except Exception as e:
            # Network blips: let the real MCP client handle/report
            logger.debug("preflight non-fatal for %s: %s", url, e)

    async def connect(self) -> None:
        await self.close()
        assert self.config.url
        url = self.config.url
        headers = self._headers()
        stack = AsyncExitStack()
        try:
            await self._preflight(url, headers)
            if self.config.transport == TransportType.SSE:
                from mcp.client.sse import sse_client

                read, write = await stack.enter_async_context(
                    sse_client(url, headers=headers)
                )
            else:
                # Streamable HTTP (legacy streamablehttp_client still accepts headers)
                read, write, _get_session_id = await stack.enter_async_context(
                    streamablehttp_client(url, headers=headers or None)
                )
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._stack = stack
            self._session = session
            self.status = "ready"
            self.last_error = None
            logger.info("http server %s ready (%s)", self.server_id, url)
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            try:
                await stack.aclose()
            except Exception:
                pass
            self._stack = None
            self._session = None
            msg = str(e)
            if is_auth_failure(e):
                self.status = "auth_required"
                self.last_error = "HTTP 401 Unauthorized — OAuth or API token required"
            else:
                self.status = "error"
                self.last_error = msg[:500]
            logger.warning("http server %s failed: %s", self.server_id, e)
            raise

    async def list_tools(self) -> list[dict[str, Any]]:
        if not self._session:
            raise RuntimeError(f"Server {self.server_id} not connected")
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        max_pages = 50
        for _page in range(max_pages):
            result = await self._session.list_tools(cursor=cursor)
            for t in result.tools:
                schema = getattr(t, "inputSchema", None)
                if schema is None:
                    schema = getattr(t, "input_schema", {}) or {}
                tools.append(
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "inputSchema": schema,
                    }
                )
            cursor = getattr(result, "nextCursor", None) or getattr(
                result, "next_cursor", None
            )
            if not cursor:
                break
        else:
            logger.warning(
                "http %s list_tools hit max pages; catalog may be incomplete",
                self.server_id,
            )
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if not self._session:
            raise RuntimeError(f"Server {self.server_id} not connected")
        return await self._session.call_tool(name, arguments)

    async def close(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except BaseException:
                logger.debug("error closing http %s", self.server_id, exc_info=True)
        self._stack = None
        self._session = None
        if self.status not in ("error", "auth_required"):
            self.status = "disconnected"
