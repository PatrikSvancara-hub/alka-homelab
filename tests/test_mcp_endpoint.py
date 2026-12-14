"""End-to-end coverage for the ``/mcp`` JSON-RPC endpoint.

The HTTP route, the MCP service, and the ``mcp_summaries`` repository
are wired together against the in-memory SQLite test fixture so a
single failing assertion narrows the problem to the right layer.

Pinned behaviours:

  * **Auth gate** — Bearer ``CLI_API_KEY`` required, anonymous and
    wrong-token requests return 401.
  * **Protocol shape** — ``initialize`` advertises the tools
    capability; ``tools/list`` returns the four tool descriptors;
    ``tools/call`` returns content blocks (success and error).
  * **Persistence** — saving + loading + deleting round-trip
    through Postgres-compatible SQL on the SQLite fixture.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient, Response

from src.common.enums.mcp.tool_name import McpToolName
from src.core.search_time_range import SearchTimeRange
from tests.conftest import AUTH_HEADERS

MCP_URL = "/api/v1/mcp"
MCP_SEARCH_URL = "/api/v1/mcp/search"


def _envelope(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": method,
        "params": params or {},
    }


def _owu_only_init(fake):
    """__init__ stub — injects a fake OWU bridge."""

    def _init(self, owu_knowledge_service=None):
        self._owu = fake

    return _init


def _sse_payload(resp: Response) -> dict[str, Any]:
    """Decode a single ``data: <json>\\n\\n`` SSE event from a response.

    The MCP Streamable HTTP transport sends each
    JSON-RPC reply as one SSE ``data`` event. Tests parse the event
    here so individual assertions stay focused on the JSON payload.
    """
    body = resp.text
    assert body.startswith("data: "), f"expected SSE 'data:' prefix, got {body[:80]!r}"
    line, _, _ = body.partition("\n\n")
    return json.loads(line[len("data: ") :])


@pytest.mark.asyncio
async def test_mcp_requires_auth(client: AsyncClient) -> None:
    resp = await client.post(MCP_URL, json=_envelope("initialize"))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_mcp_rejects_wrong_token(client: AsyncClient) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope("initialize"),
        headers={"Authorization": "Bearer wrong-key"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_initialize_advertises_tools(client: AsyncClient) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope("initialize"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = _sse_payload(resp)
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == 1
    result = body["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"].get("tools") is not None
    assert result["serverInfo"]["name"] == "alka-homelab-mcp"


@pytest.mark.asyncio
async def test_initialize_returns_mcp_session_id_header(
    client: AsyncClient,
) -> None:
    """MCP spec §3.5 — server returns ``Mcp-Session-Id`` on initialize;
    the SDK echoes it on subsequent requests. Without this header the
    OpenCode round-trip falls back to ``X-Session-Id`` / args, which
    is exactly the regression that produced ``session_id='default'``
    rows in ``cli_session_*`` before the fix."""
    resp = await client.post(
        MCP_URL,
        json=_envelope("initialize"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    session_id = resp.headers.get("Mcp-Session-Id")
    assert session_id, "initialize MUST emit an Mcp-Session-Id header"
    assert session_id.startswith("ses_"), session_id
    assert len(session_id) == len("ses_") + 24, session_id


@pytest.mark.asyncio
async def test_non_initialize_response_omits_mcp_session_id_header(
    client: AsyncClient,
) -> None:
    """Only ``initialize`` carries the header (per spec). Echoing it on
    every response would mislead transport-level caches into treating
    distinct tool calls as the same request."""
    resp = await client.post(
        MCP_URL,
        json=_envelope("tools/list"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.headers.get("Mcp-Session-Id") is None


@pytest.mark.asyncio
async def test_request_without_id_is_rejected_as_invalid_request(
    client: AsyncClient,
) -> None:
    """Per JSON-RPC 2.0 + MCP spec, requests MUST carry a non-null id.
    Anything else gets a -32600 protocol error so misbehaving clients
    learn about it."""
    resp = await client.post(
        MCP_URL,
        json={"jsonrpc": "2.0", "method": "tools/list", "params": {}},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = _sse_payload(resp)
    assert body["error"]["code"] == -32600


@pytest.mark.asyncio
async def test_tools_have_title_for_ui_display(
    client: AsyncClient,
) -> None:
    """Spec recommends ``title`` for human-friendly tool labels in UI."""
    resp = await client.post(
        MCP_URL,
        json=_envelope("tools/list"),
        headers=AUTH_HEADERS,
    )
    for tool in _sse_payload(resp)["result"]["tools"]:
        assert tool.get("title"), f"tool {tool['name']} is missing the 'title' field"


@pytest.mark.asyncio
async def test_tools_list_returns_catalogue(client: AsyncClient) -> None:
    """``/api/v1/mcp`` (mcp.alka) — the 15 non-search tools.

    ``web_search`` uses its own MCP server
    (``mcp.alka-search`` at ``/api/v1/mcp/search``) — see
    ``test_search_endpoint_tools_list_returns_only_web_search`` below.
    """
    resp = await client.post(
        MCP_URL,
        json=_envelope("tools/list"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    tools = _sse_payload(resp)["result"]["tools"]
    names = {t["name"] for t in tools}
    expected = set(McpToolName) - {McpToolName.WEB_SEARCH}
    assert expected <= names
    assert McpToolName.WEB_SEARCH not in names
    assert "alka_search_rag" not in names
    forbidden = {
        "owu_create_prompt",
        "owu_update_prompt",
        "owu_delete_prompt",
        "owu_create_tool",
        "owu_update_tool",
        "owu_delete_tool",
        "owu_create_skill",
        "owu_update_skill",
        "owu_delete_skill",
        "owu_create_collection",
        "owu_delete_collection",
        "owu_upload_file",
    }
    assert names.isdisjoint(forbidden), (
        "Write tool resurrected in MCP catalogue — OWU is the single "
        "source of truth, the bridge must stay read-only."
    )
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"]
        assert tool["inputSchema"]["type"] == "object"


@pytest.mark.asyncio
async def test_search_endpoint_tools_list_returns_only_web_search(
    client: AsyncClient,
) -> None:
    """``/api/v1/mcp/search`` (mcp.alka-search) — exactly one tool."""
    resp = await client.post(
        MCP_SEARCH_URL,
        json=_envelope("tools/list"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    tools = _sse_payload(resp)["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == {McpToolName.WEB_SEARCH}


@pytest.mark.asyncio
async def test_search_endpoint_requires_auth(client: AsyncClient) -> None:
    resp = await client.post(MCP_SEARCH_URL, json=_envelope("initialize"))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_unknown_method_returns_jsonrpc_error(
    client: AsyncClient,
) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope("methods/does/not/exist"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = _sse_payload(resp)
    assert body["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_notification_returns_202(client: AsyncClient) -> None:
    """``notifications/initialized`` has no ``id`` per JSON-RPC spec —
    the server replies with HTTP 202 Accepted (no body) per MCP
    Streamable HTTP specification."""
    resp = await client.post(
        MCP_URL,
        json={
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        },
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 202
    assert resp.content == b""


@pytest.mark.asyncio
async def test_response_uses_sse_content_type(
    client: AsyncClient,
) -> None:
    """OpenCode 1.17.x requires ``text/event-stream`` per MCP
    Streamable HTTP transport. Returning ``application/json`` would
    raise "Invalid content type, expected text/event-stream" on the
    client side."""
    resp = await client.post(
        MCP_URL,
        json=_envelope("initialize"),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.text.startswith("data: ")
    assert resp.text.endswith("\n\n")


@pytest.mark.asyncio
async def test_owu_read_knowledge_returns_file_contents(
    client: AsyncClient,
) -> None:
    """Happy path — model asks the tool to read a collection by name,
    OWU bridge returns two files, server formats them into a single
    text payload with collection header and per-file boundaries."""
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    collections = [
        OwuCollection(id="c1", name="Product Docs", description="Specs"),
        OwuCollection(id="c2", name="Other"),
    ]
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Product Docs",
        files=[
            OwuFile(id="f1", filename="CEPS-QA-spec.pdf"),
            OwuFile(id="f2", filename="qa-checklist.md"),
        ],
    )
    file_payloads = {
        "f1": "CEPS QA covers unit + integration + performance scenarios.",
        "f2": "Acceptance criteria: pass rate >= 95%.",
    }

    fake = AsyncMock()
    fake.list_collections = AsyncMock(return_value=collections)
    fake.get_collection = AsyncMock(return_value=detail)
    fake.get_file_content = AsyncMock(
        side_effect=lambda fid: file_payloads[fid],
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {
                        "collection_name": "Product Docs",
                        "file_filter": "ceps",
                    },
                },
            ),
            headers=AUTH_HEADERS,
        )

    assert resp.status_code == 200
    result = _sse_payload(resp)["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "Collection: Product Docs" in text
    assert "1 matched" in text
    assert "CEPS-QA-spec.pdf" in text
    assert "CEPS QA covers unit + integration" in text
    fake.list_collections.assert_awaited_once()
    fake.get_collection.assert_awaited_once_with("c1")
    fake.get_file_content.assert_awaited_with("f1")


@pytest.mark.asyncio
async def test_owu_read_knowledge_uses_inline_content_fast_path(
    client: AsyncClient,
) -> None:
    """OWU 0.9.x flow — when ``get_collection`` populates
    ``OwuFile.content`` from the listing endpoint, the MCP tool must
    consume that inline value directly and skip the per-file
    ``get_file_content`` hop.

    Saves N HTTP round-trips per read (one per file in the listing) and
    is also the only path that surfaces content at all on 0.9.x — there
    the legacy ``/api/v1/files/{file_id}/data/content`` endpoint may
    return the raw blob unparsed, so falling through to it for files
    that already have ``data.content`` would defeat the purpose of the
    listing-side extraction OWU already did.
    """
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    collections = [OwuCollection(id="c1", name="Support Notes")]
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Support Notes",
        files=[
            OwuFile(
                id="f1",
                filename="README.md",
                content="Inline plaintext from OWU 0.9.x listing.",
            ),
            OwuFile(
                id="f2",
                filename="AUDIT.md",
                content="Audit notes inline.",
            ),
        ],
    )

    fake = AsyncMock()
    fake.list_collections = AsyncMock(return_value=collections)
    fake.get_collection = AsyncMock(return_value=detail)
    fake.get_file_content = AsyncMock(
        side_effect=AssertionError(
            "get_file_content must NOT be called when file.content is populated",
        ),
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Support Notes"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    assert resp.status_code == 200
    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "Inline plaintext from OWU 0.9.x listing." in text
    assert "Audit notes inline." in text
    fake.get_file_content.assert_not_awaited()


@pytest.mark.asyncio
async def test_owu_read_knowledge_falls_back_when_content_missing(
    client: AsyncClient,
) -> None:
    """Mixed case — some files came back with inline ``content`` from
    the listing endpoint, others did not (older OWU, extraction still
    pending, or listing-endpoint failure). The tool must use the
    inline content where available and fall back to
    ``get_file_content`` for the rest, never crashing the read."""
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    collections = [OwuCollection(id="c1", name="Mixed")]
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Mixed",
        files=[
            OwuFile(id="f-inline", filename="a.md", content="inline body"),
            OwuFile(id="f-fetch", filename="b.md", content=None),
        ],
    )

    fake = AsyncMock()
    fake.list_collections = AsyncMock(return_value=collections)
    fake.get_collection = AsyncMock(return_value=detail)
    fake.get_file_content = AsyncMock(return_value="fetched body")

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Mixed"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    assert resp.status_code == 200
    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "inline body" in text
    assert "fetched body" in text
    fake.get_file_content.assert_awaited_once_with("f-fetch")


@pytest.mark.asyncio
async def test_owu_read_knowledge_default_cap_passes_through_large_file(
    client: AsyncClient,
) -> None:
    """The per-file character cap was raised from 8 000 to
    100 000 after a 248 753-char Markdown file came back truncated to
    3.2 % of its body. Files under the new default ride through whole
    with no truncation notice."""
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    big_body = "X" * 50_000
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Specs",
        files=[OwuFile(id="f1", filename="big.md", content=big_body)],
    )

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        return_value=[OwuCollection(id="c1", name="Specs")],
    )
    fake.get_collection = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Specs"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert big_body in text, "default cap must pass a 50K-char body whole"
    assert "truncated" not in text, "no truncation notice at this size"


@pytest.mark.asyncio
async def test_owu_read_knowledge_truncates_with_actionable_notice(
    client: AsyncClient,
) -> None:
    """When a file exceeds the per-file cap the response carries a
    notice that names the actual length AND points the model at the
    ``max_chars_per_file`` knob — so the next call can either ask for
    more or skip to the next file knowing this one was truncated."""
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    monster = "B" * 298_753
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Docs",
        files=[OwuFile(id="f1", filename="monster.md", content=monster)],
    )

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        return_value=[OwuCollection(id="c1", name="Docs")],
    )
    fake.get_collection = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Docs"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "298753" in text
    assert "max_chars_per_file" in text
    body_section = text.split("monster.md")[1]
    assert body_section.count("B") == 150_000


@pytest.mark.asyncio
async def test_owu_read_knowledge_respects_max_chars_per_file_arg(
    client: AsyncClient,
) -> None:
    """Agent can override the cap per call. Server clamps the request
    to the hard ceiling so a runaway value (``999_999_999``) cannot
    blow out the model's context budget."""
    from src.common.api.owu import OwuCollection, OwuFile, OwuKnowledgeDetail
    from src.services.api import mcp_service as mcp_module

    body = "C" * 600_000
    detail = OwuKnowledgeDetail(
        id="c1",
        name="Specs",
        files=[OwuFile(id="f1", filename="huge.md", content=body)],
    )

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        return_value=[OwuCollection(id="c1", name="Specs")],
    )
    fake.get_collection = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {
                        "collection_name": "Specs",
                        "max_chars_per_file": 999_999_999,
                    },
                },
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    body_section = text.split("huge.md")[1]
    assert body_section.count("C") == 500_000
    assert "600000" in text


