"""Unit tests for the OWU admin API key resolver.

The resolver fetches its bearer token from OWU's own ``api_key``
Postgres table on demand. Tests inject a fake SQLAlchemy engine (or
patch ``time.monotonic``) instead of standing up Postgres — every
behaviour we need to assert (SQL shape, cache TTL, error mapping) is
visible at the engine boundary.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.owu.owu_api_key_resolver import (
    _CACHE_TTL_SECONDS,
    OwuApiKeyResolver,
)
from src.services.owu.owu_knowledge_service import OwuKnowledgeError


def _fake_engine(result_row: Any) -> Any:
    """Build a SQLAlchemy-shaped async engine that yields ``result_row``
    when its connection's ``execute().first()`` is called.

    Captures the SQL and parameters into the engine object so tests can
    assert on them.
    """
    captured: dict[str, Any] = {}

    class _Result:
        def first(self) -> Any:
            return result_row

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, sql: Any, params: dict[str, Any]) -> _Result:
            captured["sql"] = str(sql)
            captured["params"] = params
            return _Result()

    engine = MagicMock()
    engine.begin = lambda: _Conn()
    engine.captured = captured
    return engine


@pytest.mark.asyncio
async def test_returns_key_from_db() -> None:
    engine = _fake_engine(result_row=("sk-abc123",))
    token = await OwuApiKeyResolver(db_engine=engine).get()
    assert token == "sk-abc123"


@pytest.mark.asyncio
async def test_sql_targets_admin_user_and_unexpired_key() -> None:
    """The SQL must scope to ``role='admin'`` and respect ``expires_at``
    — otherwise an old expired key would shadow the current one."""
    engine = _fake_engine(result_row=("sk-token",))
    await OwuApiKeyResolver(db_engine=engine).get()

    sql_lower = engine.captured["sql"].lower()
    assert "from api_key" in sql_lower
    assert 'from "user"' in sql_lower
    assert "role = :role" in sql_lower
    assert "expires_at is null or expires_at >" in sql_lower
    assert "order by created_at desc limit 1" in sql_lower
    assert engine.captured["params"]["role"] == "admin"


@pytest.mark.asyncio
async def test_second_call_within_ttl_hits_cache(monkeypatch) -> None:
    """Two back-to-back calls inside the TTL window must NOT touch the
    DB twice — that is the whole point of caching."""
    call_count = {"n": 0}

    def _make_result_row() -> tuple[str]:
        call_count["n"] += 1
        return (f"sk-call-{call_count['n']}",)

    class _Result:
        def first(self) -> Any:
            return _make_result_row()

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> _Result:
            return _Result()

    engine = MagicMock()
    engine.begin = lambda: _Conn()

    resolver = OwuApiKeyResolver(db_engine=engine)
    first = await resolver.get()
    second = await resolver.get()

    assert first == second == "sk-call-1"
    assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_expired_cache_refetches(monkeypatch) -> None:
    """After the cache window passes, the resolver re-hits the DB and
    picks up a rotated token."""
    fake_now = [1000.0]
    monkeypatch.setattr(
        "src.services.owu.owu_api_key_resolver.time.monotonic",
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
    resolver = OwuApiKeyResolver(db_engine=engine)

    first = await resolver.get()
    assert first == "sk-1"

    fake_now[0] += _CACHE_TTL_SECONDS + 1
    second = await resolver.get()
    assert second == "sk-2"


@pytest.mark.asyncio
async def test_missing_row_raises_clear_error() -> None:
    """No admin user OR no key for the admin → typed OwuKnowledgeError
    with a steer to the OWU UI."""
    engine = _fake_engine(result_row=None)
    with pytest.raises(OwuKnowledgeError, match="No admin API key found"):
        await OwuApiKeyResolver(db_engine=engine).get()


@pytest.mark.asyncio
async def test_empty_key_value_raises_clear_error() -> None:
    """A row with an empty ``key`` column should not silently pass as a
    valid token — treat it as the same failure mode as no row at all."""
    engine = _fake_engine(result_row=("",))
    with pytest.raises(OwuKnowledgeError, match="No admin API key found"):
        await OwuApiKeyResolver(db_engine=engine).get()


@pytest.mark.asyncio
async def test_db_failure_wraps_into_owu_error() -> None:
    """A raw SQLAlchemy / asyncpg exception must NOT escape — the MCP
    handler should see a typed :class:`OwuKnowledgeError` so it can
    format a user-facing message."""

    class _BrokenConn:
        async def __aenter__(self) -> _BrokenConn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("connection refused")

    engine = MagicMock()
    engine.begin = lambda: _BrokenConn()

    with pytest.raises(OwuKnowledgeError, match="Failed to read the OWU admin API key"):
        await OwuApiKeyResolver(db_engine=engine).get()


@pytest.mark.asyncio
async def test_db_timeout_raises_owu_knowledge_error(monkeypatch) -> None:
    """A slow admin-key lookup must surface as a clear OwuKnowledgeError
    rather than hanging the MCP / KB request thread indefinitely. Lower
    the timeout constant so the test doesn't wait the real 5 s."""
    import asyncio

    from src.services.owu import owu_api_key_resolver as mod

    monkeypatch.setattr(mod, "_DB_TIMEOUT_SECONDS", 0.05)

    class _SlowConn:
        async def __aenter__(self) -> _SlowConn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(1.0)

    engine = MagicMock()
    engine.begin = lambda: _SlowConn()

    with pytest.raises(OwuKnowledgeError, match="[Tt]imed out"):
        await OwuApiKeyResolver(db_engine=engine).get()


@pytest.mark.asyncio
async def test_db_failure_not_cached() -> None:
    """A failure must not be cached — the next call must re-attempt the
    DB query so a transient outage does not poison the resolver."""
    attempts = {"n": 0}

    class _Conn:
        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("first call fails")

            class _R:
                def first(self) -> Any:
                    return ("sk-recovered",)

            return _R()

    engine = MagicMock()
    engine.begin = lambda: _Conn()
    resolver = OwuApiKeyResolver(db_engine=engine)

    with pytest.raises(OwuKnowledgeError):
        await resolver.get()

    token = await resolver.get()
    assert token == "sk-recovered"
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_knowledge_service_uses_injected_resolver() -> None:
    """:class:`OwuKnowledgeService` must consult the injected resolver
    on every config check — the operator's env never carries the
    token any more."""
    from src.services.owu.owu_knowledge_service import OwuKnowledgeService

    fake_resolver = AsyncMock()
    fake_resolver.get = AsyncMock(return_value="sk-injected")

    svc = OwuKnowledgeService(api_key_resolver=fake_resolver)
    url, token = await svc._require_config()
    assert token == "sk-injected"
    assert url.startswith("http")
    fake_resolver.get.assert_awaited_once()
