"""OAuth 2.1 Authorization Code + PKCE for upstream MCP servers."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

import httpx

from meta_manager.config.models import ServerConfig
from meta_manager.oauth.vault import TokenVault

logger = logging.getLogger(__name__)


class OAuthError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_pkce() -> tuple[str, str]:
    """Return (code_verifier, code_challenge S256)."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


@dataclass
class PendingAuth:
    server_id: str
    state: str
    code_verifier: str
    authorization_endpoint: str
    token_endpoint: str
    client_id: str
    client_secret: str | None
    redirect_uri: str
    resource: str
    scopes: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    registration_endpoint: str | None = None


class OAuthManager:
    """Discover AS metadata, run PKCE login, persist tokens."""

    def __init__(
        self,
        vault: TokenVault,
        *,
        public_base_url: str,
        callback_path: str = "/oauth/callback",
        allow_private_urls: bool = True,
    ):
        self.vault = vault
        self.public_base_url = public_base_url.rstrip("/")
        self.callback_path = callback_path
        self.allow_private_urls = allow_private_urls
        self._pending: dict[str, PendingAuth] = {}  # hot cache; vault is durable

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_base_url}{self.callback_path}"

    def _pending_to_dict(self, p: PendingAuth) -> dict[str, Any]:
        return {
            "server_id": p.server_id,
            "state": p.state,
            "code_verifier": p.code_verifier,
            "authorization_endpoint": p.authorization_endpoint,
            "token_endpoint": p.token_endpoint,
            "client_id": p.client_id,
            "client_secret": p.client_secret,
            "redirect_uri": p.redirect_uri,
            "resource": p.resource,
            "scopes": list(p.scopes),
            "created_at": p.created_at,
            "registration_endpoint": p.registration_endpoint,
        }

    def _pending_from_dict(self, d: dict[str, Any]) -> PendingAuth:
        return PendingAuth(
            server_id=d["server_id"],
            state=d["state"],
            code_verifier=d["code_verifier"],
            authorization_endpoint=d["authorization_endpoint"],
            token_endpoint=d["token_endpoint"],
            client_id=d["client_id"],
            client_secret=d.get("client_secret"),
            redirect_uri=d["redirect_uri"],
            resource=d["resource"],
            scopes=list(d.get("scopes") or []),
            created_at=float(d.get("created_at") or time.time()),
            registration_endpoint=d.get("registration_endpoint"),
        )

    def _store_pending(self, pending: PendingAuth) -> None:
        # drop other pending for same server (memory + vault)
        self._pending = {
            k: v for k, v in self._pending.items() if v.server_id != pending.server_id
        }
        self.vault.delete_pending_for_server(pending.server_id)
        self._pending[pending.state] = pending
        self.vault.save_pending(pending.state, self._pending_to_dict(pending), ttl=900)

    def _load_pending(self, state: str) -> PendingAuth | None:
        p = self._pending.pop(state, None)
        if p is not None:
            self.vault.pop_pending(state)
            return p
        data = self.vault.pop_pending(state)
        if not data:
            return None
        return self._pending_from_dict(data)

    def status(self, server_id: str) -> dict[str, Any]:
        data = self.vault.load(server_id)
        if not data:
            # pending?
            for p in self._pending.values():
                if p.server_id == server_id:
                    return {
                        "server_id": server_id,
                        "status": "pending",
                        "expires_at": None,
                        "scopes": p.scopes,
                    }
            vault_pending = self.vault.get_pending_for_server(server_id)
            if vault_pending:
                return {
                    "server_id": server_id,
                    "status": "pending",
                    "expires_at": None,
                    "scopes": vault_pending.get("scopes") or [],
                }
            return {
                "server_id": server_id,
                "status": "none",
                "expires_at": None,
                "scopes": [],
            }
        exp = data.get("expires_at")
        status = "authorized"
        if exp is not None and float(exp) < time.time():
            if data.get("refresh_token"):
                status = "expired"  # refreshable
            else:
                status = "expired"
        return {
            "server_id": server_id,
            "status": status,
            "expires_at": exp,
            "scopes": data.get("scopes") or [],
            "token_type": data.get("token_type", "Bearer"),
            "has_refresh_token": bool(data.get("refresh_token")),
        }

    def authorization_header(self, server_id: str) -> str | None:
        data = self.vault.load(server_id)
        if not data or not data.get("access_token"):
            return None
        exp = data.get("expires_at")
        if exp is not None and float(exp) < time.time() - 30:
            return None  # caller should refresh
        ttype = data.get("token_type") or "Bearer"
        return f"{ttype} {data['access_token']}"

    async def start_login(
        self,
        server_id: str,
        cfg: ServerConfig,
        *,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        if not cfg.url:
            raise OAuthError("OAuth login requires an HTTP/SSE server with url")

        meta = await self._discover(cfg.url)
        client_id, client_secret = await self._resolve_client(meta, cfg)

        verifier, challenge = generate_pkce()
        state = secrets.token_urlsafe(24)
        scope_list = scopes or (
            list(cfg.auth.scopes) if cfg.auth and cfg.auth.scopes else meta.get("scopes") or []
        )
        resource = meta["resource"]

        pending = PendingAuth(
            server_id=server_id,
            state=state,
            code_verifier=verifier,
            authorization_endpoint=meta["authorization_endpoint"],
            token_endpoint=meta["token_endpoint"],
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=self.redirect_uri,
            resource=resource,
            scopes=scope_list,
            registration_endpoint=meta.get("registration_endpoint"),
        )
        self._store_pending(pending)

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self.redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource,
        }
        if scope_list:
            params["scope"] = " ".join(scope_list)

        auth_url = f"{meta['authorization_endpoint']}?{urlencode(params)}"
        return {
            "server_id": server_id,
            "status": "pending",
            "authorization_url": auth_url,
            "redirect_uri": self.redirect_uri,
            "state": state,
            "expires_in": 600,
            "instructions": (
                "Open authorization_url in a browser, complete consent, "
                "then call manage_auth(action='status') or wait for redirect to complete."
            ),
        }

    async def handle_callback(self, code: str, state: str) -> dict[str, Any]:
        pending = self._load_pending(state)
        if not pending:
            raise OAuthError("Unknown or expired OAuth state")
        if time.time() - pending.created_at > 900:
            raise OAuthError("OAuth state expired")

        token_data = await self._exchange_code(pending, code)
        self.vault.save(pending.server_id, token_data)
        return {
            "server_id": pending.server_id,
            "status": "authorized",
            "expires_at": token_data.get("expires_at"),
            "scopes": token_data.get("scopes") or pending.scopes,
        }

    async def refresh(self, server_id: str) -> dict[str, Any]:
        data = self.vault.load(server_id)
        if not data or not data.get("refresh_token"):
            raise OAuthError("No refresh_token stored for server")
        token_endpoint = data.get("token_endpoint")
        client_id = data.get("client_id")
        if not token_endpoint or not client_id:
            raise OAuthError("Missing token_endpoint/client_id in vault; re-login required")

        form = {
            "grant_type": "refresh_token",
            "refresh_token": data["refresh_token"],
            "client_id": client_id,
        }
        if data.get("client_secret"):
            form["client_secret"] = data["client_secret"]
        if data.get("resource"):
            form["resource"] = data["resource"]

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(token_endpoint, data=form)
            if resp.status_code >= 400:
                raise OAuthError(f"Refresh failed: {resp.status_code} {resp.text[:300]}")
            body = resp.json()

        merged = dict(data)
        merged["access_token"] = body["access_token"]
        if body.get("refresh_token"):
            merged["refresh_token"] = body["refresh_token"]
        if body.get("token_type"):
            merged["token_type"] = body["token_type"]
        if "expires_in" in body:
            merged["expires_at"] = time.time() + float(body["expires_in"])
        if body.get("scope"):
            merged["scopes"] = str(body["scope"]).split()
        self.vault.save(server_id, merged)
        return self.status(server_id)

    def logout(self, server_id: str) -> dict[str, Any]:
        self.vault.delete(server_id)
        self._pending = {
            k: v for k, v in self._pending.items() if v.server_id != server_id
        }
        self.vault.delete_pending_for_server(server_id)
        return {"server_id": server_id, "status": "none"}

    async def ensure_fresh_token(self, server_id: str) -> str | None:
        """Return Authorization header value, refreshing if needed."""
        data = self.vault.load(server_id)
        if not data:
            return None
        exp = data.get("expires_at")
        if exp is not None and float(exp) < time.time() + 60 and data.get("refresh_token"):
            try:
                await self.refresh(server_id)
            except OAuthError as e:
                logger.warning("proactive refresh failed for %s: %s", server_id, e)
        return self.authorization_header(server_id)

    async def _discover(self, mcp_url: str) -> dict[str, Any]:
        """Discover protected resource + authorization server metadata."""
        from meta_manager.runtime.ssrf import validate_outbound_url

        validate_outbound_url(mcp_url, allow_private=self.allow_private_urls)
        parsed = urlparse(mcp_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        resource = mcp_url.rstrip("/")

        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            # 1) Protected Resource Metadata (RFC 9728)
            prm_urls = [
                urljoin(origin + "/", ".well-known/oauth-protected-resource"),
                urljoin(mcp_url.rstrip("/") + "/", ".well-known/oauth-protected-resource"),
            ]
            # also try path-aware form
            if parsed.path and parsed.path not in ("/", ""):
                prm_urls.insert(
                    0,
                    f"{origin}/.well-known/oauth-protected-resource{parsed.path.rstrip('/')}",
                )

            prm: dict[str, Any] = {}
            www_meta: str | None = None
            for u in prm_urls:
                try:
                    r = await client.get(u)
                    if r.status_code == 200 and r.headers.get("content-type", "").startswith(
                        "application/json"
                    ):
                        prm = r.json()
                        break
                    if r.status_code == 200:
                        try:
                            prm = r.json()
                            break
                        except Exception:
                            pass
                except Exception:
                    continue

            # 2) Probe MCP for WWW-Authenticate if no PRM
            if not prm:
                try:
                    r = await client.post(
                        mcp_url,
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
                            "Accept": "application/json, text/event-stream",
                            "Content-Type": "application/json",
                        },
                    )
                    www = r.headers.get("www-authenticate", "")
                    if "resource_metadata=" in www:
                        # extract URL
                        import re

                        m = re.search(r'resource_metadata="([^"]+)"', www)
                        if not m:
                            m = re.search(r"resource_metadata=([^\s,]+)", www)
                        if m:
                            www_meta = m.group(1).strip('"')
                    if r.status_code == 401 and www_meta:
                        r2 = await client.get(www_meta)
                        if r2.status_code == 200:
                            prm = r2.json()
                except Exception as e:
                    logger.debug("probe failed: %s", e)

            as_list = prm.get("authorization_servers") or []
            if not as_list:
                # fallback: same origin as OAuth AS
                as_list = [origin]
            as_issuer = as_list[0].rstrip("/")

            # 3) Authorization Server Metadata
            as_meta_urls = [
                f"{as_issuer}/.well-known/oauth-authorization-server",
                f"{as_issuer}/.well-known/openid-configuration",
            ]
            as_meta: dict[str, Any] = {}
            for u in as_meta_urls:
                try:
                    r = await client.get(u)
                    if r.status_code == 200:
                        as_meta = r.json()
                        break
                except Exception:
                    continue
            if not as_meta:
                raise OAuthError(
                    f"Could not discover OAuth metadata for {mcp_url}. "
                    "Server may not support OAuth; use headers/API key instead."
                )

            auth_ep = as_meta.get("authorization_endpoint")
            token_ep = as_meta.get("token_endpoint")
            if not auth_ep or not token_ep:
                raise OAuthError("AS metadata missing authorization_endpoint or token_endpoint")

            scopes = prm.get("scopes_supported") or as_meta.get("scopes_supported") or []
            return {
                "resource": prm.get("resource") or resource,
                "authorization_endpoint": auth_ep,
                "token_endpoint": token_ep,
                "registration_endpoint": as_meta.get("registration_endpoint"),
                "scopes": list(scopes) if scopes else [],
                "issuer": as_issuer,
            }

    async def _resolve_client(
        self, meta: dict[str, Any], cfg: ServerConfig
    ) -> tuple[str, str | None]:
        if cfg.auth and cfg.auth.CLIENT_ID:
            return cfg.auth.CLIENT_ID, cfg.auth.CLIENT_SECRET

        reg = meta.get("registration_endpoint")
        if not reg:
            raise OAuthError(
                "No CLIENT_ID in server auth config and AS has no dynamic registration. "
                "Add auth.CLIENT_ID (and optional CLIENT_SECRET) to the server config."
            )

        body = {
            "client_name": "meta-manager",
            "redirect_uris": [self.redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "application_type": "native",
        }
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(reg, json=body)
            if r.status_code >= 400:
                raise OAuthError(f"Dynamic client registration failed: {r.status_code} {r.text[:300]}")
            data = r.json()
        client_id = data.get("client_id")
        if not client_id:
            raise OAuthError("DCR response missing client_id")
        return client_id, data.get("client_secret")

    async def _exchange_code(self, pending: PendingAuth, code: str) -> dict[str, Any]:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": pending.client_id,
            "code_verifier": pending.code_verifier,
            "resource": pending.resource,
        }
        if pending.client_secret:
            form["client_secret"] = pending.client_secret

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(pending.token_endpoint, data=form)
            if resp.status_code >= 400:
                raise OAuthError(f"Token exchange failed: {resp.status_code} {resp.text[:400]}")
            body = resp.json()

        if "access_token" not in body:
            raise OAuthError(f"Token response missing access_token: {body}")

        expires_at = None
        if "expires_in" in body:
            expires_at = time.time() + float(body["expires_in"])

        scopes = pending.scopes
        if body.get("scope"):
            scopes = str(body["scope"]).split()

        return {
            "access_token": body["access_token"],
            "refresh_token": body.get("refresh_token"),
            "token_type": body.get("token_type", "Bearer"),
            "expires_at": expires_at,
            "scopes": scopes,
            "client_id": pending.client_id,
            "client_secret": pending.client_secret,
            "token_endpoint": pending.token_endpoint,
            "resource": pending.resource,
        }
