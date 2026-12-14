"""Web search quality F1 — SearchTimeRange enum + snippet date line.

Pins the two quick wins from docs/plans/plan_web_search_quality.md:
freshness filter plumbing (enum validation) and the ``Date:`` line in
formatted snippets (freshness signal for LATEST-type queries).
"""

from __future__ import annotations

import pytest

from src.core.search_time_range import SearchTimeRange
from src.utils.web_snippet_filter import format_snippet


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("day", SearchTimeRange.DAY),
        ("WEEK", SearchTimeRange.WEEK),
        ("  month ", SearchTimeRange.MONTH),
        ("year", SearchTimeRange.YEAR),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_parse_accepts_valid_and_empty(raw, expected) -> None:
    assert SearchTimeRange.parse(raw) == expected


def test_parse_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match="time_range"):
        SearchTimeRange.parse("fortnight")


def test_enum_members_match_searxng_wire_values() -> None:
    assert [m.value for m in SearchTimeRange] == ["day", "week", "month", "year"]


def test_format_snippet_includes_trimmed_date() -> None:
    r = {
        "title": "Node.js releases",
        "url": "https://nodejs.org/en/download",
        "publishedDate": "2026-07-10T08:30:00Z",
        "content": "Latest LTS and current versions.",
    }
    out = format_snippet(1, r, 250)
    assert out.splitlines() == [
        "[1] Node.js releases",
        "    URL: https://nodejs.org/en/download",
        "    Date: 2026-07-10",
        "    Latest LTS and current versions.",
    ]


def test_format_snippet_omits_date_when_absent() -> None:
    r = {"title": "T", "url": "https://example.org", "content": "c"}
    out = format_snippet(2, r, 250)
    assert "Date:" not in out
    assert "URL: https://example.org" in out


def test_format_snippet_no_url_no_date_keeps_legacy_shape() -> None:
    out = format_snippet(3, {"title": "T", "content": "body"}, 250)
    assert out == "[3] T\n    body"
