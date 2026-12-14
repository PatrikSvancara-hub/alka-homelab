"""Unit tests for the Open WebUI knowledge bridge.

The service owns its httpx integration internally; tests inject a
captured-response double through Python's :mod:`unittest.mock` to
exercise the real :class:`OwuKnowledgeService` code path (URL building,
header construction, response parsing, error mapping) without touching
the network or pulling httpx test utilities into call sites.

Coverage:
  * Config gate — missing URL / token raises :class:`OwuKnowledgeError`.
  * Response shape parsing — typed DTOs accept production OWU JSON.
  * Both content endpoint shapes — ``{"content": "..."}`` envelope and
    bare-text body — round-trip identically.
  * Auth header — ``Authorization: Bearer <token>`` is set on every
    call.
  * Error translation — 401 / 404 / 5xx surface as
    :class:`OwuKnowledgeError` with a status code, never as raw httpx
    exceptions.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.common.api.owu import OwuFile, OwuKnowledgeDetail
from src.services.owu.owu_knowledge_service import (
    OwuKnowledgeError,
    OwuKnowledgeService,
)


@pytest.fixture
def patched_settings() -> Generator[None]:
    """Pin OWU URL + stub the API-key resolver for the duration of one test.

    The resolver lives in :mod:`src.services.owu.owu_api_key_resolver`;
    patching its ``get`` method to return a fixed string keeps every
    test that exercises :class:`OwuKnowledgeService` independent of the
    Postgres ``api_key`` table.
    """
    with (
        patch(
            "src.services.owu.owu_knowledge_service.settings.openwebui_url",
            "http://owu.test",
        ),
        patch(
            "src.services.owu.owu_knowledge_service.OwuApiKeyResolver.get",
            new=AsyncMock(return_value="sk-test-token"),
        ),
    ):
        yield


def _stub_async_client(
    *,
    status_code: int = 200,
    body: bytes = b"",
    json_body: Any = None,
    capture: dict[str, Any] | None = None,
    raise_transport: bool = False,
    routes: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> Any:
    """Return a context-manager double that mimics ``httpx.AsyncClient``.

    Two modes:

    * **Single-route** (``status_code`` + ``json_body``/``body``) — every
      call returns the same stub response. Good for simple read tests.
    * **Multi-route** (``routes={("GET", "/path"): {...}, ...}``) — each
      ``(method, path-suffix)`` pair has its own status + body. The
      suffix matcher uses ``endswith`` so callers can register the
      OWU path under test without the base URL prefix. Used by the
      ``get_or_create_collection`` flow which does GET-then-POST.

    All calls land in ``capture["calls"]`` as a list of dicts so tests
    can assert exact request shape.
    """

    if capture is not None:
        capture.setdefault("calls", [])

    def _resolve(method: str, url: str) -> httpx.Response:
        req = httpx.Request(method, url)

        def _build(sc: int, **kw: Any) -> httpx.Response:
            r = httpx.Response(sc, **kw)
            r.request = req
            return r

        if routes is not None:
            url_no_query = url.split("?", 1)[0]
            for (m, suffix), spec in routes.items():
                if m == method and url_no_query.endswith(suffix):
                    sc = spec.get("status_code", 200)
                    if "json_body" in spec:
                        return _build(sc, json=spec["json_body"])
                    return _build(
                        sc,
                        content=spec.get("body", b""),
                        headers={"content-type": "text/plain"},
                    )
            return _build(404, json={"detail": "no route"})
        if json_body is not None:
            return _build(status_code, json=json_body)
        return _build(
            status_code,
            content=body,
            headers={"content-type": "text/plain"},
        )

    class _Client:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def aclose(self) -> None:
            return None

        async def _record(
            self,
            method: str,
            url: str,
            **kwargs: Any,
        ) -> httpx.Response:
            if capture is not None:
                entry: dict[str, Any] = {"method": method, "url": url}
                if "headers" in kwargs:
                    entry["headers"] = kwargs["headers"]
                if "json" in kwargs:
                    entry["json"] = kwargs["json"]
                if "files" in kwargs:
                    files = kwargs["files"]
                    file_field = files.get("file") if isinstance(files, dict) else None
                    if isinstance(file_field, tuple):
                        entry["file"] = {
                            "filename": file_field[0],
                            "bytes": file_field[1],
                            "content_type": (file_field[2] if len(file_field) > 2 else None),
                        }
                capture["calls"].append(entry)
                capture["url"] = url
                capture["headers"] = kwargs.get("headers", {})
            if raise_transport:
                raise httpx.ConnectError("simulated connection refused")
            return _resolve(method, url)

        async def request(self, method: str, url: str, **kwargs: Any) -> Any:
            return await self._record(method, url, **kwargs)

        async def get(self, url: str, **kwargs: Any) -> Any:
            return await self._record("GET", url, **kwargs)

        async def post(self, url: str, **kwargs: Any) -> Any:
            return await self._record("POST", url, **kwargs)

    return _Client


@pytest.fixture(autouse=True)
def _reset_owu_client() -> Generator[None]:
    """Drop the module-level OWU :class:`HttpApiClient`'s cached httpx
    client before AND after every test.

    The service holds a process-wide ``HttpApiClient`` singleton; its
    inner ``httpx.AsyncClient`` is built lazily on first use and then
    cached. Tests patch ``httpx.AsyncClient`` globally, so we must drop
    the cache before each test (so the next call picks up the patched
    class) and after each test (so a later test that does NOT patch
    doesn't reuse a stub client built under a different test's patch).
    """
    from src.services.owu.owu_knowledge_service import _owu_client

    _owu_client._client = None
    yield
    _owu_client._client = None


@pytest.mark.asyncio
async def test_missing_url_raises_clear_error() -> None:
    """Empty ``openwebui_url`` must surface as :class:`OwuKnowledgeError`
    with an operator-friendly message — not as a raw httpx connect error."""
    with (
        patch(
            "src.services.owu.owu_knowledge_service.settings.openwebui_url",
            "",
        ),
        patch(
            "src.services.owu.owu_knowledge_service.OwuApiKeyResolver.get",
            new=AsyncMock(return_value="sk-test"),
        ),
    ):
        with pytest.raises(OwuKnowledgeError, match="OPENWEBUI_URL is not configured"):
            await OwuKnowledgeService().list_collections()


@pytest.mark.asyncio
async def test_resolver_failure_raises_clear_error() -> None:
    """When the api_key table is empty / unreadable the resolver raises
    :class:`OwuKnowledgeError` with an operator-friendly message. The
    service must propagate it verbatim — no extra wrapping that hides
    the cause."""
    with (
        patch(
            "src.services.owu.owu_knowledge_service.settings.openwebui_url",
            "http://owu.test",
        ),
        patch(
            "src.services.owu.owu_knowledge_service.OwuApiKeyResolver.get",
            new=AsyncMock(
                side_effect=OwuKnowledgeError(
                    "No admin API key found in OWU's api_key table. "
                    "Generate one in OWU UI → Settings → Account → API Keys.",
                )
            ),
        ),
    ):
        with pytest.raises(
            OwuKnowledgeError,
            match="No admin API key found",
        ):
            await OwuKnowledgeService().list_collections()


@pytest.mark.asyncio
async def test_list_collections_parses_paginated_shape(
    patched_settings: None,
) -> None:
    """OWU 0.6+ wraps the list in ``{"items": [...], "total": N}``.
    The service must extract ``items`` transparently and parse each
    row as :class:`OwuCollection`."""
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/knowledge/"): {
            "json_body": {
                "items": [
                    {
                        "id": "c1",
                        "name": "Alka-Homelab RAG",
                        "description": "Auto-created",
                        "user_id": "u1",
                    },
                    {
                        "id": "c2",
                        "name": "Internal Wiki",
                        "description": "",
                        "user_id": "u1",
                    },
                ],
                "total": 2,
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes, capture=capture),
    ):
        collections = await OwuKnowledgeService().list_collections()

    assert len(collections) == 2
    assert collections[0].name == "Alka-Homelab RAG"
    assert collections[1].name == "Internal Wiki"
    assert capture["calls"][0]["headers"]["Authorization"] == "Bearer sk-test-token"


@pytest.mark.asyncio
async def test_list_collections_parses_legacy_flat_list(
    patched_settings: None,
) -> None:
    """Older OWU versions returned a plain JSON list. The service must
    still parse those so a downgrade or a long-lived installation works."""
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/knowledge/"): {
            "json_body": [
                {
                    "id": "c1",
                    "name": "Legacy Collection",
                    "description": "Old shape",
                    "user_id": "u1",
                },
            ],
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes, capture=capture),
    ):
        collections = await OwuKnowledgeService().list_collections()

    assert len(collections) == 1
    assert collections[0].name == "Legacy Collection"
    assert collections[0].description == "Old shape"
    assert (
        sum(
            1 for c in capture["calls"] if c["method"] == "GET" and "/api/v1/knowledge/" in c["url"]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_get_collection_returns_files(patched_settings: None) -> None:
    capture: dict[str, Any] = {}
    json_body = {
        "id": "c1",
        "name": "Product Docs",
        "files": [
            {
                "id": "f1",
                "filename": "CEPS-QA-spec.pdf",
                "meta": {"size": 12345, "content_type": "application/pdf"},
            },
            {"id": "f2", "filename": "ceps-tests.md"},
        ],
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body=json_body, capture=capture),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    assert capture["url"] == "http://owu.test/api/v1/knowledge/c1"
    assert isinstance(detail, OwuKnowledgeDetail)
    assert detail.id == "c1"
    assert len(detail.files) == 2
    assert detail.files[0].filename == "CEPS-QA-spec.pdf"
    assert detail.files[0].meta["content_type"] == "application/pdf"


@pytest.mark.asyncio
async def test_get_collection_handles_null_files_list(
    patched_settings: None,
) -> None:
    """Empty collections arrive as ``files: null``, not ``files: []``.

    Without the ``files`` field_validator this raised ValidationError
    because Pydantic refused to coerce ``None`` to ``list[OwuFile]``.
    """
    json_body = {
        "id": "c-empty",
        "name": "Empty Collection",
        "description": None,
        "files": None,
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body=json_body),
    ):
        detail = await OwuKnowledgeService().get_collection("c-empty")

    assert detail.files == []


@pytest.mark.asyncio
async def test_get_collection_handles_filemetadata_response_shape(
    patched_settings: None,
) -> None:
    """``FileMetadataResponse`` shape has no top-level ``filename`` —
    the display name lives inside ``meta['name']``.

    Without :attr:`OwuFile.display_name` the consumer matched filters
    against ``f.filename`` which was always empty in this shape, so
    every ``file_filter`` substring search ran against ``""``.
    """
    json_body = {
        "id": "c-meta",
        "name": "Metadata Collection",
        "files": [
            {
                "id": "f-meta-1",
                "meta": {
                    "name": "design-doc.pdf",
                    "content_type": "application/pdf",
                },
                "created_at": 1700000000,
                "updated_at": 1700000001,
            },
            {
                "id": "f-meta-2",
                "meta": {"name": "spec.md"},
            },
        ],
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body=json_body),
    ):
        detail = await OwuKnowledgeService().get_collection("c-meta")

    assert len(detail.files) == 2
    assert detail.files[0].filename == ""
    assert detail.files[0].display_name == "design-doc.pdf"
    assert detail.files[1].display_name == "spec.md"


@pytest.mark.asyncio
async def test_get_collection_handles_null_meta_on_file(
    patched_settings: None,
) -> None:
    """A freshly uploaded file before OWU's extractor has run carries
    ``meta: null``. The ``meta`` field_validator coerces null → ``{}``
    so the consumer can call ``.get(...)`` without a None guard."""
    json_body = {
        "id": "c-nullmeta",
        "name": "Null Meta Collection",
        "files": [
            {"id": "f-nm-1", "filename": "ready.txt", "meta": None},
        ],
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body=json_body),
    ):
        detail = await OwuKnowledgeService().get_collection("c-nullmeta")

    assert detail.files[0].meta == {}
    assert detail.files[0].display_name == "ready.txt"


@pytest.mark.asyncio
async def test_get_collection_owu_0_9_fetches_files_listing(
    patched_settings: None,
) -> None:
    """OWU 0.9.x detail returns ``files: null``; the listing endpoint
    carries the real file rows. The service must hit both and merge."""
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/knowledge/c1"): {
            "json_body": {
                "id": "c1",
                "name": "QA & Tests",
                "description": "Test docs",
                "files": None,
            },
        },
        ("GET", "/api/v1/knowledge/c1/files"): {
            "json_body": {
                "items": [
                    {
                        "id": "f1",
                        "filename": "README.md",
                        "meta": {"size": 4096, "content_type": "text/markdown"},
                        "data": {
                            "status": "completed",
                            "content": "# README\nAutomated tests for the example project.",
                        },
                    },
                    {
                        "id": "f2",
                        "filename": "AUDIT.md",
                        "meta": {"size": 8192},
                        "data": {
                            "status": "completed",
                            "content": "Audit notes",
                        },
                    },
                ],
                "directories": [],
                "breadcrumbs": [],
                "total": 2,
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes, capture=capture),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    paths = [c["url"] for c in capture["calls"]]
    assert paths[0] == "http://owu.test/api/v1/knowledge/c1"
    assert paths[1] == "http://owu.test/api/v1/knowledge/c1/files"

    assert len(detail.files) == 2
    assert detail.files[0].id == "f1"
    assert detail.files[0].filename == "README.md"
    assert detail.files[0].content == "# README\nAutomated tests for the example project."
    assert detail.files[1].id == "f2"
    assert detail.files[1].content == "Audit notes"


@pytest.mark.asyncio
async def test_get_collection_skips_content_when_status_not_completed(
    patched_settings: None,
) -> None:
    """Inline ``data.content`` is only trusted when the extraction
    pipeline reports ``data.status == 'completed'``. Anything else
    (processing, failed) leaves :attr:`OwuFile.content` as ``None`` so
    the MCP tool falls back to the per-file content hop."""
    routes = {
        ("GET", "/api/v1/knowledge/c1"): {
            "json_body": {"id": "c1", "name": "C", "files": None},
        },
        ("GET", "/api/v1/knowledge/c1/files"): {
            "json_body": {
                "items": [
                    {
                        "id": "f-done",
                        "filename": "ready.md",
                        "data": {"status": "completed", "content": "ok"},
                    },
                    {
                        "id": "f-proc",
                        "filename": "still-processing.pdf",
                        "data": {
                            "status": "processing",
                            "content": "stale partial extract",
                        },
                    },
                    {
                        "id": "f-fail",
                        "filename": "broken.docx",
                        "data": {"status": "failed"},
                    },
                ],
                "total": 3,
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    by_id = {f.id: f for f in detail.files}
    assert by_id["f-done"].content == "ok"
    assert by_id["f-proc"].content is None
    assert by_id["f-fail"].content is None


@pytest.mark.asyncio
async def test_get_collection_files_listing_404_returns_empty(
    patched_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An older OWU release without the dedicated listing endpoint
    returns 404. The service must log and return the metadata-only
    detail with empty files — never bubble the 404 up to the MCP tool
    (which would then surface a confusing 'OWU returned 404' to the
    model when the real cause is a missing endpoint on a downgrade)."""
    routes = {
        ("GET", "/api/v1/knowledge/c1"): {
            "json_body": {
                "id": "c1",
                "name": "Legacy Collection",
                "files": None,
            },
        },
        ("GET", "/api/v1/knowledge/c1/files"): {
            "status_code": 404,
            "json_body": {"detail": "not found"},
        },
    }
    with (
        patch(
            "httpx.AsyncClient",
            _stub_async_client(routes=routes),
        ),
        caplog.at_level("INFO"),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    assert detail.id == "c1"
    assert detail.files == []
    assert any("pre-0.9 OWU" in rec.getMessage() for rec in caplog.records), [
        r.getMessage() for r in caplog.records
    ]


@pytest.mark.asyncio
async def test_get_collection_skips_files_hop_when_inline_present(
    patched_settings: None,
) -> None:
    """Legacy OWU still inlines ``files: [...]`` on the detail endpoint.
    Skip the second hop so we don't waste a round-trip on a flat list
    we already have."""
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/knowledge/c1"): {
            "json_body": {
                "id": "c1",
                "name": "Legacy",
                "files": [
                    {"id": "f1", "filename": "inline.md"},
                ],
            },
        },
        ("GET", "/api/v1/knowledge/c1/files"): {
            "status_code": 500,
            "json_body": {"detail": "must not be called"},
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes, capture=capture),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    paths = [c["url"] for c in capture["calls"]]
    assert paths == ["http://owu.test/api/v1/knowledge/c1"], (
        f"second-hop fetch must be skipped when detail already carried a file list — got {paths}"
    )
    assert len(detail.files) == 1
    assert detail.files[0].filename == "inline.md"
    assert detail.files[0].content is None


