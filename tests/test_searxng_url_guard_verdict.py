"""P5 — URL guard verdicts are authoritative (plan P5, N1/B17, B9).

The old ``results = validated or raw`` in ``proxy_search`` fail-opened: a
guard that SUCCESSFULLY rejected every URL yielded ``[]``, the ``or`` read
it as falsy, and the whole unvalidated raw set was returned to the caller.
Now ``(accepted, guard_failed)`` drives the decision: guard failure keeps
the never-break raw passthrough, a successful empty verdict returns an
honest empty response.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from src.common.api.request.web_proxy_request import SearXngQueryParams
from src.services.web import searxng_proxy as svc

RAW = [
    {"url": "https://dead-one.example/a", "title": "one"},
    {"url": "https://dead-two.example/b", "title": "two"},
]


def _params() -> SearXngQueryParams:
    return SearXngQueryParams.from_request_query(
        q="test query",
        format="json",
        language=None,
        categories=None,
        pageno=None,
        time_range=None,
        safesearch=None,
        result_count_cap=10,
    )


@pytest.mark.asyncio
async def test_guard_rejects_all_returns_empty_and_not_failed() -> None:
    with patch.object(svc, "validate_urls", AsyncMock(return_value=set())):
        accepted, guard_failed = await svc._apply_url_guard(RAW, timeout=5.0)

    assert accepted == []
    assert guard_failed is False


@pytest.mark.asyncio
async def test_guard_exception_marks_failed_and_keeps_all() -> None:
    with patch.object(svc, "validate_urls", AsyncMock(side_effect=RuntimeError("boom"))):
        accepted, guard_failed = await svc._apply_url_guard(RAW, timeout=5.0)

    assert accepted == RAW
    assert guard_failed is True


@pytest.mark.asyncio
async def test_guard_timeout_marks_failed_and_keeps_all() -> None:
    async def slow_validate(_urls):
        await asyncio.sleep(0.2)
        return set()

    with patch.object(svc, "validate_urls", slow_validate):
        accepted, guard_failed = await svc._apply_url_guard(RAW, timeout=0.01)

    assert accepted == RAW
    assert guard_failed is True


@pytest.mark.asyncio
async def test_guard_mixed_verdict_keeps_only_survivors_in_order() -> None:
    from src.core.url_guard import _normalize_url

    survivors = {_normalize_url("https://alive.example/c")}
    snippets = [
        {"url": "https://dead-one.example/a", "title": "one"},
        {"url": "https://alive.example/c", "title": "three"},
        {"url": "https://dead-two.example/b", "title": "two"},
    ]
    with patch.object(svc, "validate_urls", AsyncMock(return_value=survivors)):
        accepted, guard_failed = await svc._apply_url_guard(snippets, timeout=5.0)

    assert accepted == [{"url": "https://alive.example/c", "title": "three"}]
    assert guard_failed is False


@pytest.mark.asyncio
async def test_guard_passes_through_snippets_without_url() -> None:
    snippets: list[dict] = [{"title": "no url"}, {"url": "   ", "title": "blank"}]
    validate = AsyncMock(return_value=set())

    with patch.object(svc, "validate_urls", validate):
        accepted, guard_failed = await svc._apply_url_guard(snippets, timeout=5.0)

    assert accepted == snippets
    assert guard_failed is False
    validate.assert_not_awaited()


@pytest.mark.asyncio
async def test_proxy_search_all_rejected_returns_empty_not_raw() -> None:
    """THE N1/B17 regression: empty authoritative verdict must NOT fail open."""
    fake_fetch = AsyncMock(
        return_value=(list(RAW), {"error_status": None, "unresponsive_engines": []})
    )

    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(svc, "validate_urls", AsyncMock(return_value=set())),
    ):
        result = await svc.SearXngProxyService().proxy_search(_params())

    assert result["results"] == []
    assert result["number_of_results"] == 0


@pytest.mark.asyncio
async def test_proxy_search_guard_crash_falls_back_to_raw() -> None:
    fake_fetch = AsyncMock(
        return_value=(list(RAW), {"error_status": None, "unresponsive_engines": []})
    )

    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(svc, "validate_urls", AsyncMock(side_effect=RuntimeError("boom"))),
    ):
        result = await svc.SearXngProxyService().proxy_search(_params())

    assert result["results"] == RAW
    assert result["number_of_results"] == 2
