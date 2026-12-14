from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from src.common.api.owu import OwuCollection, OwuRetrievalHit, OwuRetrievalResult
from src.db.repositories.pgvector_queries import (
    _set_knowledge_service_for_tests,
    _set_retrieval_service_for_tests,
    search_similar,
)
from src.services.owu.owu_knowledge_service import OwuKnowledgeError
from src.services.owu.owu_retrieval_service import OwuRetrievalError


def _stub_service_returning(*hits: tuple[str, float, dict]) -> AsyncMock:
    """Build a stub IOwuRetrievalService whose query_collection returns
    the given chunks (already score-sorted)."""
    stub = AsyncMock()
    stub.query_collection = AsyncMock(
        return_value=OwuRetrievalResult(
            hits=[OwuRetrievalHit(content=c, score=s, metadata=m) for c, s, m in hits]
        )
    )
    return stub


def _collection(uuid: str, name: str = "stub") -> OwuCollection:
    return OwuCollection(id=uuid, name=name, description="", user_id=None)


def _stub_knowledge_returning(
    collections: list[OwuCollection] | None = None,
) -> AsyncMock:
    stub = AsyncMock()
    stub.list_collections = AsyncMock(return_value=collections or [])
    return stub


@pytest.fixture(autouse=True)
def _isolate_singletons():
    """Make sure no test leaves a stub installed for the next test."""
    yield
    _set_retrieval_service_for_tests(None)
    _set_knowledge_service_for_tests(None)


async def test_search_similar_explicit_empty_collections_returns_empty():
    """Caller passes an explicit empty list → don't call OWU. The legacy
    ``collections=None → settings.owu_kb_collections fallback`` is gone;
    ``[]`` is an explicit "don't search" signal callers can use to
    short-circuit (e.g. a session that was just told "ignore knowledge
    base")."""
    stub = AsyncMock()
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(query="anything", top_k=5, collections=[])

    assert hits == []
    stub.query_collection.assert_not_called()


async def test_search_similar_discovers_collections_when_arg_is_none():
    """``collections=None`` → runtime discovery via
    ``OwuKnowledgeService.list_collections()`` — same flow as MCP's
    ``owu_list_collections``. All discovered IDs go into the
    retriever; the operator never writes UUIDs into env files anywhere."""
    retrieval = _stub_service_returning(("chunk", 0.9, {}))
    knowledge = _stub_knowledge_returning(
        [
            _collection("kb-A"),
            _collection("kb-B"),
            _collection("kb-C"),
        ]
    )
    _set_retrieval_service_for_tests(retrieval)
    _set_knowledge_service_for_tests(knowledge)

    await search_similar(query="q", top_k=3)

    knowledge.list_collections.assert_awaited_once()
    call = retrieval.query_collection.await_args
    assert sorted(call.kwargs["collection_names"]) == ["kb-A", "kb-B", "kb-C"]


async def test_search_similar_explicit_arg_skips_discovery():
    """An explicit non-empty ``collections`` skips the discovery hop —
    callers that already know the scope (e.g. kb_injector's
    rag_target-filtered subset) pay for one HTTP call instead of two."""
    retrieval = _stub_service_returning(("c", 0.9, {}))
    knowledge = _stub_knowledge_returning([_collection("kb-discovery")])
    _set_retrieval_service_for_tests(retrieval)
    _set_knowledge_service_for_tests(knowledge)

    await search_similar(
        query="q",
        top_k=3,
        collections=["explicit-kb"],
    )

    knowledge.list_collections.assert_not_called()
    call = retrieval.query_collection.await_args
    assert call.kwargs["collection_names"] == ["explicit-kb"]


async def test_search_similar_empty_workspace_returns_empty():
    """Discovery returns ``[]`` (fresh OWU install with no KBs) → return
    empty without ever calling the retriever (OWU rejects empty
    collection_names with a 400)."""
    retrieval = AsyncMock()
    knowledge = _stub_knowledge_returning([])
    _set_retrieval_service_for_tests(retrieval)
    _set_knowledge_service_for_tests(knowledge)

    hits = await search_similar(query="q", top_k=3)

    assert hits == []
    knowledge.list_collections.assert_awaited_once()
    retrieval.query_collection.assert_not_called()


async def test_search_similar_list_collections_error_returns_empty():
    """If discovery itself fails (OWU 5xx on /api/v1/knowledge/), degrade
    silently to empty rather than poisoning the chat turn."""
    retrieval = AsyncMock()
    knowledge = AsyncMock()
    knowledge.list_collections = AsyncMock(
        side_effect=OwuKnowledgeError("OWU /api/v1/knowledge/ 502"),
    )
    _set_retrieval_service_for_tests(retrieval)
    _set_knowledge_service_for_tests(knowledge)

    hits = await search_similar(query="q", top_k=3)

    assert hits == []
    retrieval.query_collection.assert_not_called()