@pytest.mark.asyncio
async def test_owu_read_knowledge_collection_not_found(
    client: AsyncClient,
) -> None:
    """When the user asks for a collection that doesn't exist, the
    response must list available names so the model can self-correct."""
    from src.common.api.owu import OwuCollection
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        return_value=[
            OwuCollection(id="c1", name="Product Docs"),
            OwuCollection(id="c2", name="Internal Wiki"),
        ],
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Nonexistent"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    text = body["content"][0]["text"]
    assert "Nonexistent" in text
    assert "Product Docs" in text
    assert "Internal Wiki" in text


@pytest.mark.asyncio
async def test_owu_read_knowledge_propagates_config_error(
    client: AsyncClient,
) -> None:
    """When the OWU bridge can't resolve an admin API key (empty
    api_key table, DB unreachable, …) the service raises
    :class:`OwuKnowledgeError` — the tool must surface that text
    rather than a generic server error."""
    from src.services.api import mcp_service as mcp_module
    from src.services.owu.owu_knowledge_service import OwuKnowledgeError

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        side_effect=OwuKnowledgeError(
            "No admin API key found in OWU's api_key table. "
            "Generate one in OWU UI → Settings → Account → API Keys.",
        ),
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_read_knowledge",
                    "arguments": {"collection_name": "Anything"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "No admin API key" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_read_knowledge_rejects_missing_collection_name(
    client: AsyncClient,
) -> None:
    """Argument validation runs before any OWU call — empty name fails fast."""
    resp = await client.post(
        MCP_URL,
        json=_envelope(
            "tools/call",
            {
                "name": "owu_read_knowledge",
                "arguments": {"collection_name": "   "},
            },
        ),
        headers=AUTH_HEADERS,
    )
    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "collection_name" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_list_collections_returns_catalogue(
    client: AsyncClient,
) -> None:
    """Happy path — bridge returns 2 collections, response formats them
    as ``- <name> — <description> [id=<id>]`` lines."""
    from src.common.api.owu import OwuCollection
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_collections = AsyncMock(
        return_value=[
            OwuCollection(id="c1", name="Product Docs", description="Specs"),
            OwuCollection(id="c2", name="Support Notes"),
        ]
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_list_collections",
                    "arguments": {},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    text = body["content"][0]["text"]
    assert "Knowledge collections (2)" in text
    assert "Product Docs" in text
    assert "Specs" in text
    assert "[id=c1]" in text
    assert "Support Notes" in text


@pytest.mark.asyncio
async def test_owu_list_collections_empty_workspace_friendly_message(
    client: AsyncClient,
) -> None:
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_collections = AsyncMock(return_value=[])

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_list_collections",
                    "arguments": {},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    assert "No knowledge collections" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_list_prompts_renders_each_template(
    client: AsyncClient,
) -> None:
    """Each prompt prints ``/<command> — <name> [id=<id>]`` — metadata
    only, no body (same pattern as ``owu_list_tools``/``owu_list_skills``;
    fetch the body via ``owu_get_prompt``)."""
    from src.common.api.owu import OwuPrompt
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_prompts = AsyncMock(
        return_value=[
            OwuPrompt(
                id="p1",
                command="refactor",
                name="Refactor",
                content="Refactor the following: {{code}}",
            ),
            OwuPrompt(
                id="p2",
                command="summary",
                name="Summary",
                content="Summarise: {{text}}",
                is_active=False,
            ),
        ]
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {"name": "owu_list_prompts", "arguments": {}},
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    text = body["content"][0]["text"]
    assert "Prompt templates (2)" in text
    assert "/refactor — Refactor" in text
    assert "[id=p1]" in text
    assert "/summary — Summary (inactive)" in text
    assert "Refactor the following:" not in text


@pytest.mark.asyncio
async def test_owu_list_prompts_empty_workspace_hints_at_ui(
    client: AsyncClient,
) -> None:
    """CLI never writes; empty-workspace text must steer the user to the OWU UI."""
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_prompts = AsyncMock(return_value=[])

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {"name": "owu_list_prompts", "arguments": {}},
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "Workspace → Prompts" in text
    assert "CLI does" in text


@pytest.mark.asyncio
async def test_owu_get_prompt_renders_full_detail(
    client: AsyncClient,
) -> None:
    from src.common.api.owu import OwuPromptDetail
    from src.services.api import mcp_service as mcp_module

    detail = OwuPromptDetail(
        id="p1",
        command="refactor",
        name="Refactor helper",
        content="Refactor: {{code}}",
        data={"variables": ["code"]},
        meta={"description": "Refactor any code block"},
        tags=["python"],
        is_active=True,
    )

    fake = AsyncMock()
    fake.get_prompt = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_prompt",
                    "arguments": {"prompt_id": "p1"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    text = body["content"][0]["text"]
    assert "Prompt: /refactor — Refactor helper (active)" in text
    assert "Description: Refactor any code block" in text
    assert "Tags: python" in text
    assert '"variables"' in text and '"code"' in text
    assert "Refactor: {{code}}" in text
    fake.get_prompt.assert_awaited_once_with("p1")


@pytest.mark.asyncio
async def test_owu_get_prompt_rejects_empty_id(
    client: AsyncClient,
) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope(
            "tools/call",
            {
                "name": "owu_get_prompt",
                "arguments": {"prompt_id": "   "},
            },
        ),
        headers=AUTH_HEADERS,
    )
    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "prompt_id" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_list_tools_renders_metadata_only(
    client: AsyncClient,
) -> None:
    """List endpoint shows metadata + steering hint toward get_tool."""
    from src.common.api.owu import OwuTool, OwuToolMeta
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_tools = AsyncMock(
        return_value=[
            OwuTool(
                id="t1",
                name="Web fetcher",
                meta=OwuToolMeta(description="Fetch a URL"),
                updated_at=1718000000,
            ),
            OwuTool(
                id="t2",
                name="Translator",
                meta=OwuToolMeta(),
                updated_at=1718000100,
            ),
        ]
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {"name": "owu_list_tools", "arguments": {}},
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "Tools (2)" in text
    assert "Web fetcher — Fetch a URL" in text
    assert "[id=t1]" in text
    assert "Translator [id=t2]" in text
    assert "owu_get_tool" in text


@pytest.mark.asyncio
async def test_owu_get_tool_returns_source_and_specs(
    client: AsyncClient,
) -> None:
    from src.common.api.owu import OwuToolDetail, OwuToolMeta
    from src.services.api import mcp_service as mcp_module

    detail = OwuToolDetail(
        id="t1",
        name="Web fetcher",
        meta=OwuToolMeta(description="Fetch a URL and return body"),
        updated_at=1718000000,
        content="def fetch(url: str) -> str:\n    return ''",
        specs=[{"name": "fetch", "parameters": {"url": "str"}}],
    )

    fake = AsyncMock()
    fake.get_tool = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_tool",
                    "arguments": {"tool_id": "t1"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    text = body["content"][0]["text"]
    assert "Tool: Web fetcher [id=t1]" in text
    assert "Description: Fetch a URL and return body" in text
    assert '"name": "fetch"' in text
    assert "def fetch(url: str)" in text
    fake.get_tool.assert_awaited_once_with("t1")


@pytest.mark.asyncio
async def test_owu_get_tool_rejects_empty_id(client: AsyncClient) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope(
            "tools/call",
            {
                "name": "owu_get_tool",
                "arguments": {"tool_id": ""},
            },
        ),
        headers=AUTH_HEADERS,
    )
    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "tool_id" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_list_skills_renders_metadata_only(
    client: AsyncClient,
) -> None:
    """List endpoint shows metadata + tags + inactive flag + steering
    hint toward get_skill."""
    from src.common.api.owu import OwuSkill, OwuSkillMeta
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_skills = AsyncMock(
        return_value=[
            OwuSkill(
                id="s1",
                name="Debug Maven",
                description="Diagnose Maven failures",
                meta=OwuSkillMeta(tags=["testing", "maven"]),
                is_active=True,
                updated_at=1718000000,
            ),
            OwuSkill(
                id="s2",
                name="Disabled skill",
                meta=OwuSkillMeta(),
                is_active=False,
                updated_at=1718000100,
            ),
        ]
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {"name": "owu_list_skills", "arguments": {}},
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "Skills (2)" in text
    assert "Debug Maven — Diagnose Maven failures" in text
    assert "[tags: testing, maven]" in text
    assert "[id=s1]" in text
    assert "[inactive]" in text
    assert "[id=s2]" in text
    assert "owu_get_skill" in text


@pytest.mark.asyncio
async def test_owu_list_skills_empty_workspace(client: AsyncClient) -> None:
    from src.services.api import mcp_service as mcp_module

    fake = AsyncMock()
    fake.list_skills = AsyncMock(return_value=[])

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {"name": "owu_list_skills", "arguments": {}},
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "No skills in this OWU workspace yet" in text
    assert "Workspace → Skills" in text


@pytest.mark.asyncio
async def test_owu_get_skill_returns_content_and_metadata(
    client: AsyncClient,
) -> None:
    from src.common.api.owu import OwuSkillDetail, OwuSkillMeta
    from src.services.api import mcp_service as mcp_module

    detail = OwuSkillDetail(
        id="s1",
        name="Debug Maven",
        description="Diagnose Maven failures",
        meta=OwuSkillMeta(tags=["testing"]),
        is_active=True,
        updated_at=1718000000,
        content="# Skill body\n\n1. Run mvn clean compile\n",
    )

    fake = AsyncMock()
    fake.get_skill = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_skill",
                    "arguments": {"skill_id": "s1"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is False
    text = body["content"][0]["text"]
    assert "Skill: Debug Maven [id=s1]" in text
    assert "Description: Diagnose Maven failures" in text
    assert "Tags: testing" in text
    assert "Skill body" in text
    assert "mvn clean compile" in text
    fake.get_skill.assert_awaited_once_with("s1")


@pytest.mark.asyncio
async def test_owu_get_skill_marks_inactive(client: AsyncClient) -> None:
    from src.common.api.owu import OwuSkillDetail, OwuSkillMeta
    from src.services.api import mcp_service as mcp_module

    detail = OwuSkillDetail(
        id="s1",
        name="X",
        meta=OwuSkillMeta(),
        is_active=False,
        updated_at=1,
        content="body",
    )
    fake = AsyncMock()
    fake.get_skill = AsyncMock(return_value=detail)

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_skill",
                    "arguments": {"skill_id": "s1"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    text = _sse_payload(resp)["result"]["content"][0]["text"]
    assert "Status: inactive" in text


@pytest.mark.asyncio
async def test_owu_get_skill_rejects_empty_id(client: AsyncClient) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope(
            "tools/call",
            {
                "name": "owu_get_skill",
                "arguments": {"skill_id": "   "},
            },
        ),
        headers=AUTH_HEADERS,
    )
    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "skill_id" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_get_skill_propagates_not_found(client: AsyncClient) -> None:
    from src.services.api import mcp_service as mcp_module
    from src.services.owu.owu_knowledge_service import OwuKnowledgeError

    fake = AsyncMock()
    fake.get_skill = AsyncMock(
        side_effect=OwuKnowledgeError(
            "Skill 'nope' not found in Open WebUI.",
            status_code=404,
        ),
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_skill",
                    "arguments": {"skill_id": "nope"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "not found" in body["content"][0]["text"]


@pytest.mark.asyncio
async def test_owu_tools_propagate_not_found_as_error(
    client: AsyncClient,
) -> None:
    """When OwuKnowledgeError raises 404 the MCP layer surfaces it as
    isError=True content — no raw 500."""
    from src.services.api import mcp_service as mcp_module
    from src.services.owu.owu_knowledge_service import OwuKnowledgeError

    fake = AsyncMock()
    fake.get_prompt = AsyncMock(
        side_effect=OwuKnowledgeError(
            "Prompt 'nope' not found in Open WebUI.",
            status_code=404,
        ),
    )

    with patch.object(
        mcp_module.McpService,
        "__init__",
        _owu_only_init(fake),
    ):
        resp = await client.post(
            MCP_URL,
            json=_envelope(
                "tools/call",
                {
                    "name": "owu_get_prompt",
                    "arguments": {"prompt_id": "nope"},
                },
            ),
            headers=AUTH_HEADERS,
        )

    body = _sse_payload(resp)["result"]
    assert body["isError"] is True
    assert "not found" in body["content"][0]["text"]


def _web_search_env(fake_searxng):
    """Context patching McpWebSearchService.__init__ to inject a fake proxy."""
    from src.services.api import mcp_web_search_service as mcp_search_module

    def _init(self, searxng_proxy_service=None):
        self._searxng = fake_searxng

    return patch.object(mcp_search_module.McpWebSearchService, "__init__", _init)


def _searxng_results(n: int = 3) -> dict:
    return {
        "results": [
            {
                "title": f"Result {i}",
                "url": f"https://example.org/{i}",
                "content": f"snippet body {i}",
            }
            for i in range(n)
        ],
    }


async def _call_web_search(client: AsyncClient, arguments: dict) -> dict:
    resp = await client.post(
        MCP_SEARCH_URL,
        json=_envelope(
            "tools/call",
            {"name": McpToolName.WEB_SEARCH, "arguments": arguments},
        ),
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    return _sse_payload(resp)["result"]


@pytest.mark.asyncio
async def test_web_search_returns_filtered_results(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch(
            "src.utils.web_snippet_filter.filter_web_snippets",
            new=AsyncMock(return_value="[1] Filtered\n    URL: https://example.org/0"),
        ),
    ):
        result = await _call_web_search(client, {"query": "temurin latest"})

    assert result["isError"] is False
    assert "Filtered" in result["content"][0]["text"]
    fake.proxy_search.assert_awaited_once()


@pytest.mark.asyncio
async def test_web_search_raw_when_filter_disabled(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())
    filter_mock = AsyncMock()

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=filter_mock),
    ):
        result = await _call_web_search(
            client,
            {"query": "temurin latest", "filter": False},
        )

    text = result["content"][0]["text"]
    assert result["isError"] is False
    assert "https://example.org/0" in text
    assert "Result 1" in text
    filter_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_search_filter_none_falls_back_to_raw(client: AsyncClient) -> None:
    """Filter returning None (irrelevant / timeout) must not hide results."""
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch(
            "src.utils.web_snippet_filter.filter_web_snippets",
            new=AsyncMock(return_value=None),
        ),
    ):
        result = await _call_web_search(client, {"query": "temurin latest"})

    assert result["isError"] is False
    assert "https://example.org/0" in result["content"][0]["text"]


@pytest.mark.asyncio
async def test_web_search_normalizes_unknown_category(client: AsyncClient) -> None:
    """Invented categories (e.g. 'shopping') must not fail the call."""
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch(
            "src.utils.web_snippet_filter.filter_web_snippets",
            new=AsyncMock(return_value="[1] Filtered\n    URL: https://example.org/0"),
        ),
    ):
        result = await _call_web_search(
            client,
            {"query": "DGX Spark predaj SK", "categories": "general,news,shopping"},
        )

    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "Filtered" in text
    assert "shopping" in text
    sent = fake.proxy_search.await_args.args[0]
    assert sent.categories == "general,news,it"


@pytest.mark.asyncio
async def test_web_search_empty_results_friendly_message(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value={"results": []})

    with _web_search_env(fake):
        result = await _call_web_search(client, {"query": "xyzzy nothing"})

    assert result["isError"] is False
    assert "No web results" in result["content"][0]["text"]


@pytest.mark.asyncio
async def test_web_search_engine_failure_is_nonfatal(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(side_effect=RuntimeError("connect refused"))

    with _web_search_env(fake):
        result = await _call_web_search(client, {"query": "temurin"})

    assert result["isError"] is True
    assert "unreachable" in result["content"][0]["text"]


@pytest.mark.asyncio
async def test_web_search_requires_query(client: AsyncClient) -> None:
    fake = AsyncMock()

    with _web_search_env(fake):
        result = await _call_web_search(client, {"query": "  "})

    assert result["isError"] is True
    fake.proxy_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_search_unknown_category_falls_back_to_general(client: AsyncClient) -> None:
    """Invented categories no longer fail the call — they degrade to 'general'."""
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch(
            "src.utils.web_snippet_filter.filter_web_snippets",
            new=AsyncMock(return_value="[1] Filtered\n    URL: https://example.org/0"),
        ),
    ):
        result = await _call_web_search(
            client,
            {"query": "x", "categories": "bogus_category"},
        )

    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "bogus_category" in text
    params = fake.proxy_search.await_args.args[0]
    assert params.categories == "general"


@pytest.mark.asyncio
async def test_web_search_forwards_time_range(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=AsyncMock(return_value=None)),
    ):
        result = await _call_web_search(
            client,
            {"query": "node latest", "time_range": "week"},
        )

    assert result["isError"] is False
    params = fake.proxy_search.await_args.args[0]
    assert params.time_range == SearchTimeRange.WEEK


@pytest.mark.asyncio
async def test_web_search_invalid_time_range_is_clean_error(client: AsyncClient) -> None:
    fake = AsyncMock()

    with _web_search_env(fake):
        result = await _call_web_search(
            client,
            {"query": "x", "time_range": "fortnight"},
        )

    assert result["isError"] is True
    assert "time_range" in result["content"][0]["text"]
    fake.proxy_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_search_rate_limit_per_identity(client: AsyncClient, monkeypatch) -> None:
    from src.core.config import settings as core_settings

    monkeypatch.setattr(core_settings, "mcp_web_search_rate_limit_per_min", 2)
    from src.utils.web_search_rate import reset_rate_state

    reset_rate_state()

    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=AsyncMock(return_value=None)),
    ):
        first = await _call_web_search(client, {"query": "q1"})
        second = await _call_web_search(client, {"query": "q2"})
        third = await _call_web_search(client, {"query": "q3"})

    assert first["isError"] is False
    assert second["isError"] is False
    assert third["isError"] is True
    assert "rate limit" in third["content"][0]["text"].lower()
    assert fake.proxy_search.await_count == 2
    reset_rate_state()


def _content_env():
    """Patch page fetch + intent so content-block tests are deterministic."""
    fetch_mock = AsyncMock(return_value=[("https://example.org/0", "Temurin 25.0.1 is out")])
    return fetch_mock


@pytest.mark.asyncio
async def test_web_search_appends_content_for_latest_intent(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())
    fetch_mock = _content_env()

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=AsyncMock(return_value=None)),
        patch("src.utils.web_content_fetch.fetch_page_texts", new=fetch_mock),
        patch(
            "src.services.web.searxng_proxy._detect_intent_heuristic",
            return_value="latest",
        ),
    ):
        result = await _call_web_search(client, {"query": "temurin latest version"})

    text = result["content"][0]["text"]
    assert result["isError"] is False
    assert "--- Content from [1] https://example.org/0 ---" in text
    assert "Temurin 25.0.1 is out" in text
    fetch_mock.assert_awaited_once()
    assert fetch_mock.await_args.args[0] == ["https://example.org/0", "https://example.org/1"]


