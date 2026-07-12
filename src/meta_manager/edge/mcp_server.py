"""Edge MCP server exposing meta-tools only."""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from mcp.server.fastmcp import Context, FastMCP

from meta_manager.audit.logger import AuditLogger
from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import CatalogStore
from meta_manager.config.models import AppSettings
from meta_manager.edge.rate_limit import (
    CALL_TOOL_LIMITER,
    CATALOG_LIMITER,
    MANAGE_LIMITER,
    principal_key,
    rate_limited_error,
)
from meta_manager.runtime.pool import SessionPool

if TYPE_CHECKING:
    from meta_manager.admin.service import AdminService

logger = logging.getLogger(__name__)


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode()).decode()


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        return int(data.get("o", 0))
    except Exception as e:
        raise ValueError(f"Invalid cursor: {e}") from e


def create_meta_mcp(
    pool: SessionPool,
    store: CatalogStore,
    indexer: ToolIndexer,
    settings: AppSettings,
    admin: AdminService | None = None,
    audit: AuditLogger | None = None,
) -> FastMCP:
    mcp = FastMCP(
        "meta-manager",
        instructions=(
            "Meta MCP Manager: search and invoke tools from many upstream MCP servers. "
            "Prefer search_tools → get_tool_schema → call_tool. "
            "Use manage_servers to create/update/delete upstreams; "
            "manage_auth for OAuth login/status/logout/refresh. "
            "OAuth flow: manage_servers(create) → if auth_required → manage_auth(login) "
            "→ open authorization_url → manage_auth(status)."
        ),
    )

    # Apply configured limits onto module-level limiters (env already seeded defaults)
    if settings.rate_call_tool > 0:
        CALL_TOOL_LIMITER.max_events = settings.rate_call_tool
        CALL_TOOL_LIMITER.window = settings.rate_window_seconds
    if settings.rate_manage > 0:
        MANAGE_LIMITER.max_events = settings.rate_manage
        MANAGE_LIMITER.window = settings.rate_window_seconds
    if settings.rate_catalog > 0:
        CATALOG_LIMITER.max_events = settings.rate_catalog
        CATALOG_LIMITER.window = settings.rate_window_seconds

    def _clamp_limit(limit: int | None) -> int:
        lim = limit if limit is not None else settings.page_default_limit
        return max(1, min(int(lim), settings.page_max_limit))

    def _actor(ctx: Context | None) -> dict[str, Any]:
        from meta_manager.edge.auth_context import resolve_auth_context

        auth = resolve_auth_context(ctx)
        return {
            "actor_type": auth.type,
            "actor_subject": auth.subject or "",
            "actor_client_id": auth.client_id,
            "scopes": list(auth.scopes or []),
        }

    def _record(
        *,
        meta_tool: str,
        t0: float,
        ok: bool,
        ctx: Context | None = None,
        args_keys: list[str] | None = None,
        error: str | None = None,
        error_code: str | None = None,
        rate_limited: bool = False,
        target_tool_id: str | None = None,
        target_server_id: str | None = None,
        manage_action: str | None = None,
        result_summary: str | None = None,
    ) -> None:
        if audit is None:
            return
        duration_ms = (time.perf_counter() - t0) * 1000
        actor = _actor(ctx)
        try:
            audit.log_meta(
                meta_tool=meta_tool,
                duration_ms=duration_ms,
                ok=ok,
                actor_type=actor["actor_type"],
                actor_subject=actor["actor_subject"],
                actor_client_id=actor["actor_client_id"],
                scopes=actor["scopes"],
                args_keys=args_keys,
                error=error,
                error_code=error_code,
                rate_limited=rate_limited,
                target_tool_id=target_tool_id,
                target_server_id=target_server_id,
                manage_action=manage_action,
                result_summary=result_summary,
            )
        except Exception:
            logger.debug("activity log failed", exc_info=True)

    def _check_catalog(tool: str, ctx: Context | None = None) -> dict[str, Any] | None:
        if settings.rate_catalog <= 0:
            return None
        from meta_manager.edge.auth_context import resolve_auth_context

        key = principal_key(resolve_auth_context(ctx))
        if not CATALOG_LIMITER.allow(f"catalog:{key}"):
            return rate_limited_error(
                tool=tool, retry_after=settings.rate_window_seconds
            )
        return None

    def _check_call(ctx: Context | None = None) -> dict[str, Any] | None:
        if settings.rate_call_tool <= 0:
            return None
        from meta_manager.edge.auth_context import resolve_auth_context

        key = principal_key(resolve_auth_context(ctx))
        if not CALL_TOOL_LIMITER.allow(f"call:{key}"):
            return rate_limited_error(
                tool="call_tool", retry_after=settings.rate_window_seconds
            )
        return None

    def _check_manage(ctx: Context | None = None) -> dict[str, Any] | None:
        if settings.rate_manage <= 0:
            return None
        from meta_manager.edge.auth_context import resolve_auth_context

        key = principal_key(resolve_auth_context(ctx))
        if not MANAGE_LIMITER.allow(f"manage:{key}"):
            return rate_limited_error(
                tool="manage_*", retry_after=settings.rate_window_seconds
            )
        return None

    @mcp.tool()
    def search_tools(
        query: str,
        top_k: int = 10,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Search the tool catalog by natural language or keywords. Returns top matches."""
        t0 = time.perf_counter()
        limited = _check_catalog("search_tools", ctx)
        if limited:
            _record(
                meta_tool="search_tools",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["query", "top_k"],
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        k = max(1, min(int(top_k), 50))
        hits = indexer.search(query, top_k=k)
        out = {
            "query": query,
            "results": [
                {
                    "tool_id": h.tool_id,
                    "server": h.server_id,
                    "name": h.name,
                    "description": h.description,
                    "score": h.score,
                }
                for h in hits
            ],
        }
        _record(
            meta_tool="search_tools",
            t0=t0,
            ok=True,
            ctx=ctx,
            args_keys=["query", "top_k"],
            result_summary=f"hits={len(hits)}",
        )
        return out

    @mcp.tool()
    def get_tool_schema(
        tool_id: str,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Get the full JSON schema for a tool. tool_id format: server/tool_name."""
        t0 = time.perf_counter()
        limited = _check_catalog("get_tool_schema", ctx)
        if limited:
            _record(
                meta_tool="get_tool_schema",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["tool_id"],
                target_tool_id=tool_id,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        row = store.get_tool(tool_id)
        if not row:
            out: dict[str, Any] = {"error": f"Unknown tool_id: {tool_id}"}
            _record(
                meta_tool="get_tool_schema",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["tool_id"],
                target_tool_id=tool_id,
                error=out["error"],
                error_code="not_found",
            )
            return out
        _record(
            meta_tool="get_tool_schema",
            t0=t0,
            ok=True,
            ctx=ctx,
            args_keys=["tool_id"],
            target_tool_id=tool_id,
            target_server_id=row.server_id,
            result_summary=f"schema={row.name}",
        )
        return {
            "tool_id": row.id,
            "server": row.server_id,
            "name": row.name,
            "description": row.description,
            "inputSchema": row.input_schema,
        }

    @mcp.tool()
    async def call_tool(
        tool_id: str,
        arguments: dict[str, Any] | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Invoke an upstream tool by tool_id (server/name) with JSON arguments."""
        t0 = time.perf_counter()
        args = arguments or {}
        arg_keys = list(args.keys())
        if settings.require_invoke_scope:
            from meta_manager.edge.auth_context import require_invoke

            denied = require_invoke(ctx)
            if denied:
                denied["tool_id"] = tool_id
                _record(
                    meta_tool="call_tool",
                    t0=t0,
                    ok=False,
                    ctx=ctx,
                    args_keys=arg_keys,
                    target_tool_id=tool_id,
                    error=denied.get("error_description") or denied.get("error"),
                    error_code=str(denied.get("error") or "insufficient_scope"),
                )
                return denied
        limited = _check_call(ctx)
        if limited:
            limited["tool_id"] = tool_id
            _record(
                meta_tool="call_tool",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=arg_keys,
                target_tool_id=tool_id,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        try:
            result = await pool.call_tool(tool_id, args)
            is_err = bool(result.get("isError"))
            out = {"ok": not is_err, "tool_id": tool_id, "result": result}
            if is_err:
                out["ok"] = False
                err = str(result.get("content"))[:500]
            else:
                err = None
            _record(
                meta_tool="call_tool",
                t0=t0,
                ok=not is_err,
                ctx=ctx,
                args_keys=arg_keys,
                target_tool_id=tool_id,
                error=err,
                error_code="upstream_error" if is_err else None,
                result_summary="isError" if is_err else "ok",
            )
            return {"ok": not is_err, "tool_id": tool_id, "result": result}
        except Exception as e:
            _record(
                meta_tool="call_tool",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=arg_keys,
                target_tool_id=tool_id,
                error=str(e),
                error_code="error",
            )
            return {"ok": False, "tool_id": tool_id, "error": str(e)}

    @mcp.tool()
    def list_servers(
        limit: int = 50,
        cursor: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Paginated list of upstream MCP servers (status, transport, tool counts)."""
        t0 = time.perf_counter()
        limited = _check_catalog("list_servers", ctx)
        if limited:
            _record(
                meta_tool="list_servers",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["limit", "cursor"],
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        lim = _clamp_limit(limit)
        offset = _decode_cursor(cursor)
        items, total = store.list_servers_page(offset=offset, limit=lim)
        next_off = offset + len(items)
        next_cursor = _encode_cursor(next_off) if next_off < total else None
        out = {
            "items": [
                {
                    "id": s.id,
                    "transport": s.transport,
                    "status": s.status,
                    "tool_count": s.tool_count,
                    "last_error": s.last_error,
                }
                for s in items
            ],
            "next_cursor": next_cursor,
            "total": total,
        }
        _record(
            meta_tool="list_servers",
            t0=t0,
            ok=True,
            ctx=ctx,
            args_keys=["limit", "cursor"],
            result_summary=f"page={len(items)} total={total}",
        )
        return out

    @mcp.tool()
    def list_tools(
        limit: int = 50,
        cursor: str | None = None,
        server: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Paginated list of catalog tools. Optional server filter. Prefer search_tools for discovery."""
        t0 = time.perf_counter()
        limited = _check_catalog("list_tools", ctx)
        if limited:
            _record(
                meta_tool="list_tools",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["limit", "cursor", "server"],
                target_server_id=server,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        lim = _clamp_limit(limit)
        offset = _decode_cursor(cursor)
        items, total = store.list_tools_page(
            offset=offset, limit=lim, server_id=server
        )
        next_off = offset + len(items)
        next_cursor = _encode_cursor(next_off) if next_off < total else None
        out = {
            "items": [
                {
                    "tool_id": t.id,
                    "server": t.server_id,
                    "name": t.name,
                    "description": t.description,
                }
                for t in items
            ],
            "next_cursor": next_cursor,
            "total": total,
            "server_filter": server,
        }
        _record(
            meta_tool="list_tools",
            t0=t0,
            ok=True,
            ctx=ctx,
            args_keys=["limit", "cursor", "server"],
            target_server_id=server,
            result_summary=f"page={len(items)} total={total}",
        )
        return out

    @mcp.tool()
    def stats(ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
        """Aggregate statistics: server counts, tool counts, health."""
        t0 = time.perf_counter()
        limited = _check_catalog("stats", ctx)
        if limited:
            _record(
                meta_tool="stats",
                t0=t0,
                ok=False,
                ctx=ctx,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        out = store.stats()
        _record(
            meta_tool="stats",
            t0=t0,
            ok=True,
            ctx=ctx,
            result_summary=f"servers={out.get('servers')} tools={out.get('tools')}",
        )
        return out

    @mcp.tool()
    async def manage_servers(
        action: str,
        server_id: str | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        url: str | None = None,
        headers: dict[str, str] | None = None,
        transport: str | None = None,
        enabled: bool | None = None,
        auth_client_id: str | None = None,
        auth_client_secret: str | None = None,
        auth_scopes: list[str] | None = None,
        cwd: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]  # injected by FastMCP
    ) -> dict[str, Any]:
        """Manage upstream MCP servers.

        Actions: create | update | delete | get | list | enable | disable | reload

        Create HTTP example:
          action=create, server_id=linear, url=https://mcp.linear.app/mcp

        Create stdio example:
          action=create, server_id=math, command=python, args=[\"server.py\"]

        OAuth remotes: create first; if runtime_status=auth_required, call manage_auth(login).
        Requires meta:admin scope.
        """
        t0 = time.perf_counter()
        arg_keys = ["action"]
        if server_id:
            arg_keys.append("server_id")
        if admin is None:
            out = {"ok": False, "error": "admin plane not configured"}
            _record(
                meta_tool="manage_servers",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=arg_keys,
                manage_action=action,
                target_server_id=server_id,
                error=out["error"],
                error_code="not_configured",
            )
            return out
        from meta_manager.edge.auth_context import require_admin

        denied = require_admin(ctx)
        if denied:
            _record(
                meta_tool="manage_servers",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=arg_keys,
                manage_action=action,
                target_server_id=server_id,
                error=denied.get("error_description") or denied.get("error"),
                error_code=str(denied.get("error") or "denied"),
            )
            return denied
        limited = _check_manage(ctx)
        if limited:
            _record(
                meta_tool="manage_servers",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=arg_keys,
                manage_action=action,
                target_server_id=server_id,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        result = await admin.manage_servers(
            action,
            server_id=server_id,
            command=command,
            args=args,
            env=env,
            url=url,
            headers=headers,
            transport=transport,
            enabled=enabled,
            auth_client_id=auth_client_id,
            auth_client_secret=auth_client_secret,
            auth_scopes=auth_scopes,
            cwd=cwd,
        )
        ok = bool(result.get("ok", True)) and "error" not in result
        _record(
            meta_tool="manage_servers",
            t0=t0,
            ok=ok,
            ctx=ctx,
            args_keys=arg_keys,
            manage_action=action,
            target_server_id=server_id or result.get("server_id"),
            error=None if ok else str(result.get("error")),
            error_code=None if ok else "error",
            result_summary=f"action={action}",
        )
        return result

    @mcp.tool()
    async def manage_auth(
        action: str,
        server_id: str,
        scopes: list[str] | None = None,
        ctx: Context = None,  # type: ignore[assignment]  # injected by FastMCP
    ) -> dict[str, Any]:
        """Manage OAuth for an existing upstream server.

        Actions: login | status | logout | refresh

        login returns authorization_url — open in browser; Meta handles /oauth/callback.
        Never returns raw access tokens to the model.
        Requires meta:admin scope (API keys have admin by default).
        """
        t0 = time.perf_counter()
        if admin is None:
            out = {"ok": False, "error": "admin plane not configured"}
            _record(
                meta_tool="manage_auth",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["action", "server_id"],
                manage_action=action,
                target_server_id=server_id,
                error=out["error"],
                error_code="not_configured",
            )
            return out
        from meta_manager.edge.auth_context import require_admin

        denied = require_admin(ctx)
        if denied:
            _record(
                meta_tool="manage_auth",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["action", "server_id"],
                manage_action=action,
                target_server_id=server_id,
                error=denied.get("error_description") or denied.get("error"),
                error_code=str(denied.get("error") or "denied"),
            )
            return denied
        limited = _check_manage(ctx)
        if limited:
            _record(
                meta_tool="manage_auth",
                t0=t0,
                ok=False,
                ctx=ctx,
                args_keys=["action", "server_id"],
                manage_action=action,
                target_server_id=server_id,
                error=limited.get("error_description") or limited.get("error"),
                error_code="rate_limited",
                rate_limited=True,
            )
            return limited
        result = await admin.manage_auth(action, server_id=server_id, scopes=scopes)
        ok = bool(result.get("ok", True)) and "error" not in result
        _record(
            meta_tool="manage_auth",
            t0=t0,
            ok=ok,
            ctx=ctx,
            args_keys=["action", "server_id"],
            manage_action=action,
            target_server_id=server_id,
            error=None if ok else str(result.get("error")),
            error_code=None if ok else "error",
            result_summary=f"action={action} status={result.get('status')}",
        )
        return result

    return mcp