async def test_search_similar_returns_dicts_with_content_metadata_score():
    """Downstream caller (context_builder) reads h["content"], h["score"],
    h["metadata"]. The new implementation must still emit that shape so the
    PR-2 delta stays surgical."""
    stub = _stub_service_returning(
        ("chunk one", 0.92, {"file_id": "f1"}),
        ("chunk two", 0.81, {"file_id": "f2"}),
    )
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(
        query="q",
        top_k=5,
        collections=["kb"],
    )

    assert hits == [
        {"content": "chunk one", "metadata": {"file_id": "f1"}, "score": 0.92},
        {"content": "chunk two", "metadata": {"file_id": "f2"}, "score": 0.81},
    ]


async def test_search_similar_preserves_owu_score_ordering():
    """OWU already returns chunks score-descending. search_similar must
    not re-sort or shuffle them."""
    stub = _stub_service_returning(
        ("highest", 0.99, {}),
        ("middle", 0.66, {}),
        ("lowest", 0.33, {}),
    )
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(query="q", top_k=5, collections=["kb"])

    assert [h["score"] for h in hits] == [0.99, 0.66, 0.33]


async def test_search_similar_filters_below_min_score():
    """Chunks scoring below ``min_score`` are discarded client-side. We
    cannot rely on OWU's ``r`` relevance threshold because OWU's
    interpretation may shift between versions; doing the filter here
    keeps Alka's behaviour predictable."""
    stub = _stub_service_returning(
        ("keep1", 0.85, {}),
        ("keep2", 0.70, {}),
        ("drop1", 0.40, {}),
        ("drop2", 0.20, {}),
    )
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(
        query="q",
        top_k=5,
        min_score=0.5,
        collections=["kb"],
    )

    assert [h["content"] for h in hits] == ["keep1", "keep2"]


async def test_search_similar_fetches_top_k_plus_buffer_when_min_score_set():
    """When ``min_score > 0`` we need extra candidates so the filter
    doesn't leave us short. Same +10 buffer as the legacy psycopg2
    implementation — preserves behaviour for regression-free swap."""
    stub = _stub_service_returning()
    _set_retrieval_service_for_tests(stub)

    await search_similar(
        query="q",
        top_k=5,
        min_score=0.5,
        collections=["kb"],
    )

    assert stub.query_collection.await_args.kwargs["k"] == 15


async def test_search_similar_no_buffer_when_min_score_zero():
    """No filter → no buffer needed → ``k = top_k`` exactly."""
    stub = _stub_service_returning()
    _set_retrieval_service_for_tests(stub)

    await search_similar(query="q", top_k=5, collections=["kb"])

    assert stub.query_collection.await_args.kwargs["k"] == 5


async def test_search_similar_truncates_to_top_k_after_filter():
    """Even when many chunks pass ``min_score``, only ``top_k`` are
    returned."""
    stub = _stub_service_returning(*[(f"chunk-{i}", 0.99 - i * 0.01, {}) for i in range(20)])
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(
        query="q",
        top_k=3,
        min_score=0.0,
        collections=["kb"],
    )

    assert len(hits) == 3
    assert [h["content"] for h in hits] == ["chunk-0", "chunk-1", "chunk-2"]


async def test_search_similar_returns_empty_on_owu_retrieval_error():
    """OWU outage / 401 / 5xx / non-JSON → ``OwuRetrievalError`` → empty list.
    Production callers (context_builder) already swallow exceptions, but
    making the failure mode an empty return keeps the contract uniform
    across "no hits" and "OWU broken"."""
    stub = AsyncMock()
    stub.query_collection = AsyncMock(
        side_effect=OwuRetrievalError("simulated OWU outage", status_code=500),
    )
    _set_retrieval_service_for_tests(stub)

    hits = await search_similar(query="q", top_k=5, collections=["kb"])

    assert hits == []


async def test_search_similar_lets_unexpected_exceptions_bubble():
    """Only ``OwuRetrievalError`` is swallowed — a generic Exception (e.g.
    a typo bug in the service implementation) must propagate so we don't
    hide regressions behind a silently-empty RAG."""
    stub = AsyncMock()
    stub.query_collection = AsyncMock(side_effect=RuntimeError("bug"))
    _set_retrieval_service_for_tests(stub)

    with pytest.raises(RuntimeError):
        await search_similar(query="q", top_k=5, collections=["kb"])