@pytest.mark.asyncio
async def test_get_collection_listing_malformed_returns_empty(
    patched_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A schema drift on the listing endpoint must not crash the
    metadata fetch — log the body excerpt, return ``files=[]``, let the
    MCP tool surface 'empty collection' so the operator can spot it."""
    routes = {
        ("GET", "/api/v1/knowledge/c1"): {
            "json_body": {"id": "c1", "name": "C", "files": None},
        },
        ("GET", "/api/v1/knowledge/c1/files"): {
            "json_body": {"items": {"not": "a list"}, "total": 0},
        },
    }
    with (
        patch(
            "httpx.AsyncClient",
            _stub_async_client(routes=routes),
        ),
        caplog.at_level("ERROR"),
    ):
        detail = await OwuKnowledgeService().get_collection("c1")

    assert detail.files == []
    assert any(
        "/files" in rec.getMessage() and "unexpected shape" in rec.getMessage()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_get_collection_validation_error_logs_body_excerpt(
    patched_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When OWU genuinely emits an unparseable shape (a future
    upstream schema change), the error log must include the response
    body so the next operator can diagnose without reproducing the
    call by hand. Prior to this fix the log carried only Pydantic's
    field-path message and the raw bytes were lost on the floor."""
    json_body = {"id": "c-bad", "files": "this-is-not-a-list"}

    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body=json_body),
    ):
        with pytest.raises(
            OwuKnowledgeError,
            match="unexpected collection detail shape",
        ):
            await OwuKnowledgeService().get_collection("c-bad")

    matching = [
        r for r in caplog.records if "body head=" in r.getMessage() and "c-bad" in r.getMessage()
    ]
    assert matching, (
        "ValidationError log must include 'body head=' with the raw "
        "response excerpt so future schema drift is diagnosable from "
        "logs alone."
    )


