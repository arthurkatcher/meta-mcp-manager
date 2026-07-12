"""Admin operations: manage_servers + manage_auth orchestration."""

from __future__ import annotations

import logging
import re
from typing import Any

from meta_manager.config.models import OAuthStaticAuth, ServerConfig, TransportType
from meta_manager.config.persist import ConfigManager
from meta_manager.oauth.flow import OAuthError, OAuthManager
from meta_manager.runtime.pool import SessionPool
from meta_manager.runtime.ssrf import SsrfError, validate_outbound_url

logger = logging.getLogger(__name__)

_SERVER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")


class AdminService:
    def __init__(
        self,
        config: ConfigManager,
        pool: SessionPool,
        oauth: OAuthManager,
        *,
        strict_stdio: bool = False,
        stdio_allow_prefixes: list[str] | None = None,
        allow_private_urls: bool = True,
    ):
        self.config = config
        self.pool = pool
        self.oauth = oauth
        self.strict_stdio = strict_stdio
        self.stdio_allow_prefixes = list(stdio_allow_prefixes or [])
        self.allow_private_urls = allow_private_urls

    async def manage_servers(
        self,
        action: str,
        *,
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
    ) -> dict[str, Any]:
        action = (action or "").lower().strip()
        if action == "list":
            return await self._list()
        if action == "reload":
            return await self._reload(server_id)

        if not server_id and action != "list":
            return {"ok": False, "error": "server_id is required"}
        if server_id and not _SERVER_ID_RE.match(server_id):
            return {
                "ok": False,
                "error": "server_id must match [a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}",
            }

        if action == "get":
            return self._get(server_id)  # type: ignore[arg-type]
        if action == "create":
            return await self._create(
                server_id=server_id,  # type: ignore[arg-type]
                command=command,
                args=args,
                env=env,
                url=url,
                headers=headers,
                transport=transport,
                enabled=enabled if enabled is not None else True,
                auth_client_id=auth_client_id,
                auth_client_secret=auth_client_secret,
                auth_scopes=auth_scopes,
                cwd=cwd,
            )
        if action == "update":
            return await self._update(
                server_id=server_id,  # type: ignore[arg-type]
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
        if action == "delete":
            return await self._delete(server_id)  # type: ignore[arg-type]
        if action == "enable":
            return await self._set_enabled(server_id, True)  # type: ignore[arg-type]
        if action == "disable":
            return await self._set_enabled(server_id, False)  # type: ignore[arg-type]

        return {
            "ok": False,
            "error": f"Unknown action '{action}'. Use: create|update|delete|get|list|enable|disable|reload",
        }

    async def manage_auth(
        self,
        action: str,
        *,
        server_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        action = (action or "").lower().strip()
        if not server_id:
            return {"ok": False, "error": "server_id is required"}
        cfg = self.config.get(server_id)
        if cfg is None and action != "status":
            return {"ok": False, "error": f"Unknown server_id '{server_id}'. Create it first with manage_servers."}

        try:
            if action == "status":
                st = self.oauth.status(server_id)
                row = self.pool.store.get_server(server_id)
                st["runtime_status"] = row.status if row else None
                st["ok"] = True
                return st
            if action == "login":
                assert cfg is not None
                result = await self.oauth.start_login(server_id, cfg, scopes=scopes)
                result["ok"] = True
                return result
            if action == "logout":
                result = self.oauth.logout(server_id)
                # reconnect without token → may become auth_required
                if cfg and cfg.enabled:
                    await self.pool.upsert_and_connect(server_id, cfg)
                result["ok"] = True
                return result
            if action == "refresh":
                result = await self.oauth.refresh(server_id)
                if cfg and cfg.enabled:
                    await self.pool.upsert_and_connect(server_id, cfg)
                result["ok"] = True
                return result
            return {
                "ok": False,
                "error": f"Unknown action '{action}'. Use: login|status|logout|refresh",
            }
        except OAuthError as e:
            return {"ok": False, "error": str(e), "server_id": server_id}
        except Exception as e:
            logger.exception("manage_auth failed")
            return {"ok": False, "error": str(e), "server_id": server_id}

    async def on_oauth_callback_success(self, server_id: str) -> None:
        """Reconnect server after tokens saved."""
        cfg = self.config.get(server_id)
        if cfg and cfg.enabled:
            await self.pool.upsert_and_connect(server_id, cfg)

    async def _list(self) -> dict[str, Any]:
        items = []
        for sid, cfg in self.config.config.mcpServers.items():
            row = self.pool.store.get_server(sid)
            auth = self.oauth.status(sid)
            items.append(
                {
                    "id": sid,
                    "enabled": cfg.enabled,
                    "transport": cfg.transport.value,
                    "url": cfg.url,
                    "command": cfg.command,
                    "runtime_status": row.status if row else "not_connected",
                    "tool_count": row.tool_count if row else 0,
                    "last_error": row.last_error if row else None,
                    "auth_status": auth.get("status"),
                }
            )
        return {"ok": True, "items": items, "total": len(items)}

    def _get(self, server_id: str) -> dict[str, Any]:
        cfg = self.config.get(server_id)
        if not cfg:
            return {"ok": False, "error": f"Unknown server_id '{server_id}'"}
        row = self.pool.store.get_server(server_id)
        auth = self.oauth.status(server_id)
        return {
            "ok": True,
            "id": server_id,
            "enabled": cfg.enabled,
            "transport": cfg.transport.value,
            "url": cfg.url,
            "command": cfg.command,
            "args": cfg.args,
            "headers_keys": list((cfg.headers or {}).keys()),
            "has_auth_client": bool(cfg.auth and cfg.auth.CLIENT_ID),
            "runtime_status": row.status if row else "not_connected",
            "tool_count": row.tool_count if row else 0,
            "last_error": row.last_error if row else None,
            "auth": auth,
        }

    async def _create(self, server_id: str, **kwargs: Any) -> dict[str, Any]:
        if self.config.get(server_id):
            return {"ok": False, "error": f"Server '{server_id}' already exists; use update"}
        try:
            cfg = self._build_config(**kwargs)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        self.config.upsert_server(server_id, cfg)
        if cfg.enabled:
            await self.pool.upsert_and_connect(server_id, cfg)
        row = self.pool.store.get_server(server_id)
        status = row.status if row else ("disabled" if not cfg.enabled else "unknown")
        out: dict[str, Any] = {
            "ok": True,
            "action": "create",
            "server_id": server_id,
            "runtime_status": status,
            "tool_count": row.tool_count if row else 0,
            "last_error": row.last_error if row else None,
        }
        if status == "auth_required":
            out["next"] = {
                "tool": "manage_auth",
                "action": "login",
                "server_id": server_id,
            }
            out["message"] = "Server registered but needs OAuth. Call manage_auth(action='login')."
        return out

    async def _update(self, server_id: str, **kwargs: Any) -> dict[str, Any]:
        existing_raw = self.config.get_raw(server_id)
        if not existing_raw:
            return {"ok": False, "error": f"Unknown server_id '{server_id}'"}
        # Merge onto raw entry so ${env:} templates on untouched fields survive
        data = dict(existing_raw)
        for k, v in kwargs.items():
            if v is None:
                continue
            if k == "transport":
                data["type"] = v
            elif k == "auth_client_id":
                auth = data.get("auth") or {}
                if not isinstance(auth, dict):
                    auth = {}
                auth["CLIENT_ID"] = v
                data["auth"] = auth
            elif k == "auth_client_secret":
                auth = data.get("auth") or {}
                if not isinstance(auth, dict):
                    auth = {}
                auth["CLIENT_SECRET"] = v
                data["auth"] = auth
            elif k == "auth_scopes":
                auth = data.get("auth") or {}
                if not isinstance(auth, dict):
                    auth = {}
                auth["scopes"] = v
                data["auth"] = auth
            else:
                data[k] = v
        try:
            # Validate via resolved view (templates ok; empty missing env is fine)
            from meta_manager.config.loader import resolve_mcp_config

            cfg = resolve_mcp_config({"mcpServers": {server_id: data}}).mcpServers[
                server_id
            ]
            if cfg.url:
                validate_outbound_url(cfg.url, allow_private=self.allow_private_urls)
            self._validate_stdio_command(cfg.command)
        except (SsrfError, ValueError, Exception) as e:
            return {"ok": False, "error": str(e)}
        self.config.upsert_server_raw(server_id, data)
        cfg = self.config.get(server_id)
        assert cfg is not None
        if cfg.enabled:
            await self.pool.upsert_and_connect(server_id, cfg)
        else:
            await self.pool.remove_server(server_id)
        row = self.pool.store.get_server(server_id)
        return {
            "ok": True,
            "action": "update",
            "server_id": server_id,
            "runtime_status": row.status if row else "disabled",
            "tool_count": row.tool_count if row else 0,
        }

    async def _delete(self, server_id: str) -> dict[str, Any]:
        if not self.config.get(server_id):
            return {"ok": False, "error": f"Unknown server_id '{server_id}'"}
        await self.pool.remove_server(server_id)
        self.oauth.logout(server_id)
        self.config.delete_server(server_id)
        return {"ok": True, "action": "delete", "server_id": server_id}

    async def _set_enabled(self, server_id: str, enabled: bool) -> dict[str, Any]:
        if self.config.get_raw(server_id) is None:
            return {"ok": False, "error": f"Unknown server_id '{server_id}'"}
        cfg = self.config.set_enabled(server_id, enabled)
        if enabled:
            await self.pool.upsert_and_connect(server_id, cfg)
        else:
            await self.pool.remove_server(server_id)
        row = self.pool.store.get_server(server_id)
        return {
            "ok": True,
            "action": "enable" if enabled else "disable",
            "server_id": server_id,
            "enabled": enabled,
            "runtime_status": row.status if row else "disabled",
        }

    async def _reload(self, server_id: str | None) -> dict[str, Any]:
        self.config.reload()
        if server_id:
            cfg = self.config.get(server_id)
            if not cfg:
                return {"ok": False, "error": f"Unknown server_id '{server_id}'"}
            if cfg.enabled:
                await self.pool.upsert_and_connect(server_id, cfg)
            return {"ok": True, "action": "reload", "server_id": server_id}
        await self.pool.load_config(self.config.config)
        return {
            "ok": True,
            "action": "reload",
            "stats": self.pool.store.stats(),
        }

    def _validate_stdio_command(self, command: str | None) -> None:
        if not command or not self.strict_stdio:
            return
        from pathlib import Path

        p = Path(command)
        if not p.is_absolute():
            raise ValueError(
                "strict_stdio requires absolute command paths "
                "(set META_STRICT_STDIO=0 to allow relative)"
            )
        if self.stdio_allow_prefixes:
            ok = any(
                str(p).startswith(pref.rstrip("/") + "/") or str(p) == pref.rstrip("/")
                for pref in self.stdio_allow_prefixes
            )
            if not ok:
                raise ValueError(
                    f"command {command!r} not under META_STDIO_ALLOW_PREFIXES"
                )

    def _build_config(
        self,
        *,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        url: str | None = None,
        headers: dict[str, str] | None = None,
        transport: str | None = None,
        enabled: bool = True,
        auth_client_id: str | None = None,
        auth_client_secret: str | None = None,
        auth_scopes: list[str] | None = None,
        cwd: str | None = None,
    ) -> ServerConfig:
        self._validate_stdio_command(command)
        if url:
            validate_outbound_url(url, allow_private=self.allow_private_urls)
        t: TransportType | None = None
        if transport:
            t = TransportType(transport.lower())
        auth = None
        if auth_client_id or auth_client_secret or auth_scopes:
            auth = OAuthStaticAuth(
                CLIENT_ID=auth_client_id,
                CLIENT_SECRET=auth_client_secret,
                scopes=auth_scopes or [],
            )
        return ServerConfig(
            type=t,
            command=command,
            args=args or [],
            env=env or {},
            url=url,
            headers=headers or {},
            auth=auth,
            cwd=cwd,
            enabled=enabled,
        )
