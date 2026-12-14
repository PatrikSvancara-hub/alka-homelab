"""P4 (ALKA #22) — strict-token D2 gate, latest-TTL, suspension gauge.

Contract (TASK.md §P4), experiment behind ``WEB_SEARXNG_STRICT_TOKENS``
(default OFF — identity; enable only on eval evidence):
- query carries a 4-digit year → a snippet survives only if the year appears
  in title+content+url or its ``publishedDate`` starts with that year;
- query carries a country marker (sk/cz/hu/pl, slovensk*/rakous*/…) → a
  snippet survives only if a country stem (incl. ccTLD in the URL) matches;
- no derivable token = fail-open (identity) — never block legit sources on
  missing stems;
- an EXECUTED verdict is authoritative (empty kept-list stays empty).
Plus: ``cache_put(ttl_s=...)`` override (latest-intent 120 s) and the
log-based suspension gauge in ``searxng.fetch``.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from src.ai.searxng import searxng as sx
from src.common.api.request.web_proxy_request import SearXngQueryParams
from src.services.web import searxng_proxy as svc
from src.utils import web_search_cache as wsc


def _r(url: str, title: str = "", content: str = "", publishedDate: str | None = None) -> dict:
    r = {"url": url, "title": title, "content": content}
    if publishedDate:
        r["publishedDate"] = publishedDate
    return r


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


@pytest.fixture(autouse=True)
def _no_boost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_canonical_hosts", "")


def test_flag_off_is_strict_identity() -> None:
    assert svc.settings.web_searxng_strict_tokens is False
    results = [_r("https://old.example", title="niečo z 2014")]
    assert svc._strict_tokens_gate(results, "cena knownou 2026") is results


def test_year_gate_drops_stale_keeps_matching(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [
        _r("https://a.example", title="Cena 2026 platná"),
        _r("https://b.example", title="stará stránka", content="bežný text"),
        _r("https://c.example", title="detail", publishedDate="2026-03-01"),
        _r("https://d.example", title="pamiatka 2014"),
    ]
    kept = svc._strict_tokens_gate(results, "cena diaľničnej známky 2026")
    assert [s["url"] for s in kept] == ["https://a.example", "https://c.example"]


def test_version_numbers_are_not_years(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [_r("https://a.example", title="release notes")]
    assert svc._strict_tokens_gate(results, "python 3.14 release notes changelog") is results


def test_country_gate_drops_foreign_traps_keeps_sk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [
        _r("https://carmate.sk/blog", title="Diaľničná známka Slovensko"),
        _r("https://global.example/pricing", title="Vignettes overview"),
        _r("https://news.hu/dijmatarka", content="magyar tartalom"),
        _r("https://autovignetten.com/sk", content="pouhá cesta /sk nestačí"),
    ]
    kept = svc._strict_tokens_gate(results, "dialničná známka slovensko cena")
    assert [s["url"] for s in kept] == ["https://carmate.sk/blog"]


def test_diacritics_query_matches_stripped_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [_r("https://x.example", title="slovenská produkcia")]
    kept = svc._strict_tokens_gate(results, "najnovšia slovenská ponuka")
    assert kept == results


def test_executed_empty_verdict_is_authoritative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [_r("https://x.example", title="žiadny rok, žiadna krajina")]
    assert svc._strict_tokens_gate(results, "slovensko 2026") == []


def test_no_tokens_no_requirement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    results = [_r("https://x.example", title="neutral")]
    assert svc._strict_tokens_gate(results, "python release notes") is results


@pytest.mark.asyncio
async def test_proxy_search_gate_runs_before_boost(monkeypatch: pytest.MonkeyPatch) -> None:
    """The violating canonical entry is dropped, not promoted."""
    monkeypatch.setattr(svc.settings, "web_searxng_strict_tokens", True)
    monkeypatch.setattr(svc.settings, "web_searxng_canonical_hosts", "github.com")
    raw = [
        _r("https://other.example/2019-roundup", title="roundup 2019"),
        _r("https://github.com/repo/releases", title="stale release page"),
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
        result = await svc.SearXngProxyService().proxy_search(_params("latest release 2026"))
    assert result["results"] == []


def test_cache_put_ttl_override_shortens_lifetime() -> None:
    wsc.cache_clear()
    try:
        wsc.cache_put("k1", [{"url": "x"}], ttl_s=0.05)
        assert wsc.cache_get("k1") is not None
        time.sleep(0.08)
        assert wsc.cache_get("k1") is None
        wsc.cache_put("k2", [{"url": "y"}], ttl_s=None)
        assert wsc.cache_get("k2") is not None
    finally:
        wsc.cache_clear()


def test_suspension_gauge_counts_events_in_window() -> None:
    sx._suspension_events.clear()
    assert sx._record_unresponsive([]) == 0
    assert sx._record_unresponsive([["duckduckgo", "captcha"], ["startpage", "timeout"]]) == 2
    assert sx._record_unresponsive([]) == 2
    stale = time.monotonic() - sx._SUSPENSION_WINDOW_S - 5
    sx._suspension_events.appendleft(stale)
    assert sx._record_unresponsive([]) == 2
    assert stale not in list(sx._suspension_events)
    assert sx._record_unresponsive("not-a-list") == 2
    sx._suspension_events.clear()
