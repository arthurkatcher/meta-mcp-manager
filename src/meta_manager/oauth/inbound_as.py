"""Inbound OAuth 2.1 Authorization Server + Protected Resource for Meta edge."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from meta_manager.config.models import AppSettings
from meta_manager.oauth.inbound_store import InboundOAuthStore, OAuthClient, _new_token

logger = logging.getLogger(__name__)

DEFAULT_SCOPES = ["meta:read", "meta:invoke", "meta:admin"]
# Default consent: catalog + call tools; admin must still be requested explicitly
DEFAULT_AUTHORIZE_SCOPE = "meta:read meta:invoke"


def _const_eq(a: str | None, b: str | None) -> bool:
    """Constant-time string equality for secrets."""
    if a is None or b is None:
        return a is b
    # str form handles unequal lengths without raising
    return hmac.compare_digest(a, b)


@dataclass
class AccessTokenView:
    subject: str
    client_id: str
    scopes: list[str]
    expires_at: float
    resource: str | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes or "meta:admin" in self.scopes


class InboundAuthServer:
    """Minimal AS suitable for Claude/ChatGPT remote MCP OAuth."""

    def __init__(self, store: InboundOAuthStore, settings: AppSettings):
        self.store = store
        self.settings = settings

    @property
    def issuer(self) -> str:
        return self.settings.resolved_public_base_url()

    @property
    def resource(self) -> str:
        return f"{self.issuer}/mcp"

    def protected_resource_metadata(self) -> dict[str, Any]:
        base = self.issuer
        return {
            "resource": self.resource,
            "authorization_servers": [base],
            "scopes_supported": DEFAULT_SCOPES,
            "bearer_methods_supported": ["header"],
            "resource_name": "Meta MCP Manager",
            "resource_documentation": f"{base}/docs",
            "resource_tos_uri": f"{base}/legal/terms",
            "resource_policy_uri": f"{base}/legal/privacy",
            "logo_uri": f"{base}/static/logo.svg",
            "resource_documentation_uri": f"{base}/docs",
        }

    def authorization_server_metadata(self) -> dict[str, Any]:
        base = self.issuer
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "scopes_supported": DEFAULT_SCOPES,
            "authorization_response_iss_parameter_supported": True,
        }

    def register_client(
        self,
        body: dict[str, Any],
        *,
        registration_token: str | None = None,
    ) -> dict[str, Any]:
        if not self.settings.dcr_enabled:
            raise ValueError("Dynamic client registration is disabled")
        expected_reg = self.settings.dcr_registration_token
        if expected_reg:
            if not registration_token or not _const_eq(registration_token, expected_reg):
                raise PermissionError("invalid registration token")

        redirect_uris = body.get("redirect_uris") or []
        if not redirect_uris or not isinstance(redirect_uris, list):
            raise ValueError("redirect_uris required")
        allowlist = list(self.settings.dcr_redirect_host_allowlist or [])
        for uri in redirect_uris:
            if not isinstance(uri, str):
                raise ValueError("redirect_uri must be string")
            self._validate_redirect_uri(uri, allowlist)

        client_id = f"meta_{_new_token(16)}"
        method = body.get("token_endpoint_auth_method") or "none"
        client_secret = None
        if method != "none":
            client_secret = _new_token(24)
        client = OAuthClient(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uris=[str(u) for u in redirect_uris],
            client_name=str(body.get("client_name") or "mcp-client"),
            token_endpoint_auth_method=method,
            grant_types=list(
                body.get("grant_types") or ["authorization_code", "refresh_token"]
            ),
            response_types=list(body.get("response_types") or ["code"]),
            created_at=time.time(),
        )
        self.store.save_client(client)
        out: dict[str, Any] = {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uris": client.redirect_uris,
            "grant_types": client.grant_types,
            "response_types": client.response_types,
            "token_endpoint_auth_method": client.token_endpoint_auth_method,
            "client_id_issued_at": int(client.created_at),
        }
        if client_secret:
            out["client_secret"] = client_secret  # plaintext once only
        return out

    def _validate_redirect_uri(self, uri: str, allowlist: list[str]) -> None:
        from urllib.parse import urlparse

        if not (
            uri.startswith("https://")
            or uri.startswith("http://127.0.0.1")
            or uri.startswith("http://localhost")
            or uri.startswith("cursor://")
            or uri.startswith("claude://")
        ):
            raise ValueError(
                f"redirect_uri not allowed (use https or localhost): {uri!r}"
            )
        if not allowlist:
            return
        parsed = urlparse(uri)
        host = (parsed.hostname or "").lower()
        # custom schemes: match full scheme prefix in allowlist
        if parsed.scheme in ("cursor", "claude"):
            if not any(
                uri.startswith(a) or a.rstrip("/") in uri for a in allowlist
            ):
                raise ValueError(f"redirect_uri scheme/host not in allowlist: {uri!r}")
            return
        ok = False
        for entry in allowlist:
            e = entry.lower().strip()
            if not e:
                continue
            if e.startswith("."):
                if host.endswith(e) or host == e[1:]:
                    ok = True
                    break
            elif host == e or host.endswith("." + e):
                ok = True
                break
        if not ok:
            raise ValueError(
                f"redirect_uri host {host!r} not in META_DCR_REDIRECT_ALLOWLIST"
            )

    def begin_authorize(self, params: dict[str, str]) -> dict[str, Any]:
        self.store.purge_expired()
        client_id = params.get("client_id") or ""
        redirect_uri = params.get("redirect_uri") or ""
        response_type = params.get("response_type") or ""
        state = params.get("state") or ""
        code_challenge = params.get("code_challenge")
        code_challenge_method = params.get("code_challenge_method") or "S256"
        scope = params.get("scope") or DEFAULT_AUTHORIZE_SCOPE
        resource = params.get("resource") or self.resource

        if response_type != "code":
            return {"error": "unsupported_response_type"}
        client = self.store.get_client(client_id)
        if not client:
            return {"error": "invalid_client", "error_description": "Unknown client_id"}
        if redirect_uri not in client.redirect_uris:
            return {
                "error": "invalid_request",
                "error_description": "redirect_uri not registered",
            }
        if not code_challenge:
            return {
                "error": "invalid_request",
                "error_description": "PKCE code_challenge required",
            }
        if code_challenge_method != "S256":
            return {
                "error": "invalid_request",
                "error_description": "only S256 code_challenge_method supported",
            }

        scopes = [s for s in scope.split() if s in DEFAULT_SCOPES] or ["meta:read"]
        pending_id = secrets.token_urlsafe(16)
        payload = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "scopes": scopes,
            "resource": resource,
            "client_name": client.client_name,
            "created_at": time.time(),
        }
        self.store.save_pending(pending_id, payload, ttl=600)
        return {
            "pending_id": pending_id,
            "client_id": client_id,
            "client_name": client.client_name,
            "redirect_uri": redirect_uri,
            "scopes": scopes,
            "state": state,
        }

    def complete_authorize(
        self,
        pending_id: str,
        *,
        password: str,
        approved: bool,
    ) -> dict[str, Any]:
        # Double-submit / browser resend: replay prior redirect if we have it
        prior = self.store.get_completed_redirect(pending_id)
        if prior:
            return {"redirect": prior}

        # Peek first so wrong password does not burn the session
        pending = self.store.get_pending(pending_id)
        if not pending:
            return {
                "error": "invalid_request",
                "error_description": "Unknown or expired session",
                "session_gone": True,
            }

        redirect_uri = pending["redirect_uri"]
        state = pending.get("state") or ""

        if not approved:
            # Consume only when deciding
            if not self.store.pop_pending(pending_id):
                prior = self.store.get_completed_redirect(pending_id)
                if prior:
                    return {"redirect": prior}
                return {
                    "error": "invalid_request",
                    "error_description": "Unknown or expired session",
                    "session_gone": True,
                }
            q = urlencode(
                {
                    "error": "access_denied",
                    "error_description": "User denied access",
                    "state": state,
                }
            )
            redirect = f"{redirect_uri}?{q}"
            self.store.save_completed_redirect(pending_id, redirect)
            return {"redirect": redirect}

        expected = self.settings.oauth_password or self.settings.api_key
        if not expected:
            return {
                "error": "server_error",
                "error_description": "META_OAUTH_PASSWORD or META_API_KEY must be set",
            }
        if not _const_eq(password, expected):
            # Leave pending intact for retry
            return {
                "error": "access_denied",
                "error_description": "Invalid password",
                "retry": True,
                "pending_id": pending_id,
                "client_name": pending["client_name"],
                "scopes": pending["scopes"],
            }

        # Atomic consume — only one concurrent approve issues a code
        if not self.store.pop_pending(pending_id):
            prior = self.store.get_completed_redirect(pending_id)
            if prior:
                return {"redirect": prior}
            return {
                "error": "invalid_request",
                "error_description": "Unknown or expired session",
                "session_gone": True,
            }

        code = _new_token(24)
        self.store.save_auth_code(
            code=code,
            client_id=pending["client_id"],
            redirect_uri=redirect_uri,
            scopes=pending["scopes"],
            code_challenge=pending["code_challenge"],
            code_challenge_method=pending["code_challenge_method"],
            resource=pending.get("resource") or self.resource,
            subject="owner",
        )
        q = urlencode({"code": code, "state": state, "iss": self.issuer})
        redirect = f"{redirect_uri}?{q}"
        self.store.save_completed_redirect(pending_id, redirect)
        return {"redirect": redirect}

    def token(
        self, form: dict[str, str], *, basic_auth: tuple[str, str] | None = None
    ) -> dict[str, Any]:
        grant = form.get("grant_type")
        if grant == "authorization_code":
            return self._token_auth_code(form, basic_auth=basic_auth)
        if grant == "refresh_token":
            return self._token_refresh(form, basic_auth=basic_auth)
        return {"error": "unsupported_grant_type"}

    def _client_id_secret(
        self, form: dict[str, str], basic_auth: tuple[str, str] | None
    ) -> tuple[str, str | None]:
        if basic_auth:
            return basic_auth[0], basic_auth[1] or None
        return form.get("client_id") or "", form.get("client_secret")

    def _token_auth_code(
        self, form: dict[str, str], basic_auth: tuple[str, str] | None
    ) -> dict[str, Any]:
        code = form.get("code") or ""
        redirect_uri = form.get("redirect_uri") or ""
        code_verifier = form.get("code_verifier") or ""
        client_id, client_secret = self._client_id_secret(form, basic_auth)

        client = self.store.get_client(client_id)
        if not client:
            return {"error": "invalid_client"}
        if client.client_secret and not self.store.check_client_secret(
            client_id, client_secret
        ):
            return {"error": "invalid_client"}

        data = self.store.consume_auth_code(code)
        if not data:
            return {"error": "invalid_grant", "error_description": "Invalid or expired code"}
        if data["client_id"] != client_id:
            return {"error": "invalid_grant"}
        if data["redirect_uri"] != redirect_uri:
            return {"error": "invalid_grant", "error_description": "redirect_uri mismatch"}

        if data.get("code_challenge"):
            if not code_verifier:
                return {
                    "error": "invalid_grant",
                    "error_description": "code_verifier required",
                }
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if not _const_eq(challenge, data["code_challenge"]):
                return {
                    "error": "invalid_grant",
                    "error_description": "PKCE verification failed",
                }

        resource = data.get("resource") or self.resource
        return self.store.issue_tokens(
            client_id=client_id,
            scopes=data["scopes"],
            subject=data.get("subject") or "owner",
            resource=resource,
        )

    def _token_refresh(
        self, form: dict[str, str], basic_auth: tuple[str, str] | None
    ) -> dict[str, Any]:
        refresh = form.get("refresh_token") or ""
        client_id, client_secret = self._client_id_secret(form, basic_auth)
        client = self.store.get_client(client_id)
        if not client:
            return {"error": "invalid_client"}
        if client.client_secret and not self.store.check_client_secret(
            client_id, client_secret
        ):
            return {"error": "invalid_client"}
        data = self.store.consume_refresh_token(refresh)
        if not data:
            return {"error": "invalid_grant"}
        if data["client_id"] != client_id:
            return {"error": "invalid_grant"}
        return self.store.issue_tokens(
            client_id=client_id,
            scopes=data["scopes"],
            subject=data.get("subject") or "owner",
            resource=data.get("resource") or self.resource,
        )

    def validate_bearer(
        self, token: str, *, expected_resource: str | None = None
    ) -> AccessTokenView | None:
        expected = expected_resource or self.resource
        at = self.store.validate_access_token(token, expected_resource=expected)
        if not at:
            # Also accept tokens issued without resource (legacy rows) when expected set
            at = self.store.validate_access_token(token, expected_resource=None)
            if not at:
                return None
            if at.resource and expected and at.resource.rstrip("/") != expected.rstrip("/"):
                return None
        return AccessTokenView(
            subject=at.subject,
            client_id=at.client_id,
            scopes=at.scopes,
            expires_at=at.expires_at,
            resource=at.resource,
        )
