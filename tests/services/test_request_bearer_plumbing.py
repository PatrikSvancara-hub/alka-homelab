from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from src.services.api import auth as auth_module
from src.services.api.auth import get_request_bearer, require_auth


def _request(*, auth_header: str | None) -> SimpleNamespace:
    """Minimal Request stub — only the attributes require_auth touches."""
    return SimpleNamespace(
        headers={"Authorization": auth_header} if auth_header else {},
        client=SimpleNamespace(host="127.0.0.1"),
        url=SimpleNamespace(path="/test"),
        state=SimpleNamespace(),
    )


async def test_owu_bearer_stashed_on_request_state_after_owu_validation():
    """A request authenticated via OWU ``api_key`` must leave the raw
    Bearer on ``request.state.owu_bearer`` — that's the load-bearing
    signal PR-D2's per-user services read."""
    request = _request(auth_header="Bearer sk-fake-1234")
    with patch.object(
        auth_module._TOKEN_VALIDATOR,
        "validate",
        AsyncMock(return_value="user-42"),
    ):
        identity = await require_auth(request)

    assert identity == "user-42"
    assert request.state.owu_bearer == "sk-fake-1234"
    assert get_request_bearer(request) == "sk-fake-1234"


async def test_owu_bearer_NOT_stashed_when_jwt_path_wins():
    """JWT access tokens are FastAPI session credentials, not OWU keys.
    Forwarding a JWT to OWU's ``api_key`` validator would 401 every
    downstream KB read. The state attr must stay unset so
    get_request_bearer returns None and the service falls back to the
    admin resolver."""
    request = _request(auth_header="Bearer jwt-token-xyz")
    fake_owu_401 = HTTPException(status_code=401, detail="Invalid OWU key")
    with (
        patch.object(
            auth_module._TOKEN_VALIDATOR,
            "validate",
            AsyncMock(side_effect=fake_owu_401),
        ),
        patch(
            "src.core.security.decode_token",
            return_value="jwt-user",
        ),
    ):
        identity = await require_auth(request)

    assert identity == "jwt-user"
    assert get_request_bearer(request) is None


async def test_missing_authorization_header_rejected_before_state_touched():
    """No Bearer at all → 401, state untouched. Defensive — guarantees
    a downstream ``get_request_bearer`` call on the rejected request
    object wouldn't surface a stale token from a previous session."""
    request = _request(auth_header=None)
    with pytest.raises(HTTPException) as exc:
        await require_auth(request)
    assert exc.value.status_code == 401
    assert get_request_bearer(request) is None


async def test_owu_503_propagates_without_stashing_state():
    """If OWU's Postgres is unreachable the validator raises 503; we
    must NOT stash a token we never verified. The 503 propagates so
    the operator sees "OWU is down", not "your token is bad"."""
    request = _request(auth_header="Bearer sk-test")
    fake_owu_503 = HTTPException(status_code=503, detail="OWU DB down")
    with (
        patch.object(
            auth_module._TOKEN_VALIDATOR,
            "validate",
            AsyncMock(side_effect=fake_owu_503),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await require_auth(request)

    assert exc.value.status_code == 503
    assert get_request_bearer(request) is None


def test_get_request_bearer_returns_none_when_state_missing_attr():
    """Cross-cutting safety net: a request that never went through
    require_auth (e.g. an internal background task constructing a fake
    Request) returns None — no AttributeError leak."""
    request = SimpleNamespace(state=SimpleNamespace())
    assert get_request_bearer(request) is None
