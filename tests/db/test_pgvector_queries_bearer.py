from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.common.api.owu import OwuCollection, OwuRetrievalHit, OwuRetrievalResult
from src.db.repositories import pgvector_queries
from src.db.repositories.pgvector_queries import (
    _set_knowledge_service_for_tests,
    _set_retrieval_service_for_tests,
    search_similar,
)


def _retrieval_stub(*hits: tuple[str, float, dict]) -> AsyncMock:
    stub = AsyncMock()
    stub.query_collection = AsyncMock(
        return_value=OwuRetrievalResult(
            hits=[OwuRetrievalHit(content=c, score=s, metadata=m) for c, s, m in hits]
        )
    )
    return stub


def _knowledge_stub(collections: list[OwuCollection] | None = None) -> AsyncMock:
    stub = AsyncMock()
    stub.list_collections = AsyncMock(return_value=collections or [])
    return stub


@pytest.fixture(autouse=True)
def _isolate_singletons():
    yield
    _set_retrieval_service_for_tests(None)
    _set_knowledge_service_for_tests(None)


async def test_admin_path_reuses_module_singletons():
    """When ``bearer_token`` is None, ``search_similar`` reuses the
    module-level admin singletons via ``_get_*_service`` — the
    constructors for fresh per-call services must NOT be touched."""
    admin_retrieval = _retrieval_stub(("admin chunk", 0.9, {}))
    admin_knowledge = _knowledge_stub(
        [
            OwuCollection(id="kb-A", name="A", description="", user_id=None),
        ]
    )
    _set_retrieval_service_for_tests(admin_retrieval)
    _set_knowledge_service_for_tests(admin_knowledge)

    with (
        patch.object(
            pgvector_queries,
            "FixedTokenResolver",
        ) as fixed_ctor,
        patch.object(
            pgvector_queries,
            "OwuRetrievalService",
        ) as retrieval_ctor,
        patch.object(
            pgvector_queries,
            "OwuKnowledgeService",
        ) as knowledge_ctor,
    ):
        hits = await search_similar(
            query="anything",
            top_k=5,
            bearer_token=None,
        )

    assert hits and hits[0]["content"] == "admin chunk"
    fixed_ctor.assert_not_called()
    retrieval_ctor.assert_not_called()
    knowledge_ctor.assert_not_called()
    admin_retrieval.query_collection.assert_awaited_once()
    admin_knowledge.list_collections.assert_awaited_once()


async def test_bearer_path_constructs_per_call_services_with_fixed_resolver():
    """A non-None bearer must build a FixedTokenResolver(bearer) and pass
    it as ``api_key_resolver`` into BOTH the per-call retrieval and the
    per-call knowledge service. The admin singletons must stay untouched."""
    admin_retrieval = AsyncMock()
    admin_knowledge = AsyncMock()
    _set_retrieval_service_for_tests(admin_retrieval)
    _set_knowledge_service_for_tests(admin_knowledge)

    per_call_retrieval = _retrieval_stub(("user-scoped chunk", 0.95, {}))
    per_call_knowledge = _knowledge_stub(
        [
            OwuCollection(id="kb-U", name="user-only", description="", user_id=None),
        ]
    )

    with (
        patch.object(
            pgvector_queries,
            "FixedTokenResolver",
        ) as fixed_ctor,
        patch.object(
            pgvector_queries,
            "OwuRetrievalService",
            return_value=per_call_retrieval,
        ) as retrieval_ctor,
        patch.object(
            pgvector_queries,
            "OwuKnowledgeService",
            return_value=per_call_knowledge,
        ) as knowledge_ctor,
    ):
        fake_resolver = MagicMock(name="fake_resolver")
        fixed_ctor.return_value = fake_resolver

        hits = await search_similar(
            query="my private docs",
            top_k=5,
            bearer_token="sk-user-aaaa",
        )

    fixed_ctor.assert_called_once_with("sk-user-aaaa")
    retrieval_ctor.assert_called_once_with(api_key_resolver=fake_resolver)
    knowledge_ctor.assert_called_once_with(api_key_resolver=fake_resolver)

    assert hits and hits[0]["content"] == "user-scoped chunk"
    per_call_knowledge.list_collections.assert_awaited_once()
    per_call_retrieval.query_collection.assert_awaited_once()

    admin_retrieval.query_collection.assert_not_called()
    admin_knowledge.list_collections.assert_not_called()


async def test_bearer_path_does_discovery_against_user_service_not_admin():
    """Strict per-user invariant: even the ``list_collections`` discovery
    hop goes through the bearer-scoped knowledge service so OWU returns
    only the KBs the caller can see. Mixing admin discovery with
    user-scoped retrieval would leak collection IDs the user has no
    rights to."""
    admin_retrieval = AsyncMock()
    admin_knowledge = AsyncMock()
    _set_retrieval_service_for_tests(admin_retrieval)
    _set_knowledge_service_for_tests(admin_knowledge)

    user_knowledge = _knowledge_stub(
        [
            OwuCollection(id="kb-U", name="user-only", description="", user_id=None),
        ]
    )
    user_retrieval = _retrieval_stub(("chunk", 0.8, {}))

    with (
        patch.object(
            pgvector_queries,
            "FixedTokenResolver",
        ),
        patch.object(
            pgvector_queries,
            "OwuRetrievalService",
            return_value=user_retrieval,
        ),
        patch.object(
            pgvector_queries,
            "OwuKnowledgeService",
            return_value=user_knowledge,
        ),
    ):
        await search_similar(query="q", top_k=5, bearer_token="sk-user")

    user_knowledge.list_collections.assert_awaited_once()
    admin_knowledge.list_collections.assert_not_called()

    user_retrieval.query_collection.assert_awaited_once()
    sent_ids = user_retrieval.query_collection.await_args.kwargs["collection_names"]
    assert sent_ids == ["kb-U"]
    admin_retrieval.query_collection.assert_not_called()


async def test_bearer_path_skips_discovery_when_collections_supplied():
    """Power callers can pre-resolve the collection list (e.g. the
    kb_injector's rag_target match) and pass it explicitly. The per-user
    knowledge service must NOT be queried in that case — the caller
    already paid the discovery cost upstream with their own bearer."""
    user_knowledge = _knowledge_stub()
    user_retrieval = _retrieval_stub(("chunk", 0.9, {}))

    with (
        patch.object(
            pgvector_queries,
            "FixedTokenResolver",
        ),
        patch.object(
            pgvector_queries,
            "OwuRetrievalService",
            return_value=user_retrieval,
        ),
        patch.object(
            pgvector_queries,
            "OwuKnowledgeService",
            return_value=user_knowledge,
        ),
    ):
        await search_similar(
            query="q",
            top_k=5,
            collections=["kb-explicit-1", "kb-explicit-2"],
            bearer_token="sk-user",
        )

    user_knowledge.list_collections.assert_not_called()
    user_retrieval.query_collection.assert_awaited_once()
    sent_ids = user_retrieval.query_collection.await_args.kwargs["collection_names"]
    assert sent_ids == ["kb-explicit-1", "kb-explicit-2"]
