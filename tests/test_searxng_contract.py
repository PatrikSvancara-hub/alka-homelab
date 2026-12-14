"""P7 — SearXNG-shape contract (plan P7, B7, N4/N7).

``fetch()`` stays non-fatal (None) so direct callers keep their
degraded contract, but it can now carry the failure MODE via opt-in meta;
the proxy maps upstream 429/503 to the same client code (was a flat 502)
and propagates the real ``unresponsive_engines`` list (was a hardcoded []).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.common.api.request.web_proxy_request import SearXngQueryParams
from src.exceptions.base import AppException
from src.exceptions.http_api_exceptions import HttpStatusError
from src.services.web import searxng_proxy as svc


@pytest.fixture(autouse=True)
def _fresh_cache():
    from src.utils.web_search_cache import cache_clear

    cache_clear()
    yield
    cache_clear()


def _params() -> SearXngQueryParams:
    return SearXngQueryParams.from_request_query(
        q="kontrakt test",
        format="json",
        language=None,
        categories=None,
        pageno=None,
        time_range=None,
        safesearch=None,
        result_count_cap=10,
    )


@pytest.mark.asyncio
async def test_fetch_meta_carries_rate_limit_status_and_public_stays_none() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(
        side_effect=HttpStatusError(429, "rate limited", "http://searxng:8080/search")
    )

    with patch.object(facade._searxng, "get", upstream):
        results, meta = await facade.fetch("q-429", include_status_meta=True)

    assert results is None
    assert meta["error_status"] == 429

    with patch.object(
        facade._searxng, "get", AsyncMock(side_effect=HttpStatusError(429, "rl", "u"))
    ):
        assert await facade.fetch("q-429-public") is None


@pytest.mark.asyncio
async def test_fetch_meta_propagates_unresponsive_engines_from_upstream() -> None:
    from src.ai.searxng import searxng as facade

    resp = MagicMock()
    resp.json = MagicMock(
        return_value={
            "results": [{"title": "q-unresp hit", "url": "http://x"}],
            "unresponsive_engines": [["duckduckgo", "captcha"]],
        }
    )

    with patch.object(facade._searxng, "get", AsyncMock(return_value=resp)):
        results, meta = await facade.fetch("q-unresp", include_status_meta=True)

    assert results and len(results) == 1
    assert meta["unresponsive_engines"] == [["duckduckgo", "captcha"]]


@pytest.mark.parametrize(
    ("error_status", "expected"),
    [(429, 429), (503, 503), (None, 502), (500, 502)],
)
@pytest.mark.asyncio
async def test_search_from_query_maps_upstream_status(
    error_status: int | None, expected: int
) -> None:
    fake_fetch = AsyncMock(
        return_value=(None, {"error_status": error_status, "unresponsive_engines": []})
    )

    with patch.object(svc, "searxng_fetch", fake_fetch):
        with pytest.raises(AppException) as excinfo:
            await svc.SearXngProxyService().search_from_query(
                q="x",
                format="json",
                language=None,
                categories=None,
                pageno=None,
                time_range=None,
                safesearch=None,
            )

    assert excinfo.value.status_code == expected


@pytest.mark.asyncio
async def test_proxy_search_propagates_unresponsive_engines_verbatim() -> None:
    raw = [{"url": "https://ok.example/a", "title": "a"}]
    fake_fetch = AsyncMock(
        return_value=(
            raw,
            {"error_status": None, "unresponsive_engines": [["duckduckgo", "captcha"]]},
        )
    )
    from src.core.url_guard import _normalize_url

    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(
            svc, "validate_urls", AsyncMock(return_value={_normalize_url("https://ok.example/a")})
        ),
    ):
        result = await svc.SearXngProxyService().proxy_search(_params())

    assert result["unresponsive_engines"] == [["duckduckgo", "captcha"]]
    assert result["number_of_results"] == 1


@pytest.mark.asyncio
async def test_cache_hit_keeps_unresponsive_snapshot_single_upstream_call() -> None:
    from src.ai.searxng import searxng as facade

    resp = MagicMock()
    resp.json = MagicMock(
        return_value={
            "results": [{"title": "q-cache hit", "url": "http://x"}],
            "unresponsive_engines": [["bing", "timeout"]],
        }
    )
    upstream = AsyncMock(return_value=resp)

    with patch.object(facade._searxng, "get", upstream):
        first, meta_first = await facade.fetch("q-cache", include_status_meta=True)
        second, meta_second = await facade.fetch("q-cache", include_status_meta=True)

    assert upstream.await_count == 1
    assert (
        meta_first["unresponsive_engines"]
        == meta_second["unresponsive_engines"]
        == [["bing", "timeout"]]
    )