def test_owu_file_display_name_resolution_order() -> None:
    """Pin the resolution order documented on :attr:`OwuFile.display_name`:

      1. Top-level ``filename`` (``FileModelResponse`` shape).
      2. ``meta['name']`` (``FileMetadataResponse`` shape).
      3. ``meta['filename']`` (legacy / direct-from-Files endpoint).
      4. ``id`` as last-resort identifier.

    Changing this order would silently re-route what the MCP tool
    surfaces as the file name in filter matches and operator logs.
    """
    top_level = OwuFile(
        id="x",
        filename="top.md",
        meta={"name": "ignored.md"},
    )
    assert top_level.display_name == "top.md"

    meta_name = OwuFile(
        id="x",
        filename="",
        meta={"name": "from-meta.md"},
    )
    assert meta_name.display_name == "from-meta.md"

    meta_filename = OwuFile(
        id="x",
        filename="",
        meta={"filename": "legacy.md"},
    )
    assert meta_filename.display_name == "legacy.md"

    id_fallback = OwuFile(id="orphan-id", filename="", meta={})
    assert id_fallback.display_name == "orphan-id"


@pytest.mark.asyncio
async def test_get_file_content_envelope_shape(
    patched_settings: None,
) -> None:
    """Newer OWU wraps text in ``{"content": "..."}`` — strip the
    envelope and return the inner string."""
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(json_body={"content": "extracted text body"}),
    ):
        text = await OwuKnowledgeService().get_file_content("f1")
    assert text == "extracted text body"


