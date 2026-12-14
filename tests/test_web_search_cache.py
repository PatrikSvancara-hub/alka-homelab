"""SearXNG TTL result cache (searxng plan H3).

Module semantics (TTL, LRU, non-empty-only) plus the facade wiring: a
repeated ``fetch()`` with identical query/lang/categories must not hit
the SearXNG upstream twice inside the TTL window.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.config import settings
from src.utils import web_search_cache
from src.utils.web_search_cache import cache_clear, cache_get, cache_put, make_key


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache_clear()
    yield
    cache_clear()


def test_make_key_stable_and_distinct() -> None:
    assert make_key("a", "sk", "general") == make_key("a", "sk", "general")
    assert make_key("a", "sk", "general") != make_key("a", "en", "general")


def test_put_get_roundtrip_returns_value() -> None:
    key = make_key("q1")
    cache_put(key, [{"title": "t"}])

    assert cache_get(key) == [{"title": "t"}]


def test_empty_values_are_not_cached() -> None:
    key = make_key("q-empty")
    cache_put(key, [])
    cache_put(key, None)

    assert cache_get(key) is None


def test_ttl_expiry_evicts_entry() -> None:
    key = make_key("q-ttl")

    with patch.object(web_search_cache.time, "monotonic", side_effect=[100.0, 100.0 + 601.0]):
        cache_put(key, ["v"])

        assert cache_get(key) is None
    assert key not in web_search_cache._cache


def test_lru_eviction_drops_oldest() -> None:
    for i in range(web_search_cache._MAX_ENTRIES + 1):
        cache_put(make_key("q", i), [f"v{i}"])

    assert cache_get(make_key("q", 0)) is None
    assert cache_get(make_key("q", web_search_cache._MAX_ENTRIES)) == [
        f"v{web_search_cache._MAX_ENTRIES}"
    ]


def _resp(results: list[dict]) -> MagicMock:
    resp = MagicMock()
    resp.json = MagicMock(return_value={"results": results})
    return resp


@pytest.mark.asyncio
async def test_fetch_second_call_is_served_from_cache() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "temurin hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        first = await facade.fetch("temurin", language="en", categories="general")
        second = await facade.fetch("temurin", language="en", categories="general")

    assert first == second
    upstream.assert_awaited_once()


@pytest.mark.asyncio
async def test_fetch_different_query_misses_cache() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("query one", language="en", categories="general")
        await facade.fetch("query two", language="en", categories="general")

    assert upstream.await_count == 2


@pytest.mark.asyncio
async def test_fetch_empty_results_not_cached() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("nothing", language="en", categories="general")
        await facade.fetch("nothing", language="en", categories="general")

    assert upstream.await_count == 2


@pytest.mark.asyncio
async def test_fetch_cache_hit_returns_copy() -> None:
    """Callers slice/merge the list — mutations must not poison the cache."""
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "copy-a"}, {"title": "copy-b"}]))

    with patch.object(facade._searxng, "get", upstream):
        first = await facade.fetch("copy-test", language="en", categories="general")
        first.clear()
        second = await facade.fetch("copy-test", language="en", categories="general")

    assert len(second) == 2


def test_ttl_reads_settings() -> None:
    assert settings.searxng_cache_ttl_seconds == 600
