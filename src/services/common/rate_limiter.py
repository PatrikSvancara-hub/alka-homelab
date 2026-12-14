"""
Per-identity rate limiter for Alka-Homelab.

Imported by the shared dependencies in ``src.services.api.auth``
(``rate_limit_only`` for anonymous endpoints, ``require_auth_rl`` for
authenticated ones). Every uvicorn process in the stack mounts
controllers via those dependencies, so a single Redis-backed sorted
set per identity yields a true platform-wide cap rather than the
per-process counter that lived here before the Redis migration.

Primary backend: Redis sliding-window log (sorted set per identity).
Falls back to in-memory ``_SlidingWindowLimiter`` per request when
Redis is unreachable, so the limiter stays operational if Redis flaps.

Per-identity buckets — authenticated identity preferred, IP fallback.
Whitelist bypass for trusted automation identities (n8n, CLI scripts).

Algorithm (Redis path):
    ZADD alka:rate:<id> <ts_ms> <ts_ms>                   record current attempt
    ZREMRANGEBYSCORE alka:rate:<id> 0 (ts_ms - 60_000)    drop attempts outside window
    count = ZCARD alka:rate:<id>                          attempts in current window
    EXPIRE alka:rate:<id> 60                              auto-clean idle keys
    if count > limit: 429 + Retry-After (from oldest score)

Trade-offs:
  - 4 Redis ops per request (pipelined → ~1 RTT, ~1 ms). Negligible.
  - Sorted-set entries grow per-request inside the window; bounded by
    ``rate_limit_per_minute`` per identity. ZCARD is O(log N).
  - On any Redis exception this request transparently falls through to
    the in-memory limiter. No sticky mode — once Redis recovers the
    next request goes back to the Redis path.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from src.common.enums.api.header_type import HeaderType
from src.core.config import settings
from src.services.common import redis_client as _redis

logger = logging.getLogger(__name__)

_RATE_KEY_PREFIX = "alka:rate:"
_WINDOW_SECONDS = 60


class _SlidingWindowLimiter:
    """In-memory fallback — preserves the original semantics when Redis is down."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, identity: str) -> tuple[bool, int]:
        now = time.monotonic()
        bucket = self._buckets[identity]
        cutoff = now - self.window
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            retry_after = int(bucket[0] + self.window - now) + 1
            return False, max(retry_after, 1)
        bucket.append(now)
        return True, 0

    def reset(self) -> None:
        self._buckets.clear()


_fallback: _SlidingWindowLimiter | None = None


def _get_fallback() -> _SlidingWindowLimiter:
    global _fallback
    if _fallback is None:
        _fallback = _SlidingWindowLimiter(
            max_requests=settings.rate_limit_per_minute,
            window_seconds=_WINDOW_SECONDS,
        )
    return _fallback


def reset_limiter() -> None:
    """Drop both Redis singleton state and the in-memory fallback. Used by tests.

    The async Redis pool is reset lazily — next ``get_client()`` call
    re-initializes against current settings.
    """
    global _fallback
    _fallback = None
    _redis._initialized = False
    _redis._available = False
    _redis._pool = None


def _client_identity(request: Request, auth_id: str) -> str:
    """Pick a bucket key — prefer authenticated identity, fall back to IP.

    Caddy passes the original LAN IP via ``X-Forwarded-For``; without it we
    use the direct ``request.client.host`` (the Docker network address, which
    collapses everyone behind Caddy into one bucket — degraded but safe).
    """
    if auth_id:
        return f"auth:{auth_id}"
    fwd = request.headers.get(HeaderType.X_FORWARDED_FOR, "")
    if fwd:
        return f"ip:{fwd.split(',')[0].strip()}"
    return f"ip:{request.client.host if request.client else 'unknown'}"


async def _check_redis(identity: str) -> tuple[bool, int]:
    """Sliding-window log check via Redis sorted set.

    Raises on Redis error so the caller can fall back to in-memory.
    """
    client = await _redis.get_client()
    if client is None:
        raise RuntimeError("redis unavailable")

    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - _WINDOW_SECONDS * 1000
    key = f"{_RATE_KEY_PREFIX}{identity}"
    limit = settings.rate_limit_per_minute

    pipe = client.pipeline(transaction=True)
    pipe.zremrangebyscore(key, 0, cutoff_ms)
    pipe.zadd(key, {str(now_ms): now_ms})
    pipe.zcard(key)
    pipe.expire(key, _WINDOW_SECONDS)
    _, _, count, _ = await pipe.execute()

    if count > limit:
        oldest = await client.zrange(key, 0, 0, withscores=True)
        if oldest:
            oldest_ms = int(oldest[0][1])
            retry_after = max(1, int((oldest_ms + _WINDOW_SECONDS * 1000 - now_ms) / 1000) + 1)
        else:
            retry_after = _WINDOW_SECONDS
        return False, retry_after
    return True, 0


async def enforce_rate_limit(request: Request, auth_id: str) -> None:
    """Apply the configured limit. Redis-backed with in-memory fallback.

    No-op when ``RATE_LIMIT_ENABLED=false``. Whitelisted identities
    (``RATE_LIMIT_BYPASS``) skip the check — use for known automation
    accounts that run long batches.

    Bypass matching covers both auth and IP buckets:

      * authenticated paths bypass when ``auth_id`` itself is in the
        list (legacy behaviour — n8n / batch automation accounts);
      * anonymous paths (``rate_limit_only``) bypass when the
        ``ip:<addr>`` identity computed from ``request.client.host`` /
        ``X-Forwarded-For`` is in the list (lets the operator
        whitelist a known LAN proxy without re-introducing auth).

    Raises:
        HTTPException 429 with a ``Retry-After`` header on overflow.
    """
    if not settings.rate_limit_enabled:
        return

    identity = _client_identity(request, auth_id)
    if auth_id and auth_id in settings.rate_limit_bypass:
        return
    if identity in settings.rate_limit_bypass:
        return

    try:
        allowed, retry_after = await _check_redis(identity)
    except Exception as exc:
        logger.warning(
            "Rate limiter Redis path failed (%s) — falling back to in-memory for this request",
            exc,
        )
        allowed, retry_after = _get_fallback().check(identity)

    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded ({settings.rate_limit_per_minute} req/min). "
                f"Retry in {retry_after}s."
            ),
            headers={"Retry-After": str(retry_after)},
        )
