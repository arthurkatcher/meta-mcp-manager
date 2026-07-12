import pytest

from meta_manager.runtime.ssrf import SsrfError, validate_outbound_url


def test_allow_loopback_when_private_ok():
    validate_outbound_url("http://127.0.0.1:8080/mcp", allow_private=True)
    validate_outbound_url("https://localhost/mcp", allow_private=True)


def test_block_metadata_always():
    with pytest.raises(SsrfError):
        validate_outbound_url("http://169.254.169.254/latest", allow_private=True)
    with pytest.raises(SsrfError):
        validate_outbound_url(
            "http://metadata.google.internal/", allow_private=True
        )


def test_block_private_when_disallowed():
    with pytest.raises(SsrfError):
        validate_outbound_url("http://10.0.0.5/mcp", allow_private=False)
    with pytest.raises(SsrfError):
        validate_outbound_url("http://127.0.0.1/mcp", allow_private=False)


def test_block_bad_scheme():
    with pytest.raises(SsrfError):
        validate_outbound_url("file:///etc/passwd", allow_private=True)
