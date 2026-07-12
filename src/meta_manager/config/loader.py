"""Load and resolve mcp.json with ${env:VAR} interpolation."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from meta_manager.config.models import AppSettings, McpConfig

_ENV_PATTERN = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def interpolate_env(value: str, env: dict[str, str] | None = None) -> str:
    """Replace ${env:NAME} with environment values. Missing vars become empty string."""
    environ = env if env is not None else dict(os.environ)

    def repl(match: re.Match[str]) -> str:
        return environ.get(match.group(1), "")

    return _ENV_PATTERN.sub(repl, value)


def _walk_interpolate(obj: Any, env: dict[str, str] | None = None) -> Any:
    if isinstance(obj, str):
        return interpolate_env(obj, env)
    if isinstance(obj, list):
        return [_walk_interpolate(x, env) for x in obj]
    if isinstance(obj, dict):
        return {k: _walk_interpolate(v, env) for k, v in obj.items()}
    return obj


def normalize_mcp_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize bare server map to {mcpServers: ...} without interpolating."""
    if "mcpServers" not in raw and all(isinstance(v, dict) for v in raw.values()):
        if raw and any(
            "command" in v or "url" in v for v in raw.values() if isinstance(v, dict)
        ):
            return {"mcpServers": raw}
    if "mcpServers" not in raw:
        return {"mcpServers": {}}
    return raw


def load_raw_mcp_dict(path: str | Path) -> dict[str, Any]:
    """Load mcp.json without env interpolation (preserves ${env:} templates)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config not found: {p}")
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("mcp.json root must be an object")
    return normalize_mcp_dict(raw)


def resolve_mcp_config(
    raw: dict[str, Any], env: dict[str, str] | None = None
) -> McpConfig:
    """Interpolate env into a raw config dict and validate."""
    normalized = normalize_mcp_dict(raw)
    resolved = _walk_interpolate(normalized, env)
    return McpConfig.model_validate(resolved)


def load_mcp_config(path: str | Path, env: dict[str, str] | None = None) -> McpConfig:
    """Load mcp.json from disk, interpolate env, validate."""
    raw = load_raw_mcp_dict(path)
    return resolve_mcp_config(raw, env)


def load_settings_from_env() -> AppSettings:
    """Build AppSettings from environment variables."""
    return AppSettings(
        host=os.environ.get("META_HOST", "127.0.0.1"),
        port=int(os.environ.get("META_PORT", "8080")),
        api_key=os.environ.get("META_API_KEY"),
        data_dir=os.environ.get("META_DATA_DIR", "./data"),
        config_path=os.environ.get("META_CONFIG", "./mcp.json"),
        log_level=os.environ.get("META_LOG_LEVEL", "INFO"),
        connect_concurrency=int(os.environ.get("META_CONNECT_CONCURRENCY", "8")),
        require_api_key=os.environ.get("META_REQUIRE_API_KEY", "true").lower()
        not in ("0", "false", "no"),
        public_base_url=os.environ.get("META_PUBLIC_URL")
        or os.environ.get("META_PUBLIC_BASE_URL"),
        oauth_enabled=os.environ.get("META_OAUTH_ENABLED", "true").lower()
        not in ("0", "false", "no"),
        oauth_password=os.environ.get("META_OAUTH_PASSWORD"),
        allow_api_key_auth=os.environ.get("META_ALLOW_API_KEY", "true").lower()
        not in ("0", "false", "no"),
        strict_stdio=os.environ.get("META_STRICT_STDIO", "false").lower()
        in ("1", "true", "yes"),
        stdio_allow_prefixes=[
            p
            for p in os.environ.get("META_STDIO_ALLOW_PREFIXES", "").split(":")
            if p
        ],
        allow_private_urls=os.environ.get("META_ALLOW_PRIVATE_URLS", "true").lower()
        not in ("0", "false", "no"),
        rate_call_tool=int(os.environ.get("META_RATE_CALL_TOOL", "60")),
        rate_manage=int(os.environ.get("META_RATE_MANAGE", "30")),
        rate_catalog=int(os.environ.get("META_RATE_CATALOG", "180")),
        rate_window_seconds=float(os.environ.get("META_RATE_WINDOW_SEC", "60")),
        dcr_enabled=os.environ.get("META_DCR_ENABLED", "true").lower()
        not in ("0", "false", "no"),
        dcr_registration_token=os.environ.get("META_DCR_TOKEN") or None,
        dcr_redirect_host_allowlist=[
            h.strip()
            for h in os.environ.get("META_DCR_REDIRECT_ALLOWLIST", "").split(",")
            if h.strip()
        ],
        require_invoke_scope=os.environ.get("META_REQUIRE_INVOKE_SCOPE", "false").lower()
        in ("1", "true", "yes"),
        activity_retention_days=int(os.environ.get("META_ACTIVITY_RETENTION_DAYS", "30")),
    )
