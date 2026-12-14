from __future__ import annotations

import logging

from src.common.api.owu import OwuRetrievalResult
from src.interfaces.owu.i_owu_knowledge_service import IOwuKnowledgeService
from src.interfaces.owu.i_owu_retrieval_service import IOwuRetrievalService
from src.services.owu.fixed_token_resolver import FixedTokenResolver
from src.services.owu.owu_knowledge_service import (
    OwuKnowledgeError,
    OwuKnowledgeService,
)
from src.services.owu.owu_retrieval_service import (
    OwuRetrievalError,
    OwuRetrievalService,
)

logger = logging.getLogger(__name__)


_retrieval_service: IOwuRetrievalService | None = None
_knowledge_service: IOwuKnowledgeService | None = None


def _get_retrieval_service() -> IOwuRetrievalService:
    global _retrieval_service
    if _retrieval_service is None:
        _retrieval_service = OwuRetrievalService()
    return _retrieval_service


def _get_knowledge_service() -> IOwuKnowledgeService:
    global _knowledge_service
    if _knowledge_service is None:
        _knowledge_service = OwuKnowledgeService()
    return _knowledge_service


def _set_retrieval_service_for_tests(
    service: IOwuRetrievalService | None,
) -> None:
    """Test hook — replace the cached retrieval singleton (or clear via None)."""
    global _retrieval_service
    _retrieval_service = service


def _set_knowledge_service_for_tests(
    service: IOwuKnowledgeService | None,
) -> None:
    """Test hook — replace the cached knowledge singleton (or clear via None)."""
    global _knowledge_service
    _knowledge_service = service


async def search_similar(
    query: str,
    top_k: int,
    min_score: float = 0.0,
    collections: list[str] | None = None,
    bearer_token: str | None = None,
) -> list[dict]:
    """RAG search via Open WebUI's retrieval API.

    Hides the OwuRetrievalService transport behind the same
    ``list[dict]`` shape ``context_builder`` consumed before PR-2.

    Args:
        query:        Natural-language query. OWU embeds it server-side
                      using its globally-configured embedding function
                      (same model as the indexed chunks → no risk of
                      dimension or model drift).
        top_k:        Maximum number of hits to return AFTER the
                      client-side ``min_score`` filter.
        min_score:    Minimum cosine similarity in [0.0, 1.0]. Chunks
                      scoring below are discarded. Default 0.0 keeps
                      everything OWU returned.
        collections:  Knowledge-base UUIDs to scope the search. ``None``
                      (the production case) triggers a runtime
                      ``list_collections`` call so every workspace KB
                      becomes searchable without an env whitelist.
                       Callers with a known collection scope can pass the
                       explicit list to skip discovery.
        bearer_token: PR-D2 — the inbound OWU Bearer the CLI caller
                      wants forwarded to OWU. When set, both the
                      ``list_collections`` discovery hop and the
                      ``query_collection`` retrieval go out as
                      ``Authorization: Bearer <bearer_token>`` so OWU's
                      per-user ACL filters the result set. ``None``
                      keeps the legacy admin-token behaviour for
                      unmigrated callers.

    Returns:
        List of dicts ``{"content": str, "metadata": dict, "score": float}``
        ordered by descending score. Length ≤ ``top_k``. Empty list on:
        no hits, no collections at all in the workspace, or any
        :class:`OwuRetrievalError` / :class:`OwuKnowledgeError`
        (graceful degrade — a transient OWU outage must not poison an
        in-flight chat turn).
    """
    if bearer_token:
        resolver = FixedTokenResolver(bearer_token)
        knowledge_for_call: IOwuKnowledgeService = OwuKnowledgeService(
            api_key_resolver=resolver,
        )
        retrieval_for_call: IOwuRetrievalService = OwuRetrievalService(
            api_key_resolver=resolver,
        )
    else:
        knowledge_for_call = _get_knowledge_service()
        retrieval_for_call = _get_retrieval_service()

    effective_collections = collections
    if effective_collections is None:
        try:
            all_kbs = await knowledge_for_call.list_collections()
        except OwuKnowledgeError as exc:
            logger.debug("search_similar: list_collections failed: %s", exc)
            return []
        effective_collections = [kb.id for kb in all_kbs]

    if not effective_collections:
        return []

    fetch_limit = top_k + 10 if min_score > 0.0 else top_k

    try:
        result: OwuRetrievalResult = await retrieval_for_call.query_collection(
            query=query,
            collection_names=effective_collections,
            k=fetch_limit,
        )
    except OwuRetrievalError as exc:
        logger.debug("search_similar: OWU retrieval failed: %s", exc)
        return []

    hits = [
        {"content": hit.content, "metadata": hit.metadata, "score": hit.score}
        for hit in result.hits
        if hit.score >= min_score
    ]
    return hits[:top_k]
