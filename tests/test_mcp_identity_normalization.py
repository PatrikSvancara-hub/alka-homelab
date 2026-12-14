"""F-T1-02 — identity must be the OWU ``user_id``, never the raw Bearer.

Pins the K3 contract:

  * ``require_api_key`` returns the validated ``user_id`` (from
    :meth:`IOwuTokenValidator.validate`) and stashes the raw token on
    ``request.state.owu_bearer`` for the outbound pass-through only.
  * MCP owner-scoping persists/queries by ``user_id`` — two keys of the
    same OWU account share one identity; other accounts never cross.
  * A client-supplied ``arguments.user_id`` can never override the
    authenticated identity.
  * The OWU outbound bridge keeps the ORIGINAL token (pass-through ACL),
    never the derived ``user_id``.
  * 401/503 paths leave no Bearer in ``request.state``; a missing Bearer
    is a closed rejection — never an admin-resolver fallback.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import text
from starlette.requests import Request

from src.common.enums.mcp.tool_name import McpToolName
from src.core.config import settings
from tests.conftest import AUTH_HEADERS, TEST_API_KEY

MCP_URL = "/api/v1/mcp"


def _envelope(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _sse_payload(resp: Response) -> dict[str, Any]:
    body = resp.text
    assert body.startswith("data: "), f"unexpected response: {body[:80]!r}"
    line, _, _ = body.partition("\n\n")
    return json.loads(line[len("data: ") :])


def _tool_call(name: str, arguments: dict[str, Any]) -> dict:
    return _envelope("tools/call", {"name": str(name), "arguments": arguments})


def _result_text(payload: dict[str, Any]) -> str:
    content = payload["result"]["content"]
    return "\n".join(b.get("text", "") for b in content if b.get("type") == "text")


def _is_error(payload: dict[str, Any]) -> bool:
    return bool(payload["result"].get("isError"))


def _synthetic_request() -> Request:
    scope: dict[str, Any] = {"type": "http", "headers": [], "state": {}}
    return Request(scope)


@pytest.fixture
def _enable_tasks(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "cli_tasks_enabled", True)


@pytest.mark.asyncio
async def test_http_create_persists_user_id_not_token(
    client: AsyncClient,
    db_engine,
    _enable_tasks: None,
) -> None:
    """Row ownership must be the validator's user_id, never the Bearer."""
    resp = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.CREATE_PROJECT, {"title": "identity-pin"}),
        headers={**AUTH_HEADERS, "X-Session-Id": "sess-idpin-1"},
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)

    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine)
    async with factory() as session:
        rows = (
            (await session.execute(text("SELECT user_id FROM cli_session_projects")))
            .scalars()
            .all()
        )
    assert rows, "create_project persisted nothing"
    assert set(rows) == {"test-user-id"}, f"owner rows: {rows!r}"
    assert TEST_API_KEY not in rows


