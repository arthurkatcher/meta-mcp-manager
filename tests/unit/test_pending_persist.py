"""Pending authorize survives store round-trip (restart simulation)."""

from meta_manager.config.models import AppSettings
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import InboundOAuthStore


def test_pending_survives_new_as_instance(tmp_path):
    settings = AppSettings(
        api_key="k",
        oauth_password="k",
        public_base_url="http://127.0.0.1:8080",
    )
    db = tmp_path / "in.db"
    store = InboundOAuthStore(db)
    as1 = InboundAuthServer(store, settings)
    reg = as1.register_client(
        {
            "client_name": "c",
            "redirect_uris": ["http://127.0.0.1:9/cb"],
            "token_endpoint_auth_method": "none",
        }
    )
    import base64
    import hashlib
    import secrets

    v = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    ch = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    begin = as1.begin_authorize(
        {
            "response_type": "code",
            "client_id": reg["client_id"],
            "redirect_uri": "http://127.0.0.1:9/cb",
            "state": "s",
            "code_challenge": ch,
            "code_challenge_method": "S256",
            "scope": "meta:read",
        }
    )
    pid = begin["pending_id"]
    store.close()

    # "restart"
    store2 = InboundOAuthStore(db)
    as2 = InboundAuthServer(store2, settings)
    done = as2.complete_authorize(pid, password="k", approved=True)
    assert "redirect" in done
    assert "code=" in done["redirect"]
    store2.close()
