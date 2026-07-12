"""Inbound tokens hashed at rest; DCR token; invoke scope."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time

from meta_manager.config.models import AppSettings
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import (
    InboundOAuthStore,
    hash_secret,
    verify_secret,
)


def _pkce():
    v = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    ch = (
        base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    return v, ch


def test_hash_secret_roundtrip():
    h = hash_secret("plain-token")
    assert h.startswith("sha256:")
    assert verify_secret(h, "plain-token")
    assert not verify_secret(h, "other")


def test_access_token_stored_hashed(tmp_path):
    store = InboundOAuthStore(tmp_path / "t.db")
    tokens = store.issue_tokens(
        client_id="c",
        scopes=["meta:read"],
        subject="owner",
        resource="http://x/mcp",
    )
    plain = tokens["access_token"]
    rows = store._conn.execute("SELECT token FROM access_tokens").fetchall()
    assert rows
    assert rows[0][0] == hash_secret(plain)
    assert plain not in rows[0][0]
    view = store.validate_access_token(plain)
    assert view is not None
    assert view.client_id == "c"
    store.close()


def test_full_oauth_flow_with_hashed_tokens(tmp_path):
    settings = AppSettings(
        api_key="test-api-key-16chars",
        oauth_password="test-api-key-16chars",
        public_base_url="http://127.0.0.1:8080",
    )
    store = InboundOAuthStore(tmp_path / "in.db")
    asrv = InboundAuthServer(store, settings)
    reg = asrv.register_client(
        {
            "client_name": "Claude",
            "redirect_uris": ["http://127.0.0.1:9/cb"],
            "token_endpoint_auth_method": "none",
        }
    )
    v, ch = _pkce()
    begin = asrv.begin_authorize(
        {
            "response_type": "code",
            "client_id": reg["client_id"],
            "redirect_uri": "http://127.0.0.1:9/cb",
            "state": "s",
            "code_challenge": ch,
            "code_challenge_method": "S256",
            "scope": "meta:read meta:invoke",
        }
    )
    done = asrv.complete_authorize(
        begin["pending_id"], password="test-api-key-16chars", approved=True
    )
    from urllib.parse import parse_qs, urlparse

    code = parse_qs(urlparse(done["redirect"]).query)["code"][0]
    code_rows = store._conn.execute("SELECT code FROM auth_codes").fetchall()
    assert all(r[0].startswith("sha256:") for r in code_rows)

    tokens = asrv.token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://127.0.0.1:9/cb",
            "client_id": reg["client_id"],
            "code_verifier": v,
        }
    )
    assert "access_token" in tokens
    view = asrv.validate_bearer(tokens["access_token"])
    assert view is not None
    assert view.has_scope("meta:invoke")
    store.close()


def test_dcr_requires_token(tmp_path):
    settings = AppSettings(
        dcr_registration_token="reg-secret-token",
        public_base_url="http://127.0.0.1:8080",
    )
    asrv = InboundAuthServer(InboundOAuthStore(tmp_path / "d.db"), settings)
    try:
        asrv.register_client(
            {"redirect_uris": ["http://127.0.0.1/cb"], "client_name": "x"}
        )
        assert False, "expected PermissionError"
    except PermissionError:
        pass
    out = asrv.register_client(
        {"redirect_uris": ["http://127.0.0.1/cb"], "client_name": "x"},
        registration_token="reg-secret-token",
    )
    assert "client_id" in out


def test_dcr_host_allowlist(tmp_path):
    settings = AppSettings(
        dcr_redirect_host_allowlist=["claude.ai", ".openai.com"],
        public_base_url="http://127.0.0.1:8080",
    )
    asrv = InboundAuthServer(InboundOAuthStore(tmp_path / "a.db"), settings)
    try:
        asrv.register_client(
            {"redirect_uris": ["https://evil.example/cb"], "client_name": "x"}
        )
        assert False
    except ValueError:
        pass
    out = asrv.register_client(
        {
            "redirect_uris": ["https://claude.ai/callback"],
            "client_name": "Claude",
        }
    )
    assert out["client_name"] == "Claude"


def test_require_invoke_scope_blocks_read_only():
    from meta_manager.edge.auth_context import (
        AuthContext,
        require_invoke,
        set_auth_context,
    )

    set_auth_context(
        AuthContext(type="oauth", subject="o", scopes=["meta:read"], client_id="c")
    )
    denied = require_invoke()
    assert denied is not None
    assert denied["error"] == "insufficient_scope"
    set_auth_context(
        AuthContext(
            type="oauth",
            subject="o",
            scopes=["meta:read", "meta:invoke"],
            client_id="c",
        )
    )
    assert require_invoke() is None
    set_auth_context(None)


def test_activity_retention_purge(tmp_path):
    from meta_manager.audit.logger import AuditLogger

    log = AuditLogger(tmp_path / "a.db")
    log.log_meta(meta_tool="stats", duration_ms=1, ok=True, actor_type="api_key")
    log.store._conn.execute(
        "UPDATE activity SET ts = ?", (time.time() - 40 * 86400,)
    )
    log.store._conn.commit()
    n = log.purge_older_than(30)
    assert n == 1
    _, total = log.list_events()
    assert total == 0
    log.close()