@pytest.mark.asyncio
async def test_get_file_content_bare_body_shape(
    patched_settings: None,
) -> None:
    """Older OWU returns the bare extracted text as the response body
    — pass through unchanged."""
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(body=b"raw text - no JSON envelope"),
    ):
        text = await OwuKnowledgeService().get_file_content("f1")
    assert text == "raw text - no JSON envelope"


@pytest.mark.asyncio
async def test_401_raises_owu_knowledge_error_with_status(
    patched_settings: None,
) -> None:
    """A 401 from OWU must surface as :class:`OwuKnowledgeError` with
    the status code attached, not as an httpx-specific exception."""
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(status_code=401, json_body={"detail": "no"}),
    ):
        with pytest.raises(OwuKnowledgeError) as exc_info:
            await OwuKnowledgeService().list_collections()
    assert exc_info.value.status_code == 401
    assert "admin API key" in str(exc_info.value)


@pytest.mark.asyncio
async def test_404_raises_owu_knowledge_error_with_status(
    patched_settings: None,
) -> None:
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(status_code=404, json_body={}),
    ):
        with pytest.raises(OwuKnowledgeError) as exc_info:
            await OwuKnowledgeService().list_collections()
    assert exc_info.value.status_code == 404
    assert "Endpoint not found" in str(exc_info.value)


