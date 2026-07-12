"""Inbound OAuth (Claude/ChatGPT → Meta) unit tests."""

from __future__ import annotations

import base64
import hashlib

from meta_manager.config.models import AppSettings
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import InboundOAuthStore


def _pkce() -> tuple[str, str]:
    import secrets

    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    return verifier, challenge


def test_full_inbound_code_flow(tmp_path):
    settings = AppSettings(
        host="127.0.0.1",
        port=8080,
        api_key="secret-key",
        oauth_password="secret-key",
        public_base_url="http://127.0.0.1:8080",
        data_dir=str(tmp_path),
    )
    store = InboundOAuthStore(tmp_path / "in.db")
    asrv = InboundAuthServer(store, settings)

    reg = asrv.register_client(
        {
            "client_name": "test-claude",
            "redirect_uris": ["http://127.0.0.1:9999/callback"],
            "token_endpoint_auth_method": "none",
        }
    )
    assert "client_id" in reg
    client_id = reg["client_id"]

    verifier, challenge = _pkce()
    begin = asrv.begin_authorize(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9999/callback",
            "state": "xyz",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "meta:read meta:admin",
            "resource": "http://127.0.0.1:8080/mcp",
        }
    )
    assert "pending_id" in begin

    done = asrv.complete_authorize(
        begin["pending_id"], password="secret-key", approved=True
    )
    assert "redirect" in done
    assert "code=" in done["redirect"]

    # extract code
    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(done["redirect"]).query)
    code = qs["code"][0]

    tokens = asrv.token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://127.0.0.1:9999/callback",
            "client_id": client_id,
            "code_verifier": verifier,
        }
    )
    assert "access_token" in tokens
    assert "refresh_token" in tokens

    view = asrv.validate_bearer(tokens["access_token"])
    assert view is not None
    assert view.has_scope("meta:read")

    # wrong password
    begin2 = asrv.begin_authorize(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9999/callback",
            "state": "s2",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    bad = asrv.complete_authorize(
        begin2["pending_id"], password="nope", approved=True
    )
    assert bad.get("retry") is True

    store.close()


def test_prm_and_as_metadata(tmp_path):
    settings = AppSettings(public_base_url="https://example.test")
    asrv = InboundAuthServer(InboundOAuthStore(tmp_path / "x.db"), settings)
    prm = asrv.protected_resource_metadata()
    assert prm["resource"] == "https://example.test/mcp"
    assert prm["logo_uri"].endswith("/static/logo.svg")
    assert prm["resource_tos_uri"].endswith("/legal/terms")
    assert prm["resource_policy_uri"].endswith("/legal/privacy")
    assert prm["resource_documentation"].endswith("/docs")
    meta = asrv.authorization_server_metadata()
    assert meta["authorization_endpoint"].endswith("/oauth/authorize")
    assert meta["registration_endpoint"].endswith("/oauth/register")


def test_logo_asset_exists():
    from meta_manager.app import _static_file

    loaded = _static_file("logo.svg")
    assert loaded is not None
    data, ctype = loaded
    assert b"<svg" in data
    assert "svg" in ctype
