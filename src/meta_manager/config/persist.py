"""Atomic load/save of mcp.json with raw template fidelity.

Disk JSON is the source of truth and may contain ``${env:VAR}`` templates.
Interpolation happens only when building the runtime ``McpConfig`` for the pool.
Admin mutations update the raw tree and rewrite disk without expanding secrets.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from meta_manager.config.loader import load_raw_mcp_dict, resolve_mcp_config
from meta_manager.config.models import McpConfig, ServerConfig, TransportType


class ConfigManager:
    """Source of truth for upstream server definitions on disk."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._raw: dict[str, Any] = {"mcpServers": {}}
        self._config: McpConfig | None = None

    @property
    def config(self) -> McpConfig:
        """Resolved (env-interpolated) runtime config."""
        if self._config is None:
            self.reload()
        assert self._config is not None
        return self._config

    @property
    def raw(self) -> dict[str, Any]:
        """Uninterpolated JSON tree (templates preserved)."""
        return self._raw

    def reload(self) -> McpConfig:
        if not self.path.exists():
            self._raw = {"mcpServers": {}}
            self.save()
        else:
            self._raw = load_raw_mcp_dict(self.path)
        self._config = resolve_mcp_config(self._raw)
        return self._config

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "mcpServers": copy.deepcopy(self._raw.get("mcpServers") or {}),
        }
        # Preserve any extra top-level keys from raw (except we always own mcpServers)
        for k, v in self._raw.items():
            if k != "mcpServers":
                data[k] = copy.deepcopy(v)
        raw = json.dumps(data, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".mcp.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _re_resolve(self) -> McpConfig:
        self._config = resolve_mcp_config(self._raw)
        return self._config

    @staticmethod
    def _server_to_dict(cfg: ServerConfig) -> dict[str, Any]:
        """Serialize a ServerConfig for disk (values as provided, no re-expand)."""
        d: dict[str, Any] = {}
        if cfg.command:
            d["command"] = cfg.command
            if cfg.args:
                d["args"] = list(cfg.args)
            if cfg.env:
                d["env"] = dict(cfg.env)
            if cfg.envFile:
                d["envFile"] = cfg.envFile
            if cfg.cwd:
                d["cwd"] = cfg.cwd
        if cfg.url:
            d["url"] = cfg.url
            if cfg.headers:
                d["headers"] = dict(cfg.headers)
            if cfg.type == TransportType.SSE:
                d["type"] = "sse"
            elif cfg.type == TransportType.HTTP and not cfg.command:
                # optional explicit type for clarity; omit for cursor-compat
                pass
        if cfg.auth is not None:
            d["auth"] = cfg.auth.model_dump(exclude_none=True)
        if not cfg.enabled:
            d["enabled"] = False
        return d

    def upsert_server(self, server_id: str, cfg: ServerConfig) -> McpConfig:
        servers = self._raw.setdefault("mcpServers", {})
        # Prefer merging onto existing raw entry so templates on untouched fields survive
        existing_raw = servers.get(server_id)
        new_dict = self._server_to_dict(cfg)
        if isinstance(existing_raw, dict):
            # Only overwrite keys present in new_dict; drop keys that model omits
            # when they are clearly replaced by transport switch
            merged = dict(existing_raw)
            # If switching transport, clear opposite fields
            if "command" in new_dict and "url" not in new_dict:
                merged.pop("url", None)
                merged.pop("headers", None)
            if "url" in new_dict and "command" not in new_dict:
                merged.pop("command", None)
                merged.pop("args", None)
                merged.pop("env", None)
                merged.pop("envFile", None)
                merged.pop("cwd", None)
            merged.update(new_dict)
            # enabled: explicit false written; true removes key for cursor-compat
            if cfg.enabled:
                merged.pop("enabled", None)
            else:
                merged["enabled"] = False
            servers[server_id] = merged
        else:
            servers[server_id] = new_dict
        self.save()
        return self._re_resolve()

    def upsert_server_raw(self, server_id: str, raw_entry: dict[str, Any]) -> McpConfig:
        """Write a raw server entry (may contain ${env:} templates)."""
        servers = self._raw.setdefault("mcpServers", {})
        servers[server_id] = copy.deepcopy(raw_entry)
        self.save()
        return self._re_resolve()

    def delete_server(self, server_id: str) -> bool:
        servers = self._raw.get("mcpServers") or {}
        if server_id not in servers:
            return False
        del servers[server_id]
        self._raw["mcpServers"] = servers
        self.save()
        self._re_resolve()
        return True

    def set_enabled(self, server_id: str, enabled: bool) -> ServerConfig:
        servers = self._raw.setdefault("mcpServers", {})
        if server_id not in servers:
            raise KeyError(server_id)
        entry = dict(servers[server_id])
        if enabled:
            entry.pop("enabled", None)
        else:
            entry["enabled"] = False
        servers[server_id] = entry
        self.save()
        cfg = self._re_resolve()
        return cfg.mcpServers[server_id]

    def get(self, server_id: str) -> ServerConfig | None:
        return self.config.mcpServers.get(server_id)

    def get_raw(self, server_id: str) -> dict[str, Any] | None:
        servers = self._raw.get("mcpServers") or {}
        entry = servers.get(server_id)
        return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def list_ids(self) -> list[str]:
        return sorted((self._raw.get("mcpServers") or {}).keys())
