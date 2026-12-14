"""Open WebUI retrieval (RAG) bridge — httpx-backed implementation.

Replaces the retired local PGVector retrieval path
(see ``src/core/config.py:229`` historical comment) with a thin REST
client over OWU's existing retrieval API:

  * ``POST /api/v1/retrieval/query/collection`` — multi-KB search
  * ``POST /api/v1/retrieval/query/doc`` — single-document search

OWU does the embedding server-side using its globally-configured
``EMBEDDING_FUNCTION`` (today wired to FastAPI's own
``/v1/embeddings`` proxy in front of the embedding model). This guarantees that
the query vector lives in the same embedding space as the indexed
chunks — a class of dimension-mismatch bugs Alka used to risk by
calling :func:`embed` separately and feeding the result into a
different store.

Auth mirrors :class:`OwuKnowledgeService`: the Bearer is fetched from
OWU's own ``api_key`` Postgres table via :class:`OwuApiKeyResolver`.
The operator never copies ``sk-...`` into ``.env``.

This module is **strictly read-only** — query/collection and
query/doc only. Writes (file upload) happen exclusively through the
OWU UI; if MCP gains a write endpoint later, it goes through OWU's
``POST /api/v1/knowledge/{id}/file/add`` and is implemented in a
separate service. Mixing the two surfaces here would muddle the
error-handling story.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

from src.api.owu import OwuEndpoint
from src.common.api.owu import OwuRetrievalEnvelope, OwuRetrievalHit, OwuRetrievalResult
from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.core.api.http_api_client import HttpApiClient
from src.core.config import settings
from src.exceptions.http_api_exceptions import HttpStatusError
from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver
from src.interfaces.owu.i_owu_retrieval_service import IOwuRetrievalService
from src.services.owu.owu_api_key_resolver import OwuApiKeyResolver

logger = logging.getLogger(__name__)


_REQUEST_TIMEOUT_SECONDS: float = 20.0


_owu_retrieval_client = HttpApiClient(
    timeout=_REQUEST_TIMEOUT_SECONDS,
    name="owu-retrieval",
)


class OwuRetrievalError(RuntimeError):
    """Operator-friendly failure from the OWU retrieval bridge.

    Wraps every transport / parse / auth failure so call sites in
    ``search_similar`` see a single exception type. ``status_code``
    is set when the failure originated as an HTTP status; ``None``
    for transport / decode errors.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OwuRetrievalService(IOwuRetrievalService):
    """Default :class:`IOwuRetrievalService` — POSTs to OWU over HTTPS.

    Stateless per call. Concurrent RAG queries from multiple chat
    sessions share one instance — and one connection pool via
    :data:`_owu_retrieval_client`.
    """

    def __init__(
        self,
        api_key_resolver: IOwuApiKeyResolver | None = None,
    ) -> None:
        self._api_key_resolver = api_key_resolver or OwuApiKeyResolver()

    async def query_collection(
        self,
        query: str,
        collection_names: list[str],
        *,
        k: int | None = None,
    ) -> OwuRetrievalResult:
        if not collection_names:
            return OwuRetrievalResult(hits=[])

        payload: dict[str, Any] = {
            "collection_names": collection_names,
            "query": query,
        }
        if k is not None:
            payload["k"] = k

        envelope = await self._post(
            OwuEndpoint.RETRIEVAL_QUERY_COLLECTION,
            payload,
        )
        return self._envelope_to_result(envelope)

    async def query_doc(
        self,
        query: str,
        collection_name: str,
        *,
        k: int | None = None,
    ) -> OwuRetrievalResult:
        payload: dict[str, Any] = {
            "collection_name": collection_name,
            "query": query,
        }
        if k is not None:
            payload["k"] = k

        envelope = await self._post(
            OwuEndpoint.RETRIEVAL_QUERY_DOC,
            payload,
        )
        return self._envelope_to_result(envelope)

    async def _require_config(self) -> tuple[str, str]:
        """Validate URL is set, fetch the current API key; raise a
        clear :class:`OwuRetrievalError` on either failure."""
        url = (settings.openwebui_url or "").rstrip("/")
        if not url:
            raise OwuRetrievalError(
                "OPENWEBUI_URL is not configured; cannot reach OWU retrieval.",
            )
        try:
            token = await self._api_key_resolver.get()
        except Exception as exc:
            raise OwuRetrievalError(
                f"Could not resolve OWU admin API key: {exc}",
            ) from exc
        return url, token

    def _auth_headers(self, token: str) -> dict[str, str]:
        return {
            HeaderType.AUTHORIZATION: f"{HeaderValue.BEARER} {token}",
            HeaderType.ACCEPT: "application/json",
            HeaderType.CONTENT_TYPE: "application/json",
        }

    def _map_status_to_error(
        self,
        status_code: int,
        endpoint: OwuEndpoint,
    ) -> OwuRetrievalError:
        logger.warning("OWU POST %s returned HTTP %s", endpoint.value, status_code)
        if status_code == 401:
            detail = (
                "Authentication failed — OWU rejected the admin API "
                "key for retrieval. Regenerate it in OWU UI → "
                "Settings → Account → API Keys (JWT Expiration = -1)."
            )
        elif status_code == 400:
            detail = (
                "OWU rejected the retrieval request as malformed — "
                "check that owu_kb_collections contains valid "
                "knowledge.id UUIDs."
            )
        elif status_code == 404:
            detail = (
                "Endpoint not found — your Open WebUI version may not "
                "expose this retrieval path; check the upstream "
                "changelog."
            )
        else:
            detail = f"Open WebUI returned HTTP {status_code} from {endpoint.value}."
        return OwuRetrievalError(detail, status_code=status_code)

    async def _post(
        self,
        endpoint: OwuEndpoint,
        payload: dict[str, Any],
    ) -> OwuRetrievalEnvelope:
        """Issue one authenticated POST and parse the response into
        :class:`OwuRetrievalEnvelope`.

        Centralised so the public methods stay small and stay in sync
        on retry / timeout / header policy.
        """
        url, token = await self._require_config()
        try:
            resp = await _owu_retrieval_client.post(
                f"{url}{endpoint.value}",
                json=payload,
                headers=self._auth_headers(token),
            )
            raw = resp.json()
        except HttpStatusError as exc:
            raise self._map_status_to_error(exc.status_code, endpoint) from exc
        except json.JSONDecodeError as exc:
            logger.warning(
                "OWU POST %s returned non-JSON body: %s",
                endpoint.value,
                exc,
            )
            raise OwuRetrievalError(
                "Open WebUI returned a non-JSON body where one was expected.",
            ) from exc

        try:
            return OwuRetrievalEnvelope.model_validate(raw)
        except ValidationError as exc:
            logger.warning(
                "OWU POST %s returned an envelope that fails schema validation: %s",
                endpoint.value,
                exc,
            )
            raise OwuRetrievalError(
                "Open WebUI retrieval response did not match the "
                "expected shape — OWU may have changed its API.",
            ) from exc

    @staticmethod
    def _envelope_to_result(
        envelope: OwuRetrievalEnvelope,
    ) -> OwuRetrievalResult:
        """Flatten the ChromaDB-style ``[[…]]`` envelope to a list of
        :class:`OwuRetrievalHit`.

        We only ever send one query, so we read row 0 of every outer
        list. Empty distances/documents/metadatas (no hits) yields an
        empty result without raising. If the three inner lists ever
        diverge in length (OWU bug), we trim to the shortest — losing
        data is preferable to a partial-result crash mid-chat.
        """
        distances = envelope.distances[0] if envelope.distances else []
        documents = envelope.documents[0] if envelope.documents else []
        metadatas = envelope.metadatas[0] if envelope.metadatas else []

        hits: list[OwuRetrievalHit] = []
        for distance, document, metadata in zip(
            distances,
            documents,
            metadatas,
            strict=False,
        ):
            score = max(0.0, min(1.0, float(distance)))
            hits.append(
                OwuRetrievalHit(
                    content=document,
                    metadata=metadata or {},
                    score=score,
                )
            )
        return OwuRetrievalResult(hits=hits)
