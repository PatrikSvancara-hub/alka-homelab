"""Unit tests for the OWU per-user API key resolver.

Patterns mirror :mod:`tests.test_owu_api_key_resolver` so the two
resolvers exercise the same DB-mocking shape: a fake SQLAlchemy
engine that records the SQL + params and yields a stand-in result row.

What we pin here:

  * SQL targets the correct row (no admin join, filter on user_id,
    respect ``expires_at IS NULL`` or future epoch, take the newest)
  * 60 s TTL cache works per-user (one user's hit does not poison
    another's slot)
  * Negative results are NOT cached — a fresh key created in OWU
    propagates without waiting the TTL out
  * DB failures surface as ``OwuKnowledgeError`` (caller will turn
    into 503), missing-row returns ``None`` (caller turns into 401)
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from src.services.owu.owu_knowledge_service import OwuKnowledgeError
from src.services.owu.owu_user_key_resolver import (
    _CACHE_TTL_SECONDS,
    OwuUserKeyResolver,
)

_USER_A = "11111111-1111-1111-1111-111111111111"
_USER_B = "22222222-2222-2222-2222-222222222222"


def _fake_engine(row_for_user: dict[str, Any] | None = None) -> Any:
    """Build a SQLAlchemy-shaped async engine that returns rows keyed
    by the ``user_id`` parameter the query carries.

    ``row_for_user`` maps ``user_id -> result_row`` (or None to mean
    "no row" → caller's ``get_for_user`` returns ``None``).
    """
    captured: dict[str, Any] = {"calls": []}
    rows = row_for_user or {}

    class _Result:
        def __init__(self, row: Any) -> None:
            self._row = row

        def first(self) -> Any:
            return self._row

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, sql: Any, params: dict[str, Any]) -> _Result:
            captured["sql"] = str(sql)
            captured["params"] = params
            captured["calls"].append(params.get("user_id"))
            return _Result(rows.get(params.get("user_id")))

    engine = MagicMock()
    engine.begin = lambda: _Conn()
    engine.captured = captured
    return engine


@pytest.mark.asyncio
async def test_returns_key_for_user_from_db() -> None:
    engine = _fake_engine(row_for_user={_USER_A: ("sk-aaaa",)})
    token = await OwuUserKeyResolver(db_engine=engine).get_for_user(_USER_A)
    assert token == "sk-aaaa"


@pytest.mark.asyncio
async def test_sql_filters_on_user_id_and_unexpired() -> None:
    engine = _fake_engine(row_for_user={_USER_A: ("sk-x",)})
    await OwuUserKeyResolver(db_engine=engine).get_for_user(_USER_A)

    sql_lower = engine.captured["sql"].lower()
    assert "from api_key" in sql_lower
    assert "where user_id = :user_id" in sql_lower
    assert "expires_at is null or expires_at >" in sql_lower
    assert "order by created_at desc limit 1" in sql_lower
    assert engine.captured["params"]["user_id"] == _USER_A


@pytest.mark.asyncio
async def test_user_without_key_returns_none() -> None:
    engine = _fake_engine(row_for_user={})
    token = await OwuUserKeyResolver(db_engine=engine).get_for_user(_USER_A)
    assert token is None


@pytest.mark.asyncio
async def test_empty_user_id_short_circuits_without_query() -> None:
    engine = _fake_engine()
    token = await OwuUserKeyResolver(db_engine=engine).get_for_user("")
    assert token is None
    assert engine.captured["calls"] == []


@pytest.mark.asyncio
async def test_repeat_within_ttl_hits_cache() -> None:
    engine = _fake_engine(row_for_user={_USER_A: ("sk-cached",)})
    resolver = OwuUserKeyResolver(db_engine=engine)

    first = await resolver.get_for_user(_USER_A)
    second = await resolver.get_for_user(_USER_A)

    assert first == second == "sk-cached"
    assert engine.captured["calls"] == [_USER_A]


@pytest.mark.asyncio
async def test_cache_is_per_user() -> None:
    """User A's slot does not poison User B's lookup — and vice versa."""
    engine = _fake_engine(
        row_for_user={_USER_A: ("sk-a",), _USER_B: ("sk-b",)},
    )
    resolver = OwuUserKeyResolver(db_engine=engine)

    a1 = await resolver.get_for_user(_USER_A)
    b1 = await resolver.get_for_user(_USER_B)
    a2 = await resolver.get_for_user(_USER_A)

    assert (a1, b1, a2) == ("sk-a", "sk-b", "sk-a")
    assert engine.captured["calls"] == [_USER_A, _USER_B]


@pytest.mark.asyncio
async def test_expired_cache_refetches(monkeypatch) -> None:
    """A TTL-aged slot triggers a new DB read — picks up the new key."""
    fake_now = [1000.0]
    monkeypatch.setattr(
        "src.services.owu.owu_user_key_resolver.time.monotonic",
        lambda: fake_now[0],
    )

    counter = {"n": 0}

    class _Result:
        def first(self) -> Any:
            counter["n"] += 1
            return (f"sk-{counter['n']}",)

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> _Result:
            return _Result()

    engine = MagicMock()
    engine.begin = lambda: _Conn()

    resolver = OwuUserKeyResolver(db_engine=engine)
    first = await resolver.get_for_user(_USER_A)
    fake_now[0] += _CACHE_TTL_SECONDS + 1
    second = await resolver.get_for_user(_USER_A)

    assert first == "sk-1"
    assert second == "sk-2"


@pytest.mark.asyncio
async def test_negative_result_not_cached() -> None:
    """A missing-row response (user has no key yet) must NOT be cached
    — the operator just created the user in OWU and expects to be able
    to use the next sk-... within seconds, not after a full TTL."""
    call_count = {"n": 0}
    keys_returned = [None, ("sk-fresh",)]

    class _Result:
        def __init__(self, row: Any) -> None:
            self._row = row

        def first(self) -> Any:
            return self._row

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> _Result:
            row = keys_returned[call_count["n"]]
            call_count["n"] += 1
            return _Result(row)

    engine = MagicMock()
    engine.begin = lambda: _Conn()

    resolver = OwuUserKeyResolver(db_engine=engine)
    first = await resolver.get_for_user(_USER_A)
    second = await resolver.get_for_user(_USER_A)

    assert first is None
    assert second == "sk-fresh"
    assert call_count["n"] == 2


@pytest.mark.asyncio
async def test_db_failure_raises_owu_knowledge_error() -> None:
    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("postgres unavailable")

    engine = MagicMock()
    engine.begin = lambda: _Conn()

    with pytest.raises(OwuKnowledgeError):
        await OwuUserKeyResolver(db_engine=engine).get_for_user(_USER_A)


@pytest.mark.asyncio
async def test_db_timeout_raises_owu_knowledge_error(monkeypatch) -> None:
    """A slow Postgres must not hang the request thread — the 5 s
    asyncio.timeout wrapper turns the wait into a clear 503 instead.
    Lower the constant for this test so we don't actually wait 5 s."""
    import asyncio

    from src.services.owu import owu_user_key_resolver as mod

    monkeypatch.setattr(mod, "_DB_TIMEOUT_SECONDS", 0.05)

    class _SlowConn:
        async def __aenter__(self) -> _SlowConn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> None:
            await asyncio.sleep(1.0)

    engine = MagicMock()
    engine.begin = lambda: _SlowConn()

    with pytest.raises(OwuKnowledgeError, match="[Tt]imed out"):
        await OwuUserKeyResolver(db_engine=engine).get_for_user(_USER_A)
