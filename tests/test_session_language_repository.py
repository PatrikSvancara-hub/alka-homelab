"""
Integration tests for ``session_language_repository`` against the in-memory
SQLite engine.

The migration that creates ``session_languages`` is Postgres-DDL — Alembic is
not run inside the test suite, so each test creates the table manually with
SQLite-compatible DDL before exercising the repository.

Both directions of the public API are covered:

  - ``get_session_language``      returns None when no row exists.
  - ``lock_session_language``     idempotent INSERT; first writer wins.
  - ``switch_session_language``   force-update of locked_lang + clear of
                                  translation_target.
  - ``set_translation_target``    in-place update on an existing lock.
  - ``clear_translation_target``  alias for set("") — verified end-to-end.

asyncpg variants are not exercised here — they hit a Postgres pool and are
covered by the runtime environment.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from src.db.repositories.session_language_repository import (
    clear_translation_target,
    get_session_language,
    lock_session_language,
    set_translation_target,
    switch_session_language,
)


@pytest.fixture
async def session_with_table(db_session):
    """Create the session_languages table on the SQLite test DB and yield
    the configured AsyncSession."""
    await db_session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS session_languages (
                session_id          TEXT PRIMARY KEY,
                locked_lang         VARCHAR(8) NOT NULL DEFAULT '',
                translation_target  VARCHAR(8) NOT NULL DEFAULT '',
                created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    )
    await db_session.commit()
    yield db_session


async def test_get_returns_none_when_missing(session_with_table) -> None:
    assert await get_session_language(session_with_table, session_id="ghost") is None


async def test_get_returns_none_for_empty_session_id(session_with_table) -> None:
    """Defensive: empty session_id short-circuits to None without a query."""
    assert await get_session_language(session_with_table, session_id="") is None


async def test_lock_creates_row(session_with_table) -> None:
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.locked_lang == "sk"
    assert row.translation_target == ""


async def test_lock_is_idempotent(session_with_table) -> None:
    """First writer wins — subsequent locks with a different lang are no-ops."""
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    await lock_session_language(session_with_table, session_id="s1", locked_lang="en")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.locked_lang == "sk"


async def test_lock_skips_empty_args(session_with_table) -> None:
    """Empty session_id or empty locked_lang are silently ignored."""
    await lock_session_language(session_with_table, session_id="", locked_lang="sk")
    await lock_session_language(session_with_table, session_id="s2", locked_lang="")
    assert await get_session_language(session_with_table, session_id="s2") is None


async def test_switch_overwrites_existing_lock(session_with_table) -> None:
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    await switch_session_language(session_with_table, session_id="s1", locked_lang="en")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.locked_lang == "en"


async def test_switch_inserts_when_missing(session_with_table) -> None:
    """``switch`` doubles as a force-insert — useful when a directive arrives
    before any prior lock was written."""
    await switch_session_language(session_with_table, session_id="s2", locked_lang="cs")
    row = await get_session_language(session_with_table, session_id="s2")
    assert row is not None
    assert row.locked_lang == "cs"


async def test_switch_clears_pending_translation_target(session_with_table) -> None:
    """Once the user switches the session language, a pending one-shot
    translation_target is no longer meaningful — must be cleared."""
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    await set_translation_target(session_with_table, session_id="s1", translation_target="en")
    await switch_session_language(session_with_table, session_id="s1", locked_lang="de")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.locked_lang == "de"
    assert row.translation_target == ""


async def test_set_translation_target_on_locked_session(session_with_table) -> None:
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    await set_translation_target(session_with_table, session_id="s1", translation_target="en")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.locked_lang == "sk"
    assert row.translation_target == "en"


async def test_clear_translation_target(session_with_table) -> None:
    await lock_session_language(session_with_table, session_id="s1", locked_lang="sk")
    await set_translation_target(session_with_table, session_id="s1", translation_target="en")
    await clear_translation_target(session_with_table, session_id="s1")
    row = await get_session_language(session_with_table, session_id="s1")
    assert row is not None
    assert row.translation_target == ""


async def test_set_translation_target_noop_on_missing_session(
    session_with_table,
) -> None:
    """UPDATE with no matching row is a no-op — no error, no row created."""
    await set_translation_target(session_with_table, session_id="missing", translation_target="en")
    assert await get_session_language(session_with_table, session_id="missing") is None
