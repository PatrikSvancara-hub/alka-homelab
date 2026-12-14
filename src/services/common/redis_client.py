"""
Async Redis client for the Alka platform.

Single connection pool, lazily initialized on first use. Health-checks
on init: if Redis is unreachable the helper returns None and callers
must fall back to in-memory state — no part of the platform should
hard-fail a request just because Redis is flaky.

Shared by every Uvicorn process that imports
``src.services.common``. Module-level pattern (no class instance
threaded through DI) matches the rest of the services package. Tests
call ``reset_pool()`` between cases so the lazy init re-runs against a
fresh config.
"""

from __future__ import annotations

import logging

import redis.asyncio as redis_async

from src.core.config import settings

logger = logging.getLogger(__name__)

_pool: redis_async.ConnectionPool | None = None
_initialized: bool = False
_available: bool = False


def _sanitize_url(url: str) -> str:
    """Strip password from URL for safe logging."""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" not in rest:
        return url
    _, host = rest.rsplit("@", 1)
    return f"{scheme}://***@{host}"


async def get_client() -> redis_async.Redis | None:
    """Return an async Redis client, or None if Redis is unavailable.

    Callers MUST handle None and fall back to in-memory state. The pool
    is initialized once per process; subsequent calls return cached
    availability without retrying the ping.
    """
    global _pool, _initialized, _available
    if _initialized:
        if not _available or _pool is None:
            return None
        return redis_async.Redis(connection_pool=_pool)

    _initialized = True

    url = settings.redis_url.strip() if settings.redis_url else ""
    if not url:
        logger.info("Redis disabled (REDIS_URL empty) — rate limiter uses in-memory fallback only")
        return None

    try:
        _pool = redis_async.ConnectionPool.from_url(
            url,
            max_connections=10,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        client = redis_async.Redis(connection_pool=_pool)
        await client.ping()
        _available = True
        logger.info("Redis client ready: %s", _sanitize_url(url))
        return client
    except Exception as exc:
        logger.warning(
            "Redis ping failed at startup (%s) — rate limiter uses in-memory fallback",
            exc,
        )
        _pool = None
        return None


async def reset_pool() -> None:
    """Drop the singleton state. Tests call between cases."""
    global _pool, _initialized, _available
    if _pool is not None:
        try:
            await _pool.disconnect()
        except Exception:
            pass
    _pool = None
    _initialized = False
    _available = False