@pytest.mark.asyncio
async def test_transport_failure_raises_owu_knowledge_error(
    patched_settings: None,
) -> None:
    """A connect / DNS / timeout error must translate into the domain
    exception with a user-actionable message."""
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(raise_transport=True),
    ):
        with pytest.raises(
            OwuKnowledgeError,
            match="Open WebUI is unreachable",
        ) as exc_info:
            await OwuKnowledgeService().list_collections()
    assert exc_info.value.status_code is None


@pytest.mark.asyncio
async def test_list_prompts_parses_flat_list(
    patched_settings: None,
) -> None:
    """OWU's prompts list endpoint returns a flat JSON array of
    ``PromptModel`` — no pagination wrapper, unlike knowledge."""
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/prompts/"): {
            "json_body": [
                {
                    "id": "p1",
                    "command": "refactor",
                    "user_id": "u1",
                    "name": "Refactor helper",
                    "content": "Refactor the following code: {{code}}",
                    "is_active": True,
                    "updated_at": 1718000000,
                },
                {
                    "id": "p2",
                    "command": "summarise",
                    "user_id": "u1",
                    "name": "Summary",
                    "content": "Summarise: {{text}}",
                },
            ],
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes, capture=capture),
    ):
        result = await OwuKnowledgeService().list_prompts()

    assert len(result) == 2
    assert result[0].command == "refactor"
    assert result[0].is_active is True
    assert result[1].command == "summarise"
    assert result[1].is_active is True
    methods = [c["method"] for c in capture["calls"]]
    assert methods == ["GET"]


