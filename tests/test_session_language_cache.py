"""
Process-lifetime cache tests for ``session_language_repository``.

Cache contract verified here:

  - second ``get_session_language`` for the same session_id does NOT hit DB
  - every write op (lock / switch / set_translation_target /
    clear_translation_target and their asyncpg variants) invalidates the
    cached entry so the next read returns the fresh DB row
  - a known-absent session_id is negative-cached, suppressing the DB read
    until a write invalidates it
  - LRU evicts the oldest entry once ``_CACHE_MAX_ENTRIES`` is exceeded

The DB layer is mocked at the SQLAlchemy ``AsyncSession.execute`` /
asyncpg ``Pool.fetchrow`` boundary so we can count round-trips directly.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.db.repositories.session_language_repository import (
    _CACHE_MAX_ENTRIES,
    _cache,
    _cache_clear_all,
    clear_translation_target_asyncpg,
    get_session_language,
    get_session_language_asyncpg,
    lock_session_language,
    lock_session_language_asyncpg,
    set_translation_target,
    set_translation_target_asyncpg,
    switch_session_language,
    switch_session_language_asyncpg,
)


def _row(session_id: str, locked_lang: str = "sk", translation_target: str = "") -> tuple:
    """Build a positional row tuple matching the SELECT shape."""
    return (session_id, locked_lang, translation_target)


def _make_mock_session_returning(rows: list[tuple | None]) -> MagicMock:
    """Mock AsyncSession whose ``execute`` returns one SELECT row per call.

    Write operations (INSERT/UPDATE) consume a call but do NOT advance the
    SELECT row queue — only SELECT calls advance it. The detection is based
    on the SQL text of the first positional argument.
    """
    mock = MagicMock()
    mock.flush = AsyncMock()
    call_index = {"i": 0}

    async def fake_execute(*args, **kwargs):
        result = MagicMock()
        sql_text = str(args[0]) if args else ""
        if "SELECT" in sql_text.upper():
            row = rows[call_index["i"]] if call_index["i"] < len(rows) else None
            call_index["i"] += 1
            result.fetchone = MagicMock(return_value=row)
        else:
            result.fetchone = MagicMock(return_value=None)
        return result

    mock.execute = AsyncMock(side_effect=fake_execute)
    return mock


def _make_mock_pool_returning(rows: list[dict | None]) -> MagicMock:
    """Mock asyncpg Pool whose ``fetchrow`` returns rows in sequence."""
    mock = MagicMock()
    mock.execute = AsyncMock()
    call_index = {"i": 0}

    async def fake_fetchrow(*args, **kwargs):
        row = rows[call_index["i"]] if call_index["i"] < len(rows) else None
        call_index["i"] += 1
        return row

    mock.fetchrow = AsyncMock(side_effect=fake_fetchrow)
    return mock


async def test_cache_hit_skips_db() -> None:
    """Second read for the same session_id reuses the cached value."""
    _cache_clear_all()
    session = _make_mock_session_returning([_row("s1", "sk")])

    first = await get_session_language(session, session_id="s1")
    second = await get_session_language(session, session_id="s1")

    assert first is not None
    assert second is not None
    assert first.locked_lang == "sk"
    assert second.locked_lang == "sk"
    assert session.execute.await_count == 1


async def test_cache_hit_skips_db_asyncpg() -> None:
    _cache_clear_all()
    pool = _make_mock_pool_returning(
        [
            {"session_id": "s1", "locked_lang": "sk", "translation_target": ""},
        ]
    )

    first = await get_session_language_asyncpg(pool, session_id="s1")
    second = await get_session_language_asyncpg(pool, session_id="s1")

    assert first is not None and first.locked_lang == "sk"
    assert second is not None and second.locked_lang == "sk"
    assert pool.fetchrow.await_count == 1


async def test_lock_invalidates_cache() -> None:
    """A subsequent lock must drop the cached value so the next read hits DB."""
    _cache_clear_all()
    session = _make_mock_session_returning(
        [
            None,
            _row("s1", "sk"),
        ]
    )

    assert await get_session_language(session, session_id="s1") is None
    await lock_session_language(session, session_id="s1", locked_lang="sk")
    row = await get_session_language(session, session_id="s1")

    assert row is not None and row.locked_lang == "sk"
    assert session.execute.await_count >= 3


async def test_switch_invalidates_cache() -> None:
    _cache_clear_all()
    session = _make_mock_session_returning(
        [
            _row("s1", "sk"),
            _row("s1", "en"),
        ]
    )

    first = await get_session_language(session, session_id="s1")
    await switch_session_language(session, session_id="s1", locked_lang="en")
    second = await get_session_language(session, session_id="s1")

    assert first is not None and first.locked_lang == "sk"
    assert second is not None and second.locked_lang == "en"


async def test_set_translation_target_invalidates_cache() -> None:
    _cache_clear_all()
    session = _make_mock_session_returning(
        [
            _row("s1", "sk", ""),
            _row("s1", "sk", "en"),
        ]
    )

    await get_session_language(session, session_id="s1")
    await set_translation_target(session, session_id="s1", translation_target="en")
    row = await get_session_language(session, session_id="s1")

    assert row is not None and row.translation_target == "en"


async def test_lock_asyncpg_invalidates_cache() -> None:
    _cache_clear_all()
    pool = _make_mock_pool_returning(
        [
            None,
            {"session_id": "s1", "locked_lang": "sk", "translation_target": ""},
        ]
    )

    assert await get_session_language_asyncpg(pool, session_id="s1") is None
    await lock_session_language_asyncpg(pool, session_id="s1", locked_lang="sk")
    row = await get_session_language_asyncpg(pool, session_id="s1")

    assert row is not None and row.locked_lang == "sk"


async def test_switch_asyncpg_invalidates_cache() -> None:
    _cache_clear_all()
    pool = _make_mock_pool_returning(
        [
            {"session_id": "s1", "locked_lang": "sk", "translation_target": ""},
            {"session_id": "s1", "locked_lang": "en", "translation_target": ""},
        ]
    )

    first = await get_session_language_asyncpg(pool, session_id="s1")
    await switch_session_language_asyncpg(pool, session_id="s1", locked_lang="en")
    second = await get_session_language_asyncpg(pool, session_id="s1")

    assert first is not None and first.locked_lang == "sk"
    assert second is not None and second.locked_lang == "en"


async def test_set_translation_target_asyncpg_invalidates_cache() -> None:
    _cache_clear_all()
    pool = _make_mock_pool_returning(
        [
            {"session_id": "s1", "locked_lang": "sk", "translation_target": ""},
            {"session_id": "s1", "locked_lang": "sk", "translation_target": "en"},
        ]
    )

    await get_session_language_asyncpg(pool, session_id="s1")
    await set_translation_target_asyncpg(pool, session_id="s1", translation_target="en")
    row = await get_session_language_asyncpg(pool, session_id="s1")

    assert row is not None and row.translation_target == "en"


async def test_clear_translation_target_asyncpg_invalidates_cache() -> None:
    _cache_clear_all()
    pool = _make_mock_pool_returning(
        [
            {"session_id": "s1", "locked_lang": "sk", "translation_target": "en"},
            {"session_id": "s1", "locked_lang": "sk", "translation_target": ""},
        ]
    )

    first = await get_session_language_asyncpg(pool, session_id="s1")
    await clear_translation_target_asyncpg(pool, session_id="s1")
    second = await get_session_language_asyncpg(pool, session_id="s1")

    assert first is not None and first.translation_target == "en"
    assert second is not None and second.translation_target == ""


async def test_negative_cache_avoids_db_on_known_absence() -> None:
    """A None result is cached too — a second read on the same id reuses it."""
    _cache_clear_all()
    session = _make_mock_session_returning([None])

    first = await get_session_language(session, session_id="ghost")
    second = await get_session_language(session, session_id="ghost")

    assert first is None
    assert second is None
    assert session.execute.await_count == 1


async def test_lru_evicts_when_max_entries_exceeded() -> None:
    """Filling past ``_CACHE_MAX_ENTRIES`` evicts the oldest entry."""
    _cache_clear_all()

    overflow = _CACHE_MAX_ENTRIES + 1
    rows = [_row(f"s{i}", "sk") for i in range(overflow)]
    session = _make_mock_session_returning(rows)

    for i in range(overflow):
        await get_session_language(session, session_id=f"s{i}")

    assert "s0" not in _cache
    assert f"s{overflow - 1}" in _cache
    assert len(_cache) == _CACHE_MAX_ENTRIES


async def test_empty_session_id_never_hits_db() -> None:
    _cache_clear_all()
    session = _make_mock_session_returning([])

    assert await get_session_language(session, session_id="") is None
    assert session.execute.await_count == 0


pytestmark = pytest.mark.asyncio
