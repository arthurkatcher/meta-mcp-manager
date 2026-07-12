from meta_manager.edge.mcp_server import _decode_cursor, _encode_cursor


def test_cursor_roundtrip():
    c = _encode_cursor(50)
    assert _decode_cursor(c) == 50
    assert _decode_cursor(None) == 0