@pytest.mark.asyncio
async def test_list_prompts_empty_workspace_returns_empty_list(
    patched_settings: None,
) -> None:
    """A workspace with no prompts must round-trip as ``[]`` — never as
    an error. This is the common case for fresh installs."""
    routes = {("GET", "/api/v1/prompts/"): {"json_body": []}}
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        result = await OwuKnowledgeService().list_prompts()
    assert result == []


@pytest.mark.asyncio
async def test_list_prompts_rejects_non_list_shape(
    patched_settings: None,
) -> None:
    """If OWU returns a dict instead of a list, raise a typed error
    rather than a silent pass-through."""
    routes = {
        ("GET", "/api/v1/prompts/"): {
            "json_body": {"items": [], "total": 0},
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError, match="unexpected prompts list shape"):
            await OwuKnowledgeService().list_prompts()


@pytest.mark.asyncio
async def test_get_prompt_returns_detail_with_meta(
    patched_settings: None,
) -> None:
    routes = {
        ("GET", "/api/v1/prompts/id/p1"): {
            "json_body": {
                "id": "p1",
                "command": "refactor",
                "user_id": "u1",
                "name": "Refactor helper",
                "content": "Refactor: {{code}}",
                "data": {"variables": ["code"]},
                "meta": {"description": "Refactor any code block"},
                "tags": ["python", "code"],
                "is_active": True,
                "updated_at": 1718000000,
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        detail = await OwuKnowledgeService().get_prompt("p1")

    assert detail.id == "p1"
    assert detail.command == "refactor"
    assert detail.meta == {"description": "Refactor any code block"}
    assert detail.tags == ["python", "code"]


@pytest.mark.asyncio
async def test_get_prompt_null_response_raises_not_found(
    patched_settings: None,
) -> None:
    """OWU returns ``null`` (not 404) for unknown ids — translate to a
    typed error so the MCP handler can format a friendly message."""
    routes = {
        ("GET", "/api/v1/prompts/id/nope"): {"body": b"null"},
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError) as exc_info:
            await OwuKnowledgeService().get_prompt("nope")
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_get_prompt_rejects_empty_id(
    patched_settings: None,
) -> None:
    with pytest.raises(OwuKnowledgeError, match="must not be empty"):
        await OwuKnowledgeService().get_prompt("   ")


@pytest.mark.asyncio
async def test_list_tools_parses_metadata_only(
    patched_settings: None,
) -> None:
    """OWU's tool list defers ``content`` — DTOs must not require it,
    only :class:`OwuToolDetail` does."""
    routes = {
        ("GET", "/api/v1/tools/"): {
            "json_body": [
                {
                    "id": "t1",
                    "user_id": "u1",
                    "name": "Web fetcher",
                    "meta": {
                        "description": "Fetch a URL and return the body",
                        "manifest": {"author": "patrik"},
                    },
                    "updated_at": 1718000000,
                    "created_at": 1717000000,
                    "access_grants": [],
                },
                {
                    "id": "t2",
                    "user_id": "u1",
                    "name": "Translator",
                    "meta": {},
                    "updated_at": 1718000100,
                },
            ],
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        result = await OwuKnowledgeService().list_tools()

    assert len(result) == 2
    assert result[0].name == "Web fetcher"
    assert result[0].meta.description == "Fetch a URL and return the body"
    assert result[0].meta.manifest == {"author": "patrik"}
    assert result[1].meta.description is None


@pytest.mark.asyncio
async def test_list_tools_rejects_non_list_shape(
    patched_settings: None,
) -> None:
    routes = {("GET", "/api/v1/tools/"): {"json_body": {"items": []}}}
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError, match="unexpected tools list shape"):
            await OwuKnowledgeService().list_tools()


@pytest.mark.asyncio
async def test_get_tool_returns_detail_with_content(
    patched_settings: None,
) -> None:
    routes = {
        ("GET", "/api/v1/tools/id/t1"): {
            "json_body": {
                "id": "t1",
                "user_id": "u1",
                "name": "Web fetcher",
                "content": "def fetch(url: str) -> str:\n    return ''",
                "specs": [{"name": "fetch", "parameters": {"url": "str"}}],
                "meta": {"description": "Fetch a URL"},
                "updated_at": 1718000000,
                "created_at": 1717000000,
                "access_grants": [],
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        detail = await OwuKnowledgeService().get_tool("t1")

    assert detail.id == "t1"
    assert "def fetch" in detail.content
    assert len(detail.specs) == 1
    assert detail.specs[0]["name"] == "fetch"


@pytest.mark.asyncio
async def test_get_tool_null_response_raises_not_found(
    patched_settings: None,
) -> None:
    routes = {
        ("GET", "/api/v1/tools/id/nope"): {"body": b"null"},
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError) as exc_info:
            await OwuKnowledgeService().get_tool("nope")
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_list_skills_parses_metadata_only(
    patched_settings: None,
) -> None:
    """OWU's skill list may include ``content`` via ``extra='allow'``,
    but :class:`OwuSkill` ignores extras; we still defer body to detail."""
    routes = {
        ("GET", "/api/v1/skills/"): {
            "json_body": [
                {
                    "id": "s1",
                    "user_id": "u1",
                    "name": "Debug Maven tests",
                    "description": "Diagnose and fix Maven test failures",
                    "meta": {"tags": ["testing", "maven"]},
                    "is_active": True,
                    "updated_at": 1718000000,
                    "created_at": 1717000000,
                    "access_grants": [],
                    "content": "ignored-on-list",
                },
                {
                    "id": "s2",
                    "user_id": "u1",
                    "name": "Slovak QA reviewer",
                    "meta": {},
                    "is_active": False,
                    "updated_at": 1718000100,
                },
            ],
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        result = await OwuKnowledgeService().list_skills()

    assert len(result) == 2
    assert result[0].name == "Debug Maven tests"
    assert result[0].description == "Diagnose and fix Maven test failures"
    assert result[0].meta.tags == ["testing", "maven"]
    assert result[0].is_active is True
    assert result[1].description is None
    assert result[1].meta.tags == []
    assert result[1].is_active is False


@pytest.mark.asyncio
async def test_list_skills_rejects_non_list_shape(
    patched_settings: None,
) -> None:
    routes = {("GET", "/api/v1/skills/"): {"json_body": {"items": []}}}
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError, match="unexpected skills list shape"):
            await OwuKnowledgeService().list_skills()


@pytest.mark.asyncio
async def test_get_skill_returns_detail_with_content(
    patched_settings: None,
) -> None:
    routes = {
        ("GET", "/api/v1/skills/id/s1"): {
            "json_body": {
                "id": "s1",
                "user_id": "u1",
                "name": "Debug Maven tests",
                "description": "Diagnose Maven failures",
                "content": "# Skill body\n\n1. Run mvn clean compile\n",
                "meta": {"tags": ["testing"]},
                "is_active": True,
                "updated_at": 1718000000,
                "created_at": 1717000000,
                "access_grants": [],
                "write_access": False,
            },
        },
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        detail = await OwuKnowledgeService().get_skill("s1")

    assert detail.id == "s1"
    assert "Skill body" in detail.content
    assert detail.meta.tags == ["testing"]
    assert detail.is_active is True


@pytest.mark.asyncio
async def test_get_skill_null_response_raises_not_found(
    patched_settings: None,
) -> None:
    routes = {
        ("GET", "/api/v1/skills/id/nope"): {"body": b"null"},
    }
    with patch(
        "httpx.AsyncClient",
        _stub_async_client(routes=routes),
    ):
        with pytest.raises(OwuKnowledgeError) as exc_info:
            await OwuKnowledgeService().get_skill("nope")
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_get_skill_rejects_empty_id() -> None:
    with pytest.raises(OwuKnowledgeError, match="must not be empty"):
        await OwuKnowledgeService().get_skill("   ")


@pytest.mark.asyncio
async def test_service_is_iowuknowledgeservice_compliant() -> None:
    """Ensure the concrete class satisfies the abstract methods so
    DI in :mod:`mcp_service` keeps working when callers type-check.

    Also asserts the surface stays **read-only** — any write method
    that resurrects on the interface would be a regression of the
    architectural decision that OWU is the single source of truth and
    writes happen exclusively in the OWU UI.
    """
    from src.common.api.owu import (
        OwuPrompt,
        OwuPromptDetail,
        OwuSkill,
        OwuSkillDetail,
        OwuTool,
        OwuToolDetail,
    )
    from src.interfaces.owu.i_owu_knowledge_service import IOwuKnowledgeService

    assert issubclass(OwuKnowledgeService, IOwuKnowledgeService)
    iface_methods = {name for name in dir(IOwuKnowledgeService) if not name.startswith("_")}
    forbidden = {
        "get_or_create_collection",
        "upload_file_to_collection",
        "create_prompt",
        "update_prompt",
        "delete_prompt",
        "create_tool",
        "update_tool",
        "delete_tool",
        "create_skill",
        "update_skill",
        "delete_skill",
    }
    assert iface_methods.isdisjoint(forbidden), (
        "Write methods resurrected on IOwuKnowledgeService — OWU is the "
        "single source of truth, the MCP bridge must stay read-only."
    )

    svc: IOwuKnowledgeService = OwuKnowledgeService()
    prompt = OwuPrompt(
        id="p1",
        command="x",
        name="X",
        content="...",
    )
    tool_meta = OwuTool(
        id="t1",
        name="X",
        updated_at=1,
    )
    skill_meta = OwuSkill(
        id="s1",
        name="X",
        updated_at=1,
    )
    with (
        patch.object(svc, "list_collections", AsyncMock(return_value=[])),
        patch.object(svc, "get_collection", AsyncMock(side_effect=OwuKnowledgeError("x"))),
        patch.object(svc, "get_file_content", AsyncMock(return_value="")),
        patch.object(svc, "list_prompts", AsyncMock(return_value=[prompt])),
        patch.object(
            svc,
            "get_prompt",
            AsyncMock(
                return_value=OwuPromptDetail(
                    id="p1",
                    command="x",
                    name="X",
                    content="...",
                )
            ),
        ),
        patch.object(svc, "list_tools", AsyncMock(return_value=[tool_meta])),
        patch.object(
            svc,
            "get_tool",
            AsyncMock(
                return_value=OwuToolDetail(
                    id="t1",
                    name="X",
                    updated_at=1,
                    content="pass",
                )
            ),
        ),
        patch.object(svc, "list_skills", AsyncMock(return_value=[skill_meta])),
        patch.object(
            svc,
            "get_skill",
            AsyncMock(
                return_value=OwuSkillDetail(
                    id="s1",
                    name="X",
                    updated_at=1,
                    content="body",
                )
            ),
        ),
    ):
        assert await svc.list_collections() == []
        with pytest.raises(OwuKnowledgeError):
            await svc.get_collection("c1")
        assert await svc.get_file_content("f1") == ""
        assert (await svc.list_prompts())[0].command == "x"
        assert (await svc.get_prompt("p1")).command == "x"
        assert (await svc.list_tools())[0].id == "t1"
        assert (await svc.get_tool("t1")).content == "pass"
        assert (await svc.list_skills())[0].id == "s1"
        assert (await svc.get_skill("s1")).content == "body"
