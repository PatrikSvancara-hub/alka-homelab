from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from src.common.api.owu import OwuRetrievalEnvelope, OwuRetrievalHit
from src.services.owu.owu_retrieval_service import (
    OwuRetrievalError,
    OwuRetrievalService,
)

from .conftest import requires_owu


def test_envelope_to_result_flattens_inner_lists():
    """OWU returns ``{distances:[[...]], documents:[[...]], metadatas:[[...]]}``.
    We send a single query, so the outer dimension is always 1 and we want a
    flat list of hits in the same order."""
    envelope = OwuRetrievalEnvelope(
        distances=[[0.91, 0.74, 0.55]],
        documents=[["chunk A", "chunk B", "chunk C"]],
        metadatas=[[{"file_id": "a"}, {"file_id": "b"}, {"file_id": "c"}]],
    )

    result = OwuRetrievalService._envelope_to_result(envelope)

    assert [h.content for h in result.hits] == ["chunk A", "chunk B", "chunk C"]
    assert [h.score for h in result.hits] == [0.91, 0.74, 0.55]
    assert [h.metadata["file_id"] for h in result.hits] == ["a", "b", "c"]


def test_envelope_to_result_empty_envelope_yields_zero_hits():
    """When OWU has no chunks to return it emits empty inner lists (or
    explicit JSON null which our envelope coerces to []). Either way we
    must produce an empty result without raising."""
    assert OwuRetrievalService._envelope_to_result(OwuRetrievalEnvelope()).hits == []
    assert (
        OwuRetrievalService._envelope_to_result(
            OwuRetrievalEnvelope(distances=[[]], documents=[[]], metadatas=[[]])
        ).hits
        == []
    )


def test_envelope_to_result_clamps_score_to_unit_interval():
    """A defensive guard: if OWU ever returns a score slightly out of
    [0, 1] due to float drift, the Pydantic field constraint would crash
    the chat turn. _envelope_to_result clamps before constructing the
    OwuRetrievalHit so an upstream bug degrades gracefully."""
    envelope = OwuRetrievalEnvelope(
        distances=[[1.0001, -0.0001]],
        documents=[["clipped high", "clipped low"]],
        metadatas=[[{}, {}]],
    )

    result = OwuRetrievalService._envelope_to_result(envelope)

    assert result.hits[0].score == 1.0
    assert result.hits[1].score == 0.0


@pytest.mark.asyncio
async def test_query_collection_empty_names_short_circuits_without_http():
    """Empty collection_names must yield zero hits without touching the
    network. OWU's endpoint rejects empty lists with a 400; saving the
    round-trip both eliminates that confusing error path and lets RAG
    work even when OWU is unreachable (we just return nothing)."""
    fake_resolver = AsyncMock()
    fake_resolver.get = AsyncMock(return_value="never-called")
    service = OwuRetrievalService(api_key_resolver=fake_resolver)

    result = await service.query_collection("anything", [])

    assert result.hits == []
    fake_resolver.get.assert_not_called()


@requires_owu
@pytest.mark.asyncio
async def test_live_query_collection_returns_hits_from_seeded_kb(
    owu_retrieval_service,
    db_conn,
    owu_logs,
):
    """Pick a KB the user has actually populated and confirm the service
    returns at least one hit for a relevant query.

    The query is intentionally vague ("test") so it matches *something*
    in every English/Slovak/Czech KB the user has — the suite is robust
    against KB content changing over time. The point isn't to test
    semantic relevance; it's to confirm the wire is up and the
    envelope-to-result flattening works end-to-end.
    """
    kb_row = await db_conn.fetchrow("""
        SELECT k.id, k.name, COUNT(kf.file_id) AS file_count
        FROM knowledge k
        JOIN knowledge_file kf ON kf.knowledge_id = k.id
        GROUP BY k.id, k.name
        ORDER BY file_count DESC
        LIMIT 1
    """)
    if kb_row is None or kb_row["file_count"] == 0:
        pytest.skip("No KB with attached files — upload a file first.")

    result = await owu_retrieval_service.query_collection(
        query="test scenario specification document",
        collection_names=[kb_row["id"]],
        k=5,
    )

    assert result.hits, (
        f"KB {kb_row['name']} has {kb_row['file_count']} files but the "
        f"retrieval endpoint returned 0 hits. Embedding pipeline broken? "
        f"(separate task — but this test pins down the wire is correct.)"
    )
    for hit in result.hits:
        assert isinstance(hit, OwuRetrievalHit)
        assert hit.content, "Empty content in a retrieval hit — OWU shape changed?"
        assert 0.0 <= hit.score <= 1.0


@requires_owu
@pytest.mark.asyncio
async def test_live_query_collection_unknown_collection_returns_empty(
    owu_retrieval_service,
    owu_logs,
):
    """A syntactically valid collection_name that doesn't exist in OWU's
    document_chunk table must produce an empty result, not raise.

    The MCP layer relies on this contract: a stale KB id in
    settings.owu_kb_collections must not poison every chat turn."""
    result = await owu_retrieval_service.query_collection(
        query="anything",
        collection_names=["00000000-0000-0000-0000-000000000000"],
        k=5,
    )
    assert result.hits == []


@requires_owu
@pytest.mark.asyncio
async def test_live_invalid_bearer_raises_owu_retrieval_error(owu_logs):
    """A wrong API key must surface as OwuRetrievalError(401), not a raw
    HTTP exception. Production search_similar() catches OwuRetrievalError
    and degrades to "no RAG context" — if the exception type changes,
    that swallow chain breaks silently."""
    bad_resolver = AsyncMock()
    bad_resolver.get = AsyncMock(return_value="sk-definitely-not-a-real-key")
    service = OwuRetrievalService(api_key_resolver=bad_resolver)

    with pytest.raises(OwuRetrievalError) as exc_info:
        await service.query_collection(
            query="anything",
            collection_names=["00000000-0000-0000-0000-000000000000"],
        )

    assert exc_info.value.status_code == 401
    assert "API key" in str(exc_info.value) or "Authentication" in str(exc_info.value)


@requires_owu
@pytest.mark.asyncio
async def test_live_query_doc_targets_single_collection(
    owu_retrieval_service,
    db_conn,
    owu_logs,
):
    """query_doc must accept the file-<file_id> collection naming OWU
    uses for single-document collections (created by process_file path).
    Even if no such file collection exists for this query, the call
    must succeed with an empty result."""
    result = await owu_retrieval_service.query_doc(
        query="anything",
        collection_name="file-00000000-0000-0000-0000-000000000000",
        k=3,
    )
    assert result.hits == []
