"""Shared per-identity sliding-window rate limiter (P6, B6).

Extracted from ``mcp_web_search_service._web_search_rate_ok`` (the proven
F3 implementation) so the OWU SearXNG proxy route can enforce the same
semantics with its own cap. In-process state is sufficient — the platform
runs a single FastAPI worker (same note as the MCP original).

Semantics: 60 s sliding window per ``(bucket, identity)``. A call is
recorded only when allowed. ``limit <= 0`` disables the cap (operator
kill-switch style, mirrors ``mcp_web_search_rate_limit_per_min``).
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock

WINDOW_SECONDS: float = 60.0

_calls: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_lock = Lock()


def sliding_window_ok(
    bucket: str, identity: str, limit: int, window_seconds: float = WINDOW_SECONDS
) -> bool:
    """Record one call for ``(bucket, identity)``; False when the cap is hit."""
    if limit <= 0:
        return True
    now = time.monotonic()
    with _lock:
        calls = _calls[(bucket, identity)]
        cutoff = now - window_seconds
        while calls and calls[0] <= cutoff:
            calls.popleft()
        if len(calls) >= limit:
            return False
        calls.append(now)
        return True


def reset_rate_state() -> None:
    """Drop all recorded windows (tests)."""
    with _lock:
        _calls.clear()
