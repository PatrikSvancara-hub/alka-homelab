"""Regression coverage for SearXNG query intent and snippet limits."""

from __future__ import annotations

import pytest

from src.services.web.searxng_proxy import _detect_intent_heuristic
from src.utils.web_snippet_filter import (
    SNIPPET_CONTENT_CHAR_CAP,
    filter_web_snippets,
    snippet_len_for_intent,
)


def test_snippet_char_cap_is_600() -> None:
    assert SNIPPET_CONTENT_CHAR_CAP == 600
    for intent in ("listing", "latest", "lookup", "general", "unknown"):
        assert snippet_len_for_intent(intent) == 600


@pytest.mark.asyncio
async def test_listing_returns_enough_sources_for_one_search_round() -> None:
    results = [
        {"title": f"Restaurant {i}", "url": f"https://example.test/{i}", "content": "Brno"}
        for i in range(10)
    ]

    listing = await filter_web_snippets(results, "najlepšie reštaurácie Brno", "listing")
    general = await filter_web_snippets(results, "reštaurácie Brno", "general")

    assert listing is not None and listing.count("    URL:") == 7
    assert general is not None and general.count("    URL:") == 5


@pytest.mark.parametrize(
    "query",
    [
        "najlepšie reštaurácie Brno",
        "nejlepší restaurace Brno",
        "top restaurants Brno",
        "random cafés Brno",
    ],
)
def test_common_recommendation_queries_are_listing_intent(query: str) -> None:
    assert _detect_intent_heuristic(query) == "listing"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("najnovšia verzia Pythonu", "latest"),
        ("aktuálny stav siete", "latest"),
        ("predseda vlády Slovenska súčasný", "general"),
        ("latest mlx-serve release", "latest"),
    ],
)
def test_diacritic_queries_classify_intents(query: str, expected: str) -> None:
    assert _detect_intent_heuristic(query) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("suppose we ship this", "general"),
        ("is python 3.13 supported", "lookup"),
        ("current weather in Brno", "latest"),
        ("recommendations for hotels", "listing"),
        ("yesterday news", "latest"),
        ("best coffee beans", "listing"),
    ],
)
def test_english_intent_behavior_unchanged(query: str, expected: str) -> None:
    assert _detect_intent_heuristic(query) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("recommencement ceremony", "general"),
        ("yesterda", "general"),
        ("aktualizuj system", "general"),
        ("nejaky aktualny clanok", "latest"),
    ],
)
def test_intent_stem_fallback_is_opt_in_per_key(query: str, expected: str) -> None:
    assert _detect_intent_heuristic(query) == expected
