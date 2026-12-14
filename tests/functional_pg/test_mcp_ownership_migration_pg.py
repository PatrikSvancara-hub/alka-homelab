"""PostgreSQL coverage for the ownership migration (K4 mandatory tests).

Skipped unless ``PG_DB_URL`` points at the disposable
``alka_agentic_test`` database — run on the host where the registry
Postgres runs (see ``notes/wsl-handoff.md``). These are the tests the
plan forbids from being skipped before a production apply (K5).

Rows are committed through an independent factory (the migration tool
opens its own connections, so savepoint-rolled-back fixtures would be
invisible to it) and cleaned up by owner marker afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.scripts.migrate_mcp_ownership import (
    apply_migration,
    build_inventory,
    rollback_migration,
    verify_migration,
)

TOKEN_A = "sk-pg-token-aaaa"
USER_U = "pg-user-u-mig"
MAPPING = {TOKEN_A: USER_U}
VALID = {USER_U}

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def mig_factory(migrated_pg_database) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(migrated_pg_database.url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        async with engine.begin() as conn:
            for table in (
                "cli_session_projects",
                "cli_session_tasks",
                "cli_session_registry_events",
                "cli_session_command_receipts",
            ):
                await conn.execute(
                    text(f"DELETE FROM {table} WHERE user_id = ANY(:owners)"),
                    {"owners": [TOKEN_A, USER_U]},
                )
    await engine.dispose()


async def test_pg_apply_verify_rollback(mig_factory, tmp_path: Path) -> None:
    async with mig_factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 'pg-s1', 'pgp', 'open', now(), now())"
                ),
                {"o": TOKEN_A},
            )

    inv = await build_inventory(mig_factory, MAPPING, VALID)
    assert inv.per_table["cli_session_projects"]["map"] >= 1

    undo = tmp_path / "undo.bin"
    changed, _ = await apply_migration(
        mig_factory, MAPPING, VALID, "pk", undo, tmp_path / "repo", is_postgres=True
    )
    assert changed >= 1
    assert await verify_migration(mig_factory, MAPPING, VALID)

    async with mig_factory() as probe:
        found = (
            (
                await probe.execute(
                    text("SELECT user_id FROM cli_session_projects WHERE user_id = ANY(:o)"),
                    {"o": [TOKEN_A, USER_U]},
                )
            )
            .scalars()
            .all()
        )
    assert found == [USER_U]

    restored, skipped = await rollback_migration(mig_factory, undo, "pk")
    assert restored >= 1 and skipped == 0
    async with mig_factory() as probe:
        found = (
            (
                await probe.execute(
                    text("SELECT user_id FROM cli_session_projects WHERE user_id = ANY(:o)"),
                    {"o": [TOKEN_A, USER_U]},
                )
            )
            .scalars()
            .all()
        )
    assert found == [TOKEN_A]


async def test_pg_apply_lock_timeout_is_bounded(
    migrated_pg_database, mig_factory, tmp_path: Path
) -> None:
    import asyncio
    import time

    from sqlalchemy.exc import DBAPIError

    from src.scripts.migrate_mcp_ownership import _ADVISORY_LOCK_KEY

    async with mig_factory() as seed:
        async with seed.begin():
            await seed.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 'pg-lock-s1', 'pglock', 'open', now(), now())"
                ),
                {"o": TOKEN_A},
            )

    holder = create_async_engine(migrated_pg_database.url)
    async with holder.begin() as hconn:
        await hconn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
        started = time.monotonic()
        with pytest.raises((DBAPIError, TimeoutError)):
            async with asyncio.timeout(20):
                await apply_migration(
                    mig_factory,
                    MAPPING,
                    VALID,
                    "pk",
                    tmp_path / "undo-lock.bin",
                    tmp_path / "repo",
                    is_postgres=True,
                )
        assert time.monotonic() - started < 20
    await holder.dispose()
