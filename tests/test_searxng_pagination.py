"""P3 — pageno/safesearch forwarding and cache identity (plan_searxng_websearch_result_caps.md).

Before P3 the proxy validated ``pageno``/``safesearch`` and silently dropped
both: ``pageno=2`` returned the cached page 1 (B2) and ``safesearch`` never
reached upstream (B4). These tests pin the forwarding, the cache-key
identity, and the unified 400-char query limit (B8).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.common.api.request.web_proxy_request import SearXngQueryParams


@pytest.fixture(autouse=True)
def _fresh_cache():
    from src.utils.web_search_cache import cache_clear

    cache_clear()
    yield
    cache_clear()


def _resp(results: list[dict]) -> MagicMock:
    resp = MagicMock()
    resp.json = MagicMock(return_value={"results": results})
    return resp


@pytest.mark.asyncio
async def test_fetch_forwards_pageno_and_safesearch_upstream() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("dgx spark", pageno=2, safesearch=1)

    params = upstream.await_args.kwargs["params"]
    assert params["pageno"] == 2
    assert params["safesearch"] == 1


@pytest.mark.asyncio
async def test_fetch_pageno_has_its_own_cache_entry() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("dgx spark", pageno=1)
        await facade.fetch("dgx spark", pageno=2)

    assert upstream.await_count == 2


@pytest.mark.asyncio
async def test_fetch_safesearch_has_its_own_cache_entry() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("dgx spark", safesearch=0)
        await facade.fetch("dgx spark", safesearch=2)

    assert upstream.await_count == 2


@pytest.mark.asyncio
async def test_fetch_omitted_and_explicit_off_safesearch_are_distinct() -> None:
    """Omission (upstream default) and explicit 0 are different intents."""
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("dgx spark")
        await facade.fetch("dgx spark", safesearch=0)

    assert upstream.await_count == 2


@pytest.mark.asyncio
async def test_fetch_defaults_to_page_one_and_omits_safesearch() -> None:
    from src.ai.searxng import searxng as facade

    upstream = AsyncMock(return_value=_resp([{"title": "hit", "url": "http://x"}]))

    with patch.object(facade._searxng, "get", upstream):
        await facade.fetch("dgx spark")

    params = upstream.await_args.kwargs["params"]
    assert params["pageno"] == 1
    assert "safesearch" not in params


def _params(q: str) -> SearXngQueryParams:
    return SearXngQueryParams.from_request_query(
        q=q,
        format="json",
        language=None,
        categories=None,
        pageno=None,
        time_range=None,
        safesearch=None,
        result_count_cap=10,
    )


def test_query_limit_is_exactly_400_matching_controller() -> None:
    assert _params("x" * 400).q == "x" * 400

    with pytest.raises(ValueError, match="400"):
        _params("x" * 401)


@pytest.mark.asyncio
async def test_proxy_service_forwards_pageno_and_safesearch_to_fetch() -> None:
    from src.services.web import searxng_proxy as svc

    params = SearXngQueryParams.from_request_query(
        q="dgx spark predajcovia",
        format="json",
        language=None,
        categories=None,
        pageno=3,
        time_range=None,
        safesearch=2,
        result_count_cap=10,
    )
    fake_fetch = AsyncMock(
        return_value=(
            [{"url": "http://x", "title": "t"}],
            {"error_status": None, "unresponsive_engines": []},
        )
    )

    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(
            svc,
            "_apply_url_guard",
            AsyncMock(return_value=([{"url": "http://x", "title": "t"}], False)),
        ),
    ):
        result = await svc.SearXngProxyService().proxy_search(params)

    kwargs = fake_fetch.await_args.kwargs
    assert kwargs["pageno"] == 3
    assert kwargs["safesearch"] == 2
    assert result["number_of_results"] == 1
