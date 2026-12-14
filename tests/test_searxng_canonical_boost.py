"""P3 (ALKA #22) — canonical boost for latest/lookup intents.

Contract (docs/plans/websearch_accuracy_2026-11-21/TASK.md §P3): when the
heuristic intent is ``latest``/``lookup`` and a result whose HOST is in
``WEB_SEARXNG_CANONICAL_HOSTS`` survived the URL guard inside the top-8
window, it moves to position 1 (highest position among top-8). Nothing else
changes; without an allowlist hit the response is the identity. Domains
only — never paths — and host matching must reject look-alikes
(``python.org.evil.com``, ``evilpython.org``).

On the never-break raw passthrough (guard crash) nothing is known to have
passed the gate, so the boost MUST NOT reorder anything.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.common.api.request.web_proxy_request import SearXngQueryParams
from src.services.web import searxng_proxy as svc

ALLOW = "python.org,openai.com,github.com"


def _r(url: str, title: str = "") -> dict:
    return {"url": url, "title": title or url}


def _params(q: str = "latest python release") -> SearXngQueryParams:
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


@pytest.fixture(autouse=True)
def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_canonical_hosts", ALLOW)


def test_latest_intent_promotes_canonical_within_top8() -> None:
    results = [
        _r("https://junk.example/a"),
        _r("https://other.example/b"),
        _r("https://www.python.org/downloads/"),
    ]
    boosted = svc._canonical_boost(results, "latest")
    assert boosted[0]["url"] == "https://www.python.org/downloads/"
    assert [s["url"] for s in boosted[1:]] == ["https://junk.example/a", "https://other.example/b"]
    assert results[0]["url"] == "https://junk.example/a"


def test_lookup_intent_also_boosts() -> None:
    results = [_r("https://x.example"), _r("https://openai.com/index/")]
    assert svc._canonical_boost(results, "lookup")[0]["url"] == "https://openai.com/index/"


@pytest.mark.parametrize("intent", ["general", "listing"])
def test_non_boostable_intents_are_identity(intent: str) -> None:
    results = [_r("https://junk.example/a"), _r("https://www.python.org/downloads/")]
    assert svc._canonical_boost(results, intent) is results


def test_no_canonical_in_window_is_identity() -> None:
    results = [_r(f"https://junk{i}.example/a") for i in range(6)]
    assert svc._canonical_boost(results, "latest") is results


def test_canonical_beyond_top8_is_not_considered() -> None:
    results = [_r(f"https://junk{i}.example/a") for i in range(8)] + [_r("https://www.python.org/")]
    assert svc._canonical_boost(results, "latest") is results


def test_already_first_canonical_is_identity() -> None:
    results = [_r("https://python.org/"), _r("https://junk.example/a")]
    assert svc._canonical_boost(results, "latest") is results


def test_lookalike_hosts_are_not_boosted() -> None:
    results = [
        _r("https://junk.example/a"),
        _r("https://python.org.evil.com/downloads"),
        _r("https://evilpython.org/downloads"),
        _r("https://openai.com.evil.cn/x"),
    ]
    assert svc._canonical_boost(results, "latest") is results


def test_subdomain_matches_but_path_entry_cannot() -> None:
    assert (
        svc._canonical_boost([_r("https://a.b.github.com/x"), _r("https://z.example")], "latest")[
            0
        ]["url"]
        == "https://a.b.github.com/x"
    )
    monkey_results = [_r("https://notgithub.com/x"), _r("https://z.example")]
    assert svc._canonical_boost(list(monkey_results), "latest") == monkey_results


def test_empty_allowlist_disables_boost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_canonical_hosts", "")
    results = [_r("https://junk.example/a"), _r("https://www.python.org/")]
    assert svc._canonical_boost(results, "latest") is results


def test_malformed_or_missing_urls_skipped() -> None:
    results = [_r(""), _r("not a url"), {"title": "no url key"}, _r("https://www.python.org/")]
    boosted = svc._canonical_boost(results, "latest")
    assert boosted[0]["url"] == "https://www.python.org/"
    assert len(boosted) == len(results)


def test_sk_query_with_diacritics_is_latest_intent() -> None:
    assert svc._detect_intent_heuristic("najnovšia verzia Pythonu") == "latest"
    results = [_r("https://webnode.example/2014"), _r("https://www.python.org/downloads/")]
    boosted = svc._canonical_boost(
        results, svc._detect_intent_heuristic("najnovšia verzia Pythonu")
    )
    assert boosted[0]["url"] == "https://www.python.org/downloads/"


def test_default_allowlist_matches_task_preregistration() -> None:
    from src.core.config import Settings

    default = Settings.model_fields["web_searxng_canonical_hosts"].default
    for domain in (
        "python.org",
        "ziglang.org",
        "github.com",
        "hub.docker.com",
        "docs.searxng.org",
        "shmu.sk",
        "vlada.gov.sk",
        "ndsas.sk",
        "eznamka.sk",
        "openai.com",
        "platform.openai.com",
    ):
        assert domain in {d.strip() for d in default.split(",")}, domain


@pytest.mark.asyncio
async def test_proxy_search_boosts_after_authoritative_guard() -> None:
    raw = [
        _r("https://junk.example/a"),
        _r("https://www.python.org/downloads/"),
    ]
    fake_fetch = AsyncMock(
        return_value=(list(raw), {"error_status": None, "unresponsive_engines": []})
    )
    from src.core.url_guard import _normalize_url

    survivors = {_normalize_url(s["url"]) for s in raw}
    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(svc, "validate_urls", AsyncMock(return_value=survivors)),
    ):
        result = await svc.SearXngProxyService().proxy_search(_params())
    assert result["results"][0]["url"] == "https://www.python.org/downloads/"


@pytest.mark.asyncio
async def test_proxy_search_never_break_passthrough_is_not_reordered() -> None:
    raw = [
        _r("https://junk.example/a"),
        _r("https://www.python.org/downloads/"),
    ]
    fake_fetch = AsyncMock(
        return_value=(list(raw), {"error_status": None, "unresponsive_engines": []})
    )
    with (
        patch.object(svc, "searxng_fetch", fake_fetch),
        patch.object(svc, "validate_urls", AsyncMock(side_effect=RuntimeError("boom"))),
    ):
        result = await svc.SearXngProxyService().proxy_search(_params())
    assert result["results"] == raw
