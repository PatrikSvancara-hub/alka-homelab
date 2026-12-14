"""Isolated PostgreSQL fixtures for the MCP project/task registry.

The normal unit suite intentionally replaces ``DATABASE_URL`` with SQLite.
This suite therefore requires its own disposable PostgreSQL database and never
uses the shared ``homelab`` target.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_TARGET_DATABASE = "alka_agentic_test"
_EXPECTED_HEAD = "j0k1l2m3n4o5"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class PgTestTarget:
    """Keep the DSN usable without letting pytest render its password."""

    url: str

    def __repr__(self) -> str:
        return f"PgTestTarget(database='{_TARGET_DATABASE}')"


def _raw_pg_url() -> str:
    raw = os.environ.get("PG_DB_URL", "").strip()
    if not raw:
        pytest.skip("Set PG_DB_URL to run the isolated PostgreSQL registry tests.")
    return raw


def _validate_target_url(raw_url: str) -> None:
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("PG_DB_URL must use a PostgreSQL dialect.")
    if url.database != _TARGET_DATABASE:
        pytest.fail(
            f"PG_DB_URL must target only the disposable database '{_TARGET_DATABASE}'.",
        )


def _asyncpg_url(target: PgTestTarget) -> str:
    return target.url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _assert_connected_target(target: PgTestTarget) -> None:
    connection = await asyncpg.connect(_asyncpg_url(target), timeout=5.0)
    try:
        database = await connection.fetchval("SELECT current_database()")
    finally:
        await connection.close()
    if database != _TARGET_DATABASE:
        pytest.fail("PostgreSQL target verification failed before migrations ran.")


async def _assert_fresh_baseline(target: PgTestTarget) -> None:
    connection = await asyncpg.connect(_asyncpg_url(target), timeout=5.0)
    try:
        tables = await connection.fetch(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name = ANY($1::text[])
            """,
            ["alembic_version", "alka_alembic_version", "generated_images", "tasks"],
        )
    finally:
        await connection.close()
    assert not tables, "Disposable database must be empty before Alembic validation."


async def _assert_alembic_head(target: PgTestTarget) -> None:
    connection = await asyncpg.connect(_asyncpg_url(target), timeout=5.0)
    try:
        revision = await connection.fetchval("SELECT version_num FROM alka_alembic_version")
        owu_version_table = await connection.fetchval(
            "SELECT to_regclass('public.alembic_version')",
        )
    finally:
        await connection.close()
    assert revision == _EXPECTED_HEAD
    assert owu_version_table is None


def _run_alembic(target: PgTestTarget) -> subprocess.CompletedProcess[str]:
    child_env = os.environ.copy()
    child_env["DATABASE_URL"] = target.url
    return subprocess.run(
        ["uv", "run", "alembic", "-c", "src/db/alembic.ini", "upgrade", "head"],
        cwd=_PROJECT_ROOT,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="session")
def pg_db_url() -> PgTestTarget:
    """Return a preflight-checked, explicitly opt-in disposable PG URL."""
    raw_url = _raw_pg_url()
    _validate_target_url(raw_url)
    target = PgTestTarget(url=raw_url)
    asyncio.run(_assert_connected_target(target))
    return target


def _redact_process_output(output: str, target: PgTestTarget) -> str:
    redacted_url = make_url(target.url).render_as_string(hide_password=True)
    return output.replace(target.url, redacted_url)


@pytest.fixture(scope="session")
def migrated_pg_database(pg_db_url: PgTestTarget) -> PgTestTarget:
    """Run the real FastAPI migration chain in a child process.

    ``src.db.env`` reads the module-level settings singleton. The test process
    has already bound that singleton to SQLite via ``tests/conftest.py``, so
    Alembic must be a separate process with its own ``DATABASE_URL``.
    """
    asyncio.run(_assert_fresh_baseline(pg_db_url))
    result = _run_alembic(pg_db_url)
    if result.returncode:
        pytest.fail(
            "Alembic could not migrate the disposable PostgreSQL database. "
            f"stdout:\n{_redact_process_output(result.stdout, pg_db_url)}"
            f"\nstderr:\n{_redact_process_output(result.stderr, pg_db_url)}",
        )

    asyncio.run(_assert_alembic_head(pg_db_url))
    repeat = _run_alembic(pg_db_url)
    if repeat.returncode:
        pytest.fail(
            "Repeated Alembic upgrade failed for the disposable PostgreSQL database. "
            f"stdout:\n{_redact_process_output(repeat.stdout, pg_db_url)}"
            f"\nstderr:\n{_redact_process_output(repeat.stderr, pg_db_url)}",
        )
    asyncio.run(_assert_alembic_head(pg_db_url))
    return pg_db_url


@pytest.fixture
async def pg_session(migrated_pg_database: PgTestTarget) -> AsyncIterator[AsyncSession]:
    """Yield one PostgreSQL repository session and roll back all test rows."""
    engine = create_async_engine(migrated_pg_database.url, pool_pre_ping=True)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
async def pg_session_factory(
    migrated_pg_database: PgTestTarget,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Yield independent PostgreSQL sessions for lifecycle interleaving tests."""
    engine = create_async_engine(migrated_pg_database.url, pool_pre_ping=True)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM cli_session_task_dependencies WHERE user_id = :user_id"),
                {"user_id": "pgtest-lifecycle-owner"},
            )
            await connection.execute(
                text("DELETE FROM cli_session_command_receipts WHERE user_id = :user_id"),
                {"user_id": "pgtest-lifecycle-owner"},
            )
            await connection.execute(
                text("DELETE FROM cli_session_registry_events WHERE user_id = :user_id"),
                {"user_id": "pgtest-lifecycle-owner"},
            )
            await connection.execute(
                text("DELETE FROM cli_session_tasks WHERE user_id = :user_id"),
                {"user_id": "pgtest-lifecycle-owner"},
            )
            await connection.execute(
                text("DELETE FROM cli_session_projects WHERE user_id = :user_id"),
                {"user_id": "pgtest-lifecycle-owner"},
            )
        await engine.dispose()
