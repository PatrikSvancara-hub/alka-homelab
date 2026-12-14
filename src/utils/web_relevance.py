from __future__ import annotations

import unicodedata

_STEM_MIN_TOKEN_LEN = 4
"""Tokens shorter than this are too generic to gate on (\"Brno\", \"java\").
\"Brno\" itself passes because 4 >= threshold; only 1-3 char tokens drop."""

_STEM_STOPWORDS: frozenset[str] = frozenset({"http", "https"})
"""Query tokens that would match EVERY result URL (\"http\" is 4 chars and
would neuter the gate entirely — a case covered by tests)."""

_STEM_PREFIX_LEN = 5
"""Prefix length kept per token — balances suffix inflection (CZ/SK grammar)
against accidental cross-word matches."""


def _strip_diacritics(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _query_stems(query: str) -> list[str]:
    """Normalized search keys for the gate; empty list = query ungatable."""
    stems: list[str] = []
    for token in _strip_diacritics(query).lower().split():
        if len(token) >= _STEM_MIN_TOKEN_LEN and token not in _STEM_STOPWORDS:
            stems.append(token[:_STEM_PREFIX_LEN])
    return stems


def gate_results(query: str, results: list[dict]) -> list[dict]:
    """Keep only results whose title/content/URL contains ≥1 query stem.

    Returns ``results`` unchanged when the query yields no stems (then there
    is nothing to match against and dropping would be arbitrary). Order and
    dict identity are preserved.

    When the query has any alphabetic stem, only ALPHA
    stem hits count as a keep — a numeric-only match (year "2026") is too
    generic to vouch for relevance. Queries whose stems are all numeric
    keep the original behavior (match on any stem).
    """
    stems = _query_stems(query)
    if not stems or not results:
        return results

    alpha_stems = [s for s in stems if any(c.isalpha() for c in s)]
    required_stems = alpha_stems or stems

    kept: list[dict] = []
    for result in results:
        haystack = _strip_diacritics(
            " ".join(
                (
                    result.get("title") or "",
                    result.get("content") or "",
                    result.get("url") or "",
                )
            )
        ).lower()
        if any(stem in haystack for stem in required_stems):
            kept.append(result)
    return kept
