from __future__ import annotations

from enum import StrEnum


class ReasoningEffort(StrEnum):
    """Request-level reasoning depth — low | medium | high."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @classmethod
    def normalize(cls, value: str | None) -> ReasoningEffort | None:
        """Map a raw client string to an effort level.

        ``None`` / unknown → None (caller treats as MEDIUM baseline);
        OpenAI-style ``none``/``minimal`` collapse to LOW.
        """
        if value is None:
            return None

        cleaned = str(value).strip().lower()
        if not cleaned:
            return None

        if cleaned in ("none", "minimal"):
            return cls.LOW

        try:
            return cls(cleaned)
        except ValueError:
            return None