@pytest.mark.asyncio
async def test_two_keys_same_account_share_identity(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Two distinct keys mapping to one OWU user see the same projects."""
    from src.interfaces.owu.i_owu_token_validator import IOwuTokenValidator
    from src.main import app
    from src.services.api.api_key_auth import get_owu_token_validator_dep

    token_map = {"sk-account-a-1": "shared-user", "sk-account-a-2": "shared-user"}

    class _MapValidator(IOwuTokenValidator):
        async def validate(self, token: str) -> str:
            if token not in token_map:
                raise HTTPException(status_code=401, detail="Invalid or expired API key")
            return token_map[token]

    app.dependency_overrides[get_owu_token_validator_dep] = lambda: _MapValidator()
    try:
        headers_a = {"Authorization": "Bearer sk-account-a-1", "X-Session-Id": "sess-accA"}
        headers_b = {"Authorization": "Bearer sk-account-a-2", "X-Session-Id": "sess-accB"}
        create = await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.CREATE_PROJECT, {"title": "shared-proj"}),
            headers=headers_a,
        )
        assert not _is_error(_sse_payload(create))

        listed = await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.LIST_PROJECTS, {"scope": "all"}),
            headers=headers_b,
        )
        payload = _sse_payload(listed)
        assert not _is_error(payload), _result_text(payload)
        assert "shared-proj" in _result_text(payload)
    finally:
        from src.main import app as _app

        _app.dependency_overrides.pop(get_owu_token_validator_dep, None)


@pytest.mark.asyncio
async def test_spoofed_arguments_user_id_is_overridden(
    client: AsyncClient,
    db_engine,
    _enable_tasks: None,
) -> None:
    """``arguments.user_id`` from the wire must never win over auth."""
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "spoof-attempt", "user_id": "attacker-id"},
        ),
        headers={**AUTH_HEADERS, "X-Session-Id": "sess-spoof-1"},
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)

    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_engine)
    async with factory() as session:
        rows = (
            (await session.execute(text("SELECT user_id FROM cli_session_projects")))
            .scalars()
            .all()
        )
    assert "attacker-id" not in rows
    assert set(rows) == {"test-user-id"}


def test_outbound_bridge_keeps_original_token() -> None:
    """Pass-through ACL: the OWU bridge resolver holds the RAW token."""
    from src.services.api.dependencies import get_caller_owu_knowledge_service

    request = _synthetic_request()
    request.state.owu_bearer = "sk-original-token"
    service = get_caller_owu_knowledge_service(request, "test-user-id")
    resolver = service._api_key_resolver
    token = resolver._token
    assert token == "sk-original-token"


def test_missing_bearer_in_state_rejects_closed() -> None:
    """No stashed token → 401; never an admin-resolver fallback."""
    from src.services.api.dependencies import get_caller_owu_knowledge_service

    request = _synthetic_request()
    with pytest.raises(HTTPException) as excinfo:
        get_caller_owu_knowledge_service(request, "test-user-id")
    assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_failed_validation_leaves_no_bearer_in_state() -> None:
    """401/503 paths must not stash the Bearer."""
    from src.services.api.api_key_auth import require_api_key

    request = _synthetic_request()

    class _Deny:
        async def validate(self, token: str) -> str:
            raise HTTPException(status_code=401, detail="Invalid or expired API key")

    with pytest.raises(HTTPException):
        await require_api_key(request, authorization=f"Bearer {TEST_API_KEY}", validator=_Deny())
    assert "owu_bearer" not in request.scope["state"]


@pytest.mark.asyncio
async def test_successful_validation_returns_user_id_and_stashes_token() -> None:
    """require_api_key: return identity, stash token."""
    from src.services.api.api_key_auth import require_api_key

    request = _synthetic_request()

    class _Ok:
        async def validate(self, token: str) -> str:
            return "resolved-user"

    identity = await require_api_key(request, authorization="Bearer sk-something", validator=_Ok())
    assert identity == "resolved-user"
    assert request.state.owu_bearer == "sk-something"


@pytest.mark.asyncio
async def test_503_leaves_no_bearer_in_state() -> None:
    """DB outage (503) must not stash the Bearer either."""
    from src.services.api.api_key_auth import require_api_key

    request = _synthetic_request()

    class _Outage:
        async def validate(self, token: str) -> str:
            raise HTTPException(status_code=503, detail="unreachable")

    with pytest.raises(HTTPException):
        await require_api_key(request, authorization="Bearer sk-x", validator=_Outage())
    assert "owu_bearer" not in request.scope["state"]


@pytest.mark.asyncio
async def test_foreign_account_cannot_see_projects(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Two OWU accounts stay isolated even across scope='all'."""
    from src.interfaces.owu.i_owu_token_validator import IOwuTokenValidator
    from src.main import app
    from src.services.api.api_key_auth import get_owu_token_validator_dep

    token_map = {"sk-acct-a": "user-a", "sk-acct-b": "user-b"}

    class _MapValidator(IOwuTokenValidator):
        async def validate(self, token: str) -> str:
            if token not in token_map:
                raise HTTPException(status_code=401, detail="Invalid or expired API key")
            return token_map[token]

    app.dependency_overrides[get_owu_token_validator_dep] = lambda: _MapValidator()
    try:
        create = await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.CREATE_PROJECT, {"title": "acct-a-proj"}),
            headers={"Authorization": "Bearer sk-acct-a", "X-Session-Id": "sess-a1"},
        )
        assert not _is_error(_sse_payload(create))
        listed = await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.LIST_PROJECTS, {"scope": "all"}),
            headers={"Authorization": "Bearer sk-acct-b", "X-Session-Id": "sess-b1"},
        )
        assert "acct-a-proj" not in _result_text(_sse_payload(listed))
    finally:
        app.dependency_overrides.pop(get_owu_token_validator_dep, None)


@pytest.mark.asyncio
async def test_outbound_resolver_get_returns_original_token() -> None:
    """The resolver actually hands the RAW token to the outbound layer."""
    from src.services.api.dependencies import get_caller_owu_knowledge_service

    request = _synthetic_request()
    request.state.owu_bearer = "sk-original-token"
    service = get_caller_owu_knowledge_service(request, "test-user-id")
    token = await service._api_key_resolver.get()
    assert token == "sk-original-token"


@pytest.mark.asyncio
async def test_outbound_http_authorization_is_original_token() -> None:
    """The real outbound HTTP header carries the raw Bearer, never user_id."""
    from unittest.mock import patch

    from tests.test_owu_knowledge_service import _stub_async_client

    request = _synthetic_request()
    request.state.owu_bearer = "sk-original-token"
    capture: dict[str, Any] = {}
    routes = {
        ("GET", "/api/v1/knowledge/"): {
            "status": 200,
            "json": {"items": [], "total": 0},
        }
    }
    service = get_caller_owu_knowledge_service_for_test(request)
    with (
        patch(
            "src.services.owu.owu_knowledge_service.settings.openwebui_url",
            "http://owu.test",
        ),
        patch("httpx.AsyncClient", _stub_async_client(routes=routes, capture=capture)),
    ):
        await service.list_collections()
    header = capture["calls"][0]["headers"]["Authorization"]
    assert header == "Bearer sk-original-token"
    assert "test-user-id" not in header


def get_caller_owu_knowledge_service_for_test(request: Request):
    from src.services.api.dependencies import get_caller_owu_knowledge_service

    return get_caller_owu_knowledge_service(request, "test-user-id")
