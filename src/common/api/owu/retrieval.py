"""Typed shapes for Open WebUI retrieval API responses.

OWU's ``/api/v1/retrieval/query/collection`` and ``…/query/doc``
endpoints return a ChromaDB-style envelope:

    {
      "distances":  [[0.82, 0.74, 0.65]],   # outer = per query, inner = per chunk
      "documents":  [["chunk text 1", "chunk text 2", "chunk text 3"]],
      "metadatas":  [[{...}, {...}, {...}]]
    }

We always send a SINGLE query, so the outer list has length 1. The
``distances`` field is named after ChromaDB's vector-store contract but
OWU has already converted them into *cosine similarity scores*
(higher = better; see ``merge_and_sort_query_results`` in
``open_webui/retrieval/utils.py``). We expose them as ``score`` to
avoid leaking that internal misnomer to call sites.

The :class:`OwuRetrievalHit` flatten step happens in
``OwuRetrievalService`` — DTOs here mirror the wire shape. Concrete
callers (``search_similar``) consume :attr:`OwuRetrievalResult.hits`
which is already in score-descending order.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field, field_validator

from src.utils.serialization.serializer_provider import AppBaseModel


class OwuRetrievalEnvelope(AppBaseModel):
    """Raw wire shape from OWU's retrieval endpoints.

    Kept as a separate model from :class:`OwuRetrievalResult` so the
    transport-level decoding stays auditable in isolation — the
    flattening to :class:`OwuRetrievalHit` happens in the service
    layer, not at parse time.
    """

    model_config = ConfigDict(extra="ignore")

    distances: list[list[float]] = Field(default_factory=list)
    documents: list[list[str]] = Field(default_factory=list)
    metadatas: list[list[dict[str, Any]]] = Field(default_factory=list)

    @field_validator("distances", "documents", "metadatas", mode="before")
    @classmethod
    def _coerce_null_to_empty(cls, value: Any) -> Any:
        return value if value is not None else []


class OwuRetrievalHit(AppBaseModel):
    """One chunk returned by OWU retrieval.

    ``score`` is a cosine similarity in [0.0, 1.0] — higher = more
    relevant. Compatible with the existing ``min_score`` filter in
    :func:`src.db.repositories.pgvector_queries.search_similar` so
    callers do not branch on score semantics.
    """

    content: str = Field(..., description="Chunk text extracted by OWU.")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Per-chunk metadata as stored by OWU's vector store. "
            "Typically includes ``file_id``, ``source``, ``hash``, "
            "and optionally page/section indices."
        ),
    )
    score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Cosine similarity in [0, 1]; higher = more relevant.",
    )


class OwuRetrievalResult(AppBaseModel):
    """Service-facing result — flat list of hits, already score-sorted."""

    hits: list[OwuRetrievalHit] = Field(default_factory=list)
