"""Security headers + CSP for HTML and API responses."""

from __future__ import annotations

from typing import Any, Callable

# Consent and legal pages: strict CSP, no third-party assets.
# form-action MUST allow https: — after Approve we 302 to the client's
# redirect_uri (claude.ai, chatgpt.com, …). Browsers enforce form-action on
# that navigation; 'self' alone makes Authorize look like a no-op.
DEFAULT_CSP = (
    "default-src 'none'; "
    "img-src 'self' data:; "
    "style-src 'unsafe-inline'; "
    "script-src 'none'; "
    "font-src 'none'; "
    "connect-src 'self'; "
    "form-action 'self' https:; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding production-minded security headers."""

    def __init__(self, app: Any, *, csp: str = DEFAULT_CSP):
        self.app = app
        self.csp = csp

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"cross-origin-resource-policy", b"same-site"),
                ]
                # CSP on HTML-ish routes and default for others
                if (
                    path.startswith("/oauth/")
                    or path.startswith("/legal/")
                    or path.startswith("/docs")
                    or path in ("/",)
                    or path.startswith("/brand")
                ):
                    extra.append((b"content-security-policy", self.csp.encode("latin-1")))
                # Avoid caching sensitive OAuth responses
                if path.startswith("/oauth/"):
                    extra.append(
                        (b"cache-control", b"no-store, no-cache, must-revalidate")
                    )
                # Don't duplicate headers
                existing = {h[0].lower() for h in headers}
                for k, v in extra:
                    if k not in existing:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
