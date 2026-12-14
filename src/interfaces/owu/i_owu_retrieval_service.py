"""Service contract for the Open WebUI retrieval (RAG) bridge."""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.common.api.owu import OwuRetrievalResult


class IOwuRetrievalService(ABC):
    """Read-only bridge to the Open WebUI retrieval API.

    Replaces the retired local PGVector retrieval path
    that never had an ingest mechanism. Concrete implementations send
    a natural-language query to OWU's
    ``/api/v1/retrieval/query/collection`` endpoint; OWU embeds it
    server-side with the SAME ``EMBEDDING_FUNCTION`` it used at upload,
    so there is no risk of dimension or model drift.

    The interface stays small and pure-async so the transport (httpx,
    in-process test stub, future internal client) is swappable without
    touching call sites. Auth is owned by the implementation —
    callers never pass a Bearer through this surface.

    Failure modes surface as :class:`OwuRetrievalError`; the calling
    layer (``search_similar``) catches it and falls back to "no RAG
    context" so a transient OWU outage degrades gracefully rather than
    poisoning an in-flight chat.

    **No write surface.** Files / chunks land in OWU exclusively via
    the OWU UI; this interface has no methods that mutate state.
    """

    @abstractmethod
    async def query_collection(
        self,
        query: str,
        collection_names: list[str],
        *,
        k: int | None = None,
    ) -> OwuRetrievalResult:
        """Run a RAG search across one-or-more knowledge collections.

        Args:
            query:            Natural-language query (English, Slovak,
                              Czech, mixed — OWU's embedding model is
                              multilingual).
            collection_names: Knowledge-base UUIDs. Each UUID is the
                              ``knowledge.id`` value emitted by
                              ``OwuKnowledgeService.list_collections``;
                              OWU stores chunks under that exact name
                              in its ``document_chunk`` table
                              (verified empirically and from
                              ``open_webui/routers/knowledge.py:329``).
            k:                Maximum number of hits. ``None`` defers to
                              OWU's configured ``TOP_K``.

        Returns:
            :class:`OwuRetrievalResult` with hits already sorted by
            descending similarity score. Empty list when no chunks
            match or every collection is unknown to OWU; never
            ``None``.

        Raises:
            OwuRetrievalError: OWU unreachable, returned 5xx, returned
                401 (token revoked), or returned a non-JSON body. The
                exception message is operator-friendly; the original
                transport exception chains via ``__cause__``.
        """
        ...

    @abstractmethod
    async def query_doc(
        self,
        query: str,
        collection_name: str,
        *,
        k: int | None = None,
    ) -> OwuRetrievalResult:
        """Run a RAG search scoped to a single document collection.

        Used when the MCP layer wants to focus a query on one
        previously-identified file (collection_name = ``file-<file_id>``).

        Args:
            query:           Natural-language query.
            collection_name: Single collection UUID — either a knowledge
                             base id or a ``file-<file_id>`` token.
            k:               Maximum number of hits. ``None`` defers to
                             OWU's configured ``TOP_K``.

        Returns:
            :class:`OwuRetrievalResult` in score-descending order.

        Raises:
            OwuRetrievalError: same conditions as
                :meth:`query_collection`.
        """
        ...
