"""SSRF hygiene for outbound HTTP upstreams and OAuth discovery."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class SsrfError(ValueError):
    """URL blocked by SSRF policy."""


_BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "metadata.google",
    }
)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or (ip.version == 4 and ip in ipaddress.ip_network("169.254.0.0/16"))
        or (ip.version == 6 and ip in ipaddress.ip_network("fd00::/8"))
    )


def validate_outbound_url(url: str, *, allow_private: bool = True) -> None:
    """Raise SsrfError if URL scheme/host is unsafe for outbound fetch.

    When ``allow_private`` is True (default for self-host/local MCP), loopback
    and RFC1918 targets are allowed. Cloud metadata hostnames are always blocked.
    """
    if not url or not isinstance(url, str):
        raise SsrfError("URL is required")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SsrfError(f"Unsupported URL scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise SsrfError("URL missing host")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".metadata.google.internal"):
        raise SsrfError(f"Blocked metadata host: {host}")

    # Literal IP
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None  # hostname

    if ip is not None:
        # Always block cloud metadata IP even when private URLs are allowed
        if ip.version == 4 and ip == ipaddress.ip_address("169.254.169.254"):
            raise SsrfError("Blocked cloud metadata IP")
        if ip.is_unspecified or ip.is_multicast:
            raise SsrfError(f"Blocked IP: {host}")
        if not allow_private and _is_blocked_ip(ip):
            raise SsrfError(f"Private/reserved IP not allowed: {host}")
        return

    if allow_private:
        return

    # Resolve hostname and reject if any answer is private
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise SsrfError(f"DNS resolution failed for {host}: {e}") from e
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_blocked_ip(ip):
            raise SsrfError(f"Host {host} resolves to blocked address {addr}")
