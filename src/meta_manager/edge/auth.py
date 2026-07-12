"""Inbound auth for Meta edge: OAuth access tokens or legacy API key."""

from __future__ import annotations

import base64
import hmac
import json
from typing import Any, Callable
from urllib.parse import parse_qs

from meta_manager.edge.auth_context import AuthContext, set_auth_context
from meta_manager.oauth.inbound_as import InboundAuthServer


def _const_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


PUBLIC_PREFIXES = (
    "/health",
    "/.well-known/",
    "/oauth/",
    "/static/",
    "/legal/",
    "/docs",
    "/brand",
)


class EdgeAuthMiddleware:
    """Pure ASGI middleware (streaming-safe)."""

    def __init__(
        self,
        app: Any,
        api_key: str | None = None,
        *,
        require: bool = True,
        inbound_as: InboundAuthServer | None = None,
        public_base_url: str = "http://127.0.0.1:8080",
        allow_api_key: bool = True,
    ):
        self.app = app
        self.api_key = api_key
        self.require = require
        self.inbound_as = inbound_as
        self.public_base_url = public_base_url.rstrip("/")
        self.allow_api_key = allow_api_key

    def _is_public(self, path: str) -> bool:
        if path in ("/", "/health") or path.endswith("/health"):
            return True
        return any(path.startswith(p) for p in PUBLIC_PREFIXES)

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        try:
            if self._is_public(path):
                set_auth_context(AuthContext(type="anonymous"))
                await self.app(scope, receive, send)
                return

            if not self.require:
                set_auth_context(
                    AuthContext(
                        type="api_key",
                        subject="owner",
                        scopes=["meta:read", "meta:invoke", "meta:admin"],
                    )
                )
                await self.app(scope, receive, send)
                return

            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers", [])
            }
            auth = headers.get("authorization", "")
            token = ""
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()

            # 1) Legacy API key (constant-time compare)
            if self.allow_api_key and self.api_key and token and _const_eq(token, self.api_key):
                scope = dict(scope)
                ctx = AuthContext(
                    type="api_key",
                    subject="owner",
                    scopes=["meta:read", "meta:invoke", "meta:admin"],
                )
                scope["meta_auth"] = {
                    "type": ctx.type,
                    "subject": ctx.subject,
                    "scopes": ctx.scopes,
                }
                set_auth_context(ctx)
                await self.app(scope, receive, send)
                return

            # 2) OAuth access token
            if self.inbound_as and token:
                view = self.inbound_as.validate_bearer(
                    token, expected_resource=f"{self.public_base_url}/mcp"
                )
                if view is not None:
                    scope = dict(scope)
                    ctx = AuthContext(
                        type="oauth",
                        subject=view.subject,
                        client_id=view.client_id,
                        scopes=list(view.scopes),
                    )
                    scope["meta_auth"] = {
                        "type": ctx.type,
                        "subject": ctx.subject,
                        "client_id": ctx.client_id,
                        "scopes": ctx.scopes,
                    }
                    set_auth_context(ctx)
                    await self.app(scope, receive, send)
                    return

            # Unauthorized — MCP-style WWW-Authenticate
            meta_url = f"{self.public_base_url}/.well-known/oauth-protected-resource"
            www = (
                f'Bearer realm="meta-manager", '
                f'resource_metadata="{meta_url}", '
                f'scope="meta:read meta:invoke meta:admin"'
            )
            await self._json_error(
                send,
                401,
                {
                    "error": "invalid_token",
                    "error_description": (
                        "Authentication required. Use OAuth (recommended for Claude/ChatGPT) "
                        "or Authorization: Bearer <META_API_KEY> for local clients."
                    ),
                },
                extra_headers=[(b"www-authenticate", www.encode("latin-1"))],
            )
        finally:
            set_auth_context(None)

    async def _json_error(
        self,
        send: Callable,
        status: int,
        body: dict,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        payload = json.dumps(body).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ]
        if extra_headers:
            headers.extend(extra_headers)
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": payload})


def parse_basic_auth(header_value: str) -> tuple[str, str] | None:
    if not header_value.lower().startswith("basic "):
        return None
    try:
        raw = base64.b64decode(header_value[6:].strip()).decode("utf-8")
        if ":" not in raw:
            return None
        user, pw = raw.split(":", 1)
        return user, pw
    except Exception:
        return None


def parse_form_body(body: bytes) -> dict[str, str]:
    parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True)
    return {k: (v[0] if v else "") for k, v in parsed.items()}


# Back-compat alias
ApiKeyMiddleware = EdgeAuthMiddleware
