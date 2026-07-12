"""Request auth context for scope checks (ContextVar + FastMCP Context fallback)."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp.server.fastmcp import Context

    from meta_manager.oauth.inbound_as import InboundAuthServer


@dataclass
class AuthContext:
    type: str = "anonymous"  # api_key | oauth | anonymous
    subject: str = ""
    client_id: str | None = None
    scopes: list[str] = field(default_factory=list)
    resource: str | None = None

    def has_scope(self, scope: str) -> bool:
        if self.type == "api_key":
            return True
        if "meta:admin" in self.scopes:
            return True
        return scope in self.scopes


_auth_ctx: ContextVar[AuthContext | None] = ContextVar("meta_auth_ctx", default=None)

# Set at app startup for tool-level re-validation
_api_key: str | None = None
_inbound_as: InboundAuthServer | None = None
_expected_resource: str | None = None


def configure_auth_resolvers(
    *,
    api_key: str | None,
    inbound_as: InboundAuthServer | None,
    expected_resource: str | None,
) -> None:
    global _api_key, _inbound_as, _expected_resource
    _api_key = api_key
    _inbound_as = inbound_as
    _expected_resource = expected_resource


def set_auth_context(ctx: AuthContext | None) -> None:
    _auth_ctx.set(ctx)


def get_auth_context() -> AuthContext:
    return _auth_ctx.get() or AuthContext()


def _from_authorization_header(auth_header: str | None) -> AuthContext | None:
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return None
    token = auth_header[7:].strip()
    if not token:
        return None
    if _api_key and token == _api_key:
        return AuthContext(
            type="api_key",
            subject="owner",
            scopes=["meta:read", "meta:invoke", "meta:admin"],
        )
    if _inbound_as is not None:
        view = _inbound_as.validate_bearer(
            token, expected_resource=_expected_resource
        )
        if view is not None:
            return AuthContext(
                type="oauth",
                subject=view.subject,
                client_id=view.client_id,
                scopes=list(view.scopes),
                resource=view.resource,
            )
    return None


def resolve_auth_context(ctx: Context | None = None) -> AuthContext:
    """Resolve auth: ContextVar first, then FastMCP request headers."""
    current = _auth_ctx.get()
    if current is not None and current.type != "anonymous":
        return current

    # FastMCP HTTP request fallback (robust if ContextVar lost across tasks)
    if ctx is not None:
        try:
            rc = ctx.request_context
            req = getattr(rc, "request", None)
            if req is not None:
                auth = req.headers.get("authorization")
                resolved = _from_authorization_header(auth)
                if resolved is not None:
                    set_auth_context(resolved)
                    return resolved
        except Exception:
            pass

    return current or AuthContext()


def require_admin(ctx: Context | None = None) -> dict[str, Any] | None:
    """Return error dict if caller lacks meta:admin; else None."""
    auth = resolve_auth_context(ctx)
    if auth.type == "anonymous":
        return {
            "ok": False,
            "error": "unauthorized",
            "error_description": "Authentication required for admin tools",
        }
    if not auth.has_scope("meta:admin"):
        return {
            "ok": False,
            "error": "insufficient_scope",
            "error_description": "meta:admin scope required for manage_servers / manage_auth",
            "required_scope": "meta:admin",
            "scopes": auth.scopes,
        }
    return None


def require_invoke(ctx: Context | None = None) -> dict[str, Any] | None:
    """When enforce mode is on, call_tool needs meta:invoke or meta:admin.

    Caller checks AppSettings.require_invoke_scope before calling this.
    """
    auth = resolve_auth_context(ctx)
    if auth.type == "anonymous":
        return {
            "ok": False,
            "error": "unauthorized",
            "error_description": "Authentication required for call_tool",
        }
    if auth.has_scope("meta:invoke") or auth.has_scope("meta:admin"):
        return None
    return {
        "ok": False,
        "error": "insufficient_scope",
        "error_description": (
            "meta:invoke (or meta:admin) required for call_tool when "
            "META_REQUIRE_INVOKE_SCOPE=true; meta:read is catalog-only"
        ),
        "required_scope": "meta:invoke",
        "scopes": auth.scopes,
    }
