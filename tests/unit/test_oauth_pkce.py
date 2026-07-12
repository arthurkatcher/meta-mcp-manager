from meta_manager.oauth.flow import generate_pkce


def test_pkce_shapes():
    v, c = generate_pkce()
    assert len(v) >= 32
    assert len(c) >= 32
    assert v != c
