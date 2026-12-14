from __future__ import annotations

from enum import StrEnum


class SearchTimeRange(StrEnum):
    """SearXNG ``time_range`` values — restrict results to this age."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"

    @classmethod
    def parse(cls, value: str | None) -> SearchTimeRange | None:
        """Normalize raw input; None/empty → None, unknown → ValueError."""
        cleaned = (value or "").strip().lower()
        if not cleaned:
            return None
        try:
            return cls(cleaned)
        except ValueError:
            raise ValueError(
                f"unknown time_range {value!r} — allowed: {[m.value for m in cls]}"
            ) from None
