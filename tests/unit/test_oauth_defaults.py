"""Default OAuth scope is meta:read + meta:invoke; atomic code consume."""

from meta_manager.config.models import AppSettings
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import InboundOAuthStore


def _setup(tmp_path):
    settings = AppSettings(
        api_key="test-api-key-16chars",
        oauth_password="test-api-key-16chars",
        public_base_url="http://127.0.0.1:8080",
    )
    store = InboundOAuthStore(tmp_path / "in.db")
    asrv = InboundAuthServer(store, settings)
    reg = asrv.register_client(
        {
            "client_name": "c",
            "redirect_uris": ["http://127.0.0.1:9/cb"],
            "token_endpoint_auth_method": "none",
        }
    )
    return asrv, store, reg["client_id"]


def test_default_scope_is_read_and_invoke(tmp_path):
    import base64
    import hashlib
    import secrets

    asrv, store, client_id = _setup(tmp_path)
    v = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    ch = (
        base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    begin = asrv.begin_authorize(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9/cb",
            "state": "s",
            "code_challenge": ch,
            "code_challenge_method": "S256",
            # no scope
        }
    )
    assert begin["scopes"] == ["meta:read", "meta:invoke"]
    assert "meta:admin" not in begin["scopes"]
    store.close()


def test_atomic_code_consume(tmp_path):
    store = InboundOAuthStore(tmp_path / "c.db")
    store.save_auth_code(
        code="code1",
        client_id="c",
        redirect_uri="http://127.0.0.1/cb",
        scopes=["meta:read"],
        code_challenge="x",
        code_challenge_method="S256",
        resource="http://127.0.0.1/mcp",
        subject="owner",
    )
    first = store.consume_auth_code("code1")
    second = store.consume_auth_code("code1")
    assert first is not None
    assert first["client_id"] == "c"
    assert second is None
    store.close()
