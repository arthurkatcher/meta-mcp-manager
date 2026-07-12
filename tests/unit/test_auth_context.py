from meta_manager.edge.auth_context import AuthContext, require_admin, set_auth_context


def test_api_key_has_admin():
    set_auth_context(AuthContext(type="api_key", subject="owner", scopes=["meta:read"]))
    assert require_admin() is None
    set_auth_context(None)


def test_oauth_read_only_denied():
    set_auth_context(AuthContext(type="oauth", subject="owner", scopes=["meta:read"]))
    err = require_admin()
    assert err is not None
    assert err["error"] == "insufficient_scope"
    set_auth_context(None)


def test_oauth_admin_ok():
    set_auth_context(AuthContext(type="oauth", subject="owner", scopes=["meta:admin"]))
    assert require_admin() is None
    set_auth_context(None)
