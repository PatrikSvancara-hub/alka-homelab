"""``RetrievalDecision`` DTO — joint web + RAG verdict for a user prompt.

The intent enum (:class:`QueryIntent`) lives in
:mod:`src.common.enums.ai.query_intent` so callers that only need the
vocabulary do not pull in the dataclass.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.common.enums.ai.query_intent import QueryIntent

__all__ = ["QueryIntent", "RetrievalDecision"]


@dataclass(frozen=True)
class RetrievalDecision:
    """Joint web + RAG verdict for a single user prompt.

    A new prompt produces exactly one decision — no per-axis history is
    retained because the classifier is stateless and processes one prompt
    at a time.
    """

    needs_web: bool

    search_query: str | None

    query_intent: QueryIntent

    needs_rag: bool

    rag_query: str | None

    rag_target: str | None

    reason: str

    @classmethod
    def negative(cls, reason: str = "") -> RetrievalDecision:
        return cls(
            needs_web=False,
            search_query=None,
            query_intent=QueryIntent.GENERAL,
            needs_rag=False,
            rag_query=None,
            rag_target=None,
            reason=reason,
        )