@pytest.mark.asyncio
async def test_web_search_no_content_for_listing_intent(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())
    fetch_mock = _content_env()

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=AsyncMock(return_value=None)),
        patch("src.utils.web_content_fetch.fetch_page_texts", new=fetch_mock),
        patch(
            "src.services.web.searxng_proxy._detect_intent_heuristic",
            return_value="listing",
        ),
    ):
        result = await _call_web_search(client, {"query": "what qwen models exist"})

    assert result["isError"] is False
    assert "--- Content from" not in result["content"][0]["text"]
    fetch_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_search_include_content_flag_overrides_intent(client: AsyncClient) -> None:
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())
    fetch_mock = _content_env()

    with (
        _web_search_env(fake),
        patch("src.utils.web_snippet_filter.filter_web_snippets", new=AsyncMock(return_value=None)),
        patch("src.utils.web_content_fetch.fetch_page_texts", new=fetch_mock),
        patch(
            "src.services.web.searxng_proxy._detect_intent_heuristic",
            return_value="listing",
        ),
    ):
        result = await _call_web_search(
            client,
            {"query": "models list", "include_content": True},
        )

    assert "--- Content from [1]" in result["content"][0]["text"]
    fetch_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_web_search_content_candidates_ignore_foreign_urls(client: AsyncClient) -> None:
    """URL the filter model invented (not in the SearXNG payload) is never fetched."""
    fake = AsyncMock()
    fake.proxy_search = AsyncMock(return_value=_searxng_results())
    fetch_mock = _content_env()
    filtered_text = (
        "[1] Real\n    URL: https://example.org/1\n    body\n"
        "[2] Hallucinated\n    URL: https://evil.example/steal\n    body"
    )

    with (
        _web_search_env(fake),
        patch(
            "src.utils.web_snippet_filter.filter_web_snippets",
            new=AsyncMock(return_value=filtered_text),
        ),
        patch("src.utils.web_content_fetch.fetch_page_texts", new=fetch_mock),
        patch(
            "src.services.web.searxng_proxy._detect_intent_heuristic",
            return_value="latest",
        ),
    ):
        result = await _call_web_search(client, {"query": "temurin latest"})

    assert result["isError"] is False
    assert fetch_mock.await_args.args[0] == ["https://example.org/1"]
