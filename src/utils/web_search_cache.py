from __future__ import annotations

import hashlib
import logging
import time
from collections import OrderedDict
from threading import Lock
from typing import Any

from src.core.config import settings

logger = logging.getLogger(__name__)

_MAX_ENTRIES: int = 128

_STATS_LOG_EVERY: int = 50

_cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
_lock = Lock()

_hits: int = 0
_lookups: int = 0


def make_key(*parts: Any) -> str:
    """Stable cache key from the query-shaping parts (query, lang, categories)."""
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cache_get(key: str) -> Any | None:
    """Return the cached value or None (miss / expired)."""
    global _hits, _lookups

    now = time.monotonic()

    with _lock:
        _lookups += 1
        entry = _cache.get(key)

        hit = False
        value: Any | None = None

        if entry is not None:
            expires_at, stored = entry
            if now < expires_at:
                _cache.move_to_end(key)
                hit = True
                value = stored
            else:
                _cache.pop(key, None)

        if hit:
            _hits += 1

        if _lookups % _STATS_LOG_EVERY == 0:
            logger.info(
                "web_search_cache: hit-rate %.0f%% (%d/%d lookups, %d entries)",
                100.0 * _hits / _lookups,
                _hits,
                _lookups,
                len(_cache),
            )

    return value


def cache_put(key: str, value: Any, ttl_s: float | None = None) -> None:
    """Store a NON-EMPTY value; empty/None must not be cached (fallbacks).

    ``ttl_s`` (P4, ALKA #22) shortens the entry lifetime for volatile
    intents (latest-queries get 120 s instead of the global TTL); omitted
    or non-positive values fall back to ``searxng_cache_ttl_seconds``.
    """
    if not value:
        return

    ttl = ttl_s if ttl_s and ttl_s > 0 else settings.searxng_cache_ttl_seconds
    expires_at = time.monotonic() + ttl

    with _lock:
        _cache[key] = (expires_at, value)
        _cache.move_to_end(key)

        while len(_cache) > _MAX_ENTRIES:
            _cache.popitem(last=False)


def cache_clear() -> None:
    """Flush everything — tests and operator resets."""
    global _hits, _lookups

    with _lock:
        _cache.clear()
        _hits = 0
        _lookups = 0
