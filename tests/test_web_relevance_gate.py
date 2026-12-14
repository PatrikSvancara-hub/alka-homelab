"""Relevance gate (src/utils/web_relevance.py) — honeypot defense.

In the original incident, Bing answered with HTTP 200 + valid b_algo
markup but deliberately wrong results (Hijri-calendar / banking-forum /
Google-support junk for SK/CZ restaurant queries). The gate is the only
layer that can see this — these tests pin its behavior on the exact
captured payloads.
"""

from __future__ import annotations

from src.utils.web_relevance import _query_stems, gate_results


def _r(title: str, url: str, content: str = "") -> dict:
    return {"title": title, "url": url, "content": content}


def test_honeypot_junk_dropped_real_result_kept() -> None:
    query = "Pecieme inak Brno"
    results = [
        _r("Hijri Calendar 2026", "https://hijricalendars.com/hijri/2026"),
        _r(
            "Commerzbank Banking Probleme",
            "https://www.android-hilfe.de/forum/finanz-apps.912/commerzbank-banking.87293.html",
        ),
        _r(
            "SORRY pečeme jinak — Brno, Staré Brno",
            "https://www.firmy.cz/detail/13107067-sorry-peceme-jinak-brno-stare-brno.html",
        ),
    ]
    kept = gate_results(query, results)
    assert kept == [results[2]]


def test_stems_ignore_diacritics_and_case() -> None:
    query = "Nejlepší Restaurace BRNO"
    results = [
        _r("TOP 17 restaurací v Brně", "https://jupigo.com/restaurace-brno"),
        _r("Hamburger guide Berlin", "https://example.com/berlin"),
    ]
    assert gate_results(query, results) == [results[0]]


def test_url_stem_alone_is_enough() -> None:
    query = "nejlepsi restaurace Brno"
    results = [_r("TOP 17 – kompletní průvodce", "https://jupigo.com/restaurace-brno/")]
    assert gate_results(query, results) == results


def test_http_token_never_gates() -> None:
    query = "python async http library"
    junk = _r("Hijri Calendar", "https://hijricalendars.com/2026")
    good = _r("asyncio documentation", "https://docs.python.org/3/library/asyncio.html")
    assert gate_results(query, [junk, good]) == [good]


def test_query_without_stems_passes_everything_through() -> None:
    query = "aj ty"
    results = [_r("Unrelated", "https://x.example")]
    assert gate_results(query, results) == results


def test_empty_results_returns_empty() -> None:
    assert gate_results("nejaky dotaz", []) == []


def test_no_stems_derived_from_query() -> None:
    assert _query_stems("aj ty") == []
    assert _query_stems("Brno") == ["brno"]
    assert _query_stems("nejlepší restaurace") == ["nejle", "resta"]


def test_gate_preserves_order_and_identity() -> None:
    query = "python async http library"
    a = _r("asyncio documentation", "https://docs.python.org/3/library/asyncio.html")
    junk = _r("Hijri Calendar", "https://hijricalendars.com/2026")
    b = _r("aiohttp: async http", "https://aiohttp.readthedocs.io")
    assert gate_results(query, [junk, a, b]) == [a, b]


def test_numeric_stem_alone_cannot_pass_gate_r4() -> None:
    query = "diaľničná známka 2026 cena Slovensko"
    google = _r("Google", "https://www.google.com/", "© 2026. Google")
    assert gate_results(query, [google]) == []


def test_year_query_with_alpha_stems_keeps_real_match() -> None:
    query = "diaľničná známka 2026 cena Slovensko"
    real = _r(
        "Diaľničná známka 2026: ceny a predaj",
        "https://eznamka.sk/dialnicna-znamka-2026",
        "Cena diaľničnej známky 2026 na Slovensko.",
    )
    assert gate_results(query, [real]) == [real]


def test_numeric_only_query_behavior_unchanged() -> None:
    query = "2026"
    google = _r("Google", "https://www.google.com/", "© 2026. Google")
    assert gate_results(query, [google]) == [google]


def test_alpha_query_without_stem_hit_dropped_q09() -> None:
    query = "najnovšia verzia Pythonu"
    nothing = _r("Náhodný titulok", "https://x.example/y", "bez súvislosti")
    assert gate_results(query, [nothing]) == []
