"""PostgreSQL coverage for the deleted-user reconciliation tool.

Skipped unless ``PG_DB_URL`` points at the disposable ``alka_agentic_test``
database (same opt-in fixture as the ownership-migration PG tests). Covers
what the SQLite suite cannot: ``current_database()`` confirmation, the real
advisory-lock path, jsonb payloads, and live FK enforcement while purging.

The OWU ``"user"`` / ``api_key`` tables only exist in the shared production
DB, so this file creates its own stand-ins in the disposable database and
drops them afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.scripts.cleanup_deleted_users import (
    EXIT_NO_GO,
    EXIT_OK,
    NoGoError,
    apply_purge,
    main,
    verify_purge,
)
from src.services.api.mcp.user_purge import _ADVISORY_LOCK_KEY

ALICE = "aaaaaaaa-0000-4000-a000-000000000001"
GHOST = "bbbbbbbb-0000-4000-8000-000000000002"
TOKEN_GHOST = "sk-pg-ghost-token"

pytestmark = pytest.mark.asyncio


@dataclass(frozen=True)
class CleanupFixture:
    factory: async_sessionmaker[AsyncSession]
    url: str


@pytest.fixture
async def cleanup_ctx(migrated_pg_database) -> AsyncIterator[CleanupFixture]:
    engine = create_async_engine(migrated_pg_database.url, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.execute(text('CREATE TABLE "user" (id TEXT PRIMARY KEY)'))
        await conn.execute(
            text(
                'CREATE TABLE api_key (id TEXT PRIMARY KEY, "key" TEXT UNIQUE, '
                "user_id TEXT, expires_at BIGINT)"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session:
            async with session.begin():
                await session.execute(text('INSERT INTO "user" (id) VALUES (:u)'), {"u": ALICE})
                gproj = (
                    await session.execute(
                        text(
                            "INSERT INTO cli_session_projects "
                            "(user_id, session_id, title, status, created_at, updated_at) "
                            "VALUES (:o, 'pg-cleanup-s1', 'ghost proj', 'open', now(), now()) "
                            "RETURNING id"
                        ),
                        {"o": GHOST},
                    )
                ).scalar()
                gtask = (
                    await session.execute(
                        text(
                            "INSERT INTO cli_session_tasks "
                            "(user_id, session_id, project_id, seq, title, status, "
                            "created_at) "
                            "VALUES (:o, 'pg-cleanup-s1', :p, 1, 'ghost task', 'open', "
                            "now()) RETURNING id"
                        ),
                        {"o": GHOST, "p": gproj},
                    )
                ).scalar()
                gtask2 = (
                    await session.execute(
                        text(
                            "INSERT INTO cli_session_tasks "
                            "(user_id, session_id, project_id, seq, title, status, "
                            "created_at) "
                            "VALUES (:o, 'pg-cleanup-s1', :p, 2, 'ghost task2', 'open', "
                            "now()) RETURNING id"
                        ),
                        {"o": GHOST, "p": gproj},
                    )
                ).scalar()
                await session.execute(
                    text(
                        "INSERT INTO cli_session_task_dependencies "
                        "(task_id, depends_on_task_id, project_id, user_id, created_at) "
                        "VALUES (:t, :d, :p, :o, now())"
                    ),
                    {"t": gtask, "d": gtask2, "p": gproj, "o": GHOST},
                )
                await session.execute(
                    text(
                        "INSERT INTO cli_session_registry_events "
                        "(user_id, aggregate_type, aggregate_id, aggregate_version, "
                        "event_type, payload_schema_version, payload, actor_type, "
                        "source, occurred_at) "
                        "VALUES (:o, 'task', :t, 1, 'task.created', 1, '{}'::jsonb, "
                        "'agent', 'mcp', now())"
                    ),
                    {"o": TOKEN_GHOST, "t": gtask},
                )
                await session.execute(
                    text("INSERT INTO api_key (id, \"key\", user_id) VALUES ('pg-k1', :k, :u)"),
                    {"k": TOKEN_GHOST, "u": GHOST},
                )
                await session.execute(
                    text(
                        "INSERT INTO cli_session_projects "
                        "(user_id, session_id, title, status, created_at, updated_at) "
                        "VALUES (:o, 'pg-cleanup-s2', 'alive proj', 'open', now(), now())"
                    ),
                    {"o": ALICE},
                )
        yield CleanupFixture(factory=factory, url=migrated_pg_database.url)
    finally:
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM cli_session_task_dependencies WHERE user_id = ANY(:o)"),
                    {"o": [GHOST, TOKEN_GHOST]},
                )
                await conn.execute(
                    text("DELETE FROM cli_session_registry_events WHERE user_id = ANY(:o)"),
                    {"o": [GHOST, TOKEN_GHOST]},
                )
                await conn.execute(
                    text("DELETE FROM cli_session_tasks WHERE user_id = ANY(:o)"),
                    {"o": [GHOST, TOKEN_GHOST]},
                )
                await conn.execute(
                    text("DELETE FROM cli_session_projects WHERE user_id = ANY(:o)"),
                    {"o": [GHOST, TOKEN_GHOST, ALICE]},
                )
                await conn.execute(text("DROP TABLE api_key"))
                await conn.execute(text('DROP TABLE "user"'))
        finally:
            await engine.dispose()


async def test_pg_apply_and_verify_via_main(cleanup_ctx: CleanupFixture) -> None:
    report = await verify_purge(cleanup_ctx.factory)
    assert set(report.ghosts) == {GHOST}
    assert report.ghosts[GHOST].per_table["cli_session_tasks"] == 2

    code = await main(
        [
            "--registry-url",
            cleanup_ctx.url,
            "--confirm-db",
            "alka_agentic_test",
            "--apply",
            "--confirm-ghosts",
            GHOST,
        ]
    )
    assert code == EXIT_OK

    after = await verify_purge(cleanup_ctx.factory)
    assert not after.ghosts
    assert not after.api_key_only_orphans
    async with cleanup_ctx.factory() as probe:
        alive = (
            await probe.execute(
                text("SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :u"), {"u": ALICE}
            )
        ).scalar()
        keys = (
            await probe.execute(
                text("SELECT COUNT(*) FROM api_key WHERE user_id = :u"), {"u": GHOST}
            )
        ).scalar()
    assert alive == 1
    assert keys == 0

    code = await main(
        ["--registry-url", cleanup_ctx.url, "--confirm-db", "alka_agentic_test", "--verify"]
    )
    assert code == EXIT_OK


async def test_pg_wrong_database_is_no_go(cleanup_ctx: CleanupFixture) -> None:
    code = await main(["--registry-url", cleanup_ctx.url, "--confirm-db", "homelab", "--report"])
    assert code == EXIT_NO_GO


async def test_pg_apply_aborts_while_lock_held(cleanup_ctx: CleanupFixture) -> None:
    holder = create_async_engine(cleanup_ctx.url)
    async with holder.begin() as hconn:
        await hconn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
        with pytest.raises(NoGoError, match="advisory lock busy"):
            await apply_purge(cleanup_ctx.factory, is_postgres=True, approved=frozenset({GHOST}))
    await holder.dispose()
