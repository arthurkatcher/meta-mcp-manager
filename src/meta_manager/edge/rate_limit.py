"""Sliding-window rate limiters for OAuth and meta-tool surfaces."""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    def __init__(self, *, max_events: int, window_seconds: float):
        self.max_events = max_events
        self.window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            q = self._events[key]
            cutoff = now - self.window
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_events:
                return False
            q.append(now)
            return True

    def reset(self, key: str | None = None) -> None:
        """Test helper: clear one key or all."""
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return max(1.0, float(raw))
    except ValueError:
        return default


# OAuth / public endpoints (per IP)
REGISTER_LIMITER = SlidingWindowRateLimiter(max_events=20, window_seconds=60.0)
TOKEN_LIMITER = SlidingWindowRateLimiter(max_events=60, window_seconds=60.0)
AUTHORIZE_LIMITER = SlidingWindowRateLimiter(max_events=30, window_seconds=60.0)
AUTHORIZE_POST_LIMITER = SlidingWindowRateLimiter(max_events=10, window_seconds=60.0)
AUTHORIZE_PENDING_LIMITER = SlidingWindowRateLimiter(max_events=5, window_seconds=900.0)

# Meta-tools (per principal). Defaults can be tuned via env.
# call_tool is the expensive/side-effect path — tighter by default.
CALL_TOOL_LIMITER = SlidingWindowRateLimiter(
    max_events=_int_env("META_RATE_CALL_TOOL", 60),
    window_seconds=_float_env("META_RATE_WINDOW_SEC", 60.0),
)
# manage_servers / manage_auth — privileged mutations
MANAGE_LIMITER = SlidingWindowRateLimiter(
    max_events=_int_env("META_RATE_MANAGE", 30),
    window_seconds=_float_env("META_RATE_WINDOW_SEC", 60.0),
)
# search / list / get_schema / stats — catalog reads
CATALOG_LIMITER = SlidingWindowRateLimiter(
    max_events=_int_env("META_RATE_CATALOG", 180),
    window_seconds=_float_env("META_RATE_WINDOW_SEC", 60.0),
)


def client_key(request_client: str | None, fallback: str = "unknown") -> str:
    return request_client or fallback


def principal_key(auth: object | None) -> str:
    """Stable rate-limit bucket for an AuthContext-like object."""
    if auth is None:
        return "anon"
    typ = getattr(auth, "type", None) or "anonymous"
    subject = getattr(auth, "subject", None) or ""
    client_id = getattr(auth, "client_id", None) or ""
    if typ == "api_key":
        return f"api_key:{subject or 'owner'}"
    if typ == "oauth":
        return f"oauth:{client_id or subject or 'unknown'}"
    return f"anon:{subject or 'unknown'}"


def rate_limited_error(*, tool: str, retry_after: float = 60.0) -> dict:
    return {
        "ok": False,
        "error": "rate_limited",
        "error_description": (
            f"Rate limit exceeded for {tool}. Slow down and retry. "
            "Tune META_RATE_CALL_TOOL / META_RATE_MANAGE / META_RATE_CATALOG."
        ),
        "tool": tool,
        "retry_after_seconds": retry_after,
    }
