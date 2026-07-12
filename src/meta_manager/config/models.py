"""Pydantic models for Cursor/Claude-compatible mcp.json."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class TransportType(str, Enum):
    STDIO = "stdio"
    HTTP = "http"
    SSE = "sse"


class OAuthStaticAuth(BaseModel):
    """Static OAuth client credentials (Cursor-style auth block)."""

    CLIENT_ID: str | None = None
    CLIENT_SECRET: str | None = None
    scopes: list[str] = Field(default_factory=list)

    model_config = {"extra": "allow"}


class ServerConfig(BaseModel):
    """One upstream MCP server entry."""

    type: TransportType | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    envFile: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    auth: OAuthStaticAuth | None = None
    cwd: str | None = None
    # Optional meta fields
    enabled: bool = True

    model_config = {"extra": "allow"}

    @model_validator(mode="after")
    def infer_transport(self) -> ServerConfig:
        if self.type is None:
            if self.command:
                self.type = TransportType.STDIO
            elif self.url:
                # Prefer streamable HTTP; SSE only if explicit
                self.type = TransportType.HTTP
            else:
                raise ValueError("Server must have either 'command' (stdio) or 'url' (http/sse)")
        if self.type == TransportType.STDIO and not self.command:
            raise ValueError("stdio server requires 'command'")
        if self.type in (TransportType.HTTP, TransportType.SSE) and not self.url:
            raise ValueError("http/sse server requires 'url'")
        return self

    @property
    def transport(self) -> TransportType:
        assert self.type is not None
        return self.type


class McpConfig(BaseModel):
    """Root mcp.json document."""

    mcpServers: dict[str, ServerConfig] = Field(default_factory=dict)

    model_config = {"extra": "allow"}

    def enabled_servers(self) -> dict[str, ServerConfig]:
        return {k: v for k, v in self.mcpServers.items() if v.enabled}


class AppSettings(BaseModel):
    """Runtime settings for the meta-manager process."""

    host: str = "127.0.0.1"
    port: int = 8080
    api_key: str | None = None
    data_dir: str = "./data"
    config_path: str = "./mcp.json"
    log_level: str = "INFO"
    connect_concurrency: int = 8
    search_top_k: int = 10
    page_default_limit: int = 50
    page_max_limit: int = 100
    require_api_key: bool = True
    # Public URL for OAuth redirects (e.g. https://xxx.ngrok-free.dev). Defaults to http://host:port
    public_base_url: str | None = None
    # Inbound OAuth (Claude/ChatGPT connecting TO Meta)
    oauth_enabled: bool = True
    oauth_password: str | None = None  # consent password; falls back to api_key
    allow_api_key_auth: bool = True  # still accept META_API_KEY on /mcp
    # When true, stdio commands must be absolute paths under allowlist prefixes
    strict_stdio: bool = False
    stdio_allow_prefixes: list[str] = Field(default_factory=list)
    # Allow HTTP upstreams / OAuth discovery to private RFC1918 / loopback hosts
    allow_private_urls: bool = True
    # Meta-tool rate limits (events per window); 0 disables that bucket
    rate_call_tool: int = 60
    rate_manage: int = 30
    rate_catalog: int = 180
    rate_window_seconds: float = 60.0
    # DCR (inbound OAuth dynamic client registration)
    dcr_enabled: bool = True
    dcr_registration_token: str | None = None  # if set, required for /oauth/register
    dcr_redirect_host_allowlist: list[str] = Field(default_factory=list)
    # When true, call_tool needs meta:invoke or meta:admin (meta:read alone is catalog-only)
    require_invoke_scope: bool = False
    # Activity log retention (days); 0 = keep forever
    activity_retention_days: int = 30

    model_config = {"extra": "allow"}

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()

    def resolved_public_base_url(self) -> str:
        if self.public_base_url:
            return self.public_base_url.rstrip("/")
        host = self.host if self.host not in ("0.0.0.0", "::") else "127.0.0.1"
        return f"http://{host}:{self.port}"
