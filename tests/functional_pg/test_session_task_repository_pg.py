"""PostgreSQL-only coverage for the FastAPI-owned session task registry."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.enums import CliSessionStatus
from src.db.repositories import session_project_repository, session_task_repository

_USER_ID = "pgtest-owner"


async def _create_project_and_task(session: AsyncSession):
    project = await session_project_repository.create_project(
        session,
        session_id="pgtest-session-one",
        user_id=_USER_ID,
        title="PostgreSQL registry test",
    )
    task = await session_task_repository.create_task(
        session,
        session_id="pgtest-session-one",
        user_id=_USER_ID,
        project_id=project.id,
        title="Verify PostgreSQL behavior",
        seq=1,
    )
    return project, task


@pytest.mark.asyncio
async def test_task_create_and_completion_use_postgresql_defaults(pg_session: AsyncSession) -> None:
    project, task = await _create_project_and_task(pg_session)

    completed = await session_task_repository.mark_task_done(
        pg_session,
        task_id=task.id,
        user_id=_USER_ID,
        result_note="PostgreSQL NOW() branch",
    )

    assert completed is not None
    assert completed.completed_at is not None
    assert completed.status == CliSessionStatus.DONE.value
    closed_project = await session_project_repository.get_project(
        pg_session,
        project_id=project.id,
        user_id=_USER_ID,
    )
    assert closed_project is not None
    assert closed_project.status == CliSessionStatus.DONE.value


@pytest.mark.asyncio
async def test_cancel_task_uses_postgresql_completion_timestamp(pg_session: AsyncSession) -> None:
    _, task = await _create_project_and_task(pg_session)

    cancelled = await session_task_repository.cancel_task(
        pg_session,
        task_id=task.id,
        user_id=_USER_ID,
        result_note="Cancelled by PostgreSQL test",
    )

    assert cancelled is not None
    assert cancelled.status == CliSessionStatus.CANCELLED.value
    assert cancelled.completed_at is not None


@pytest.mark.asyncio
async def test_status_check_constraint_rejects_invalid_value(pg_session: AsyncSession) -> None:
    _, task = await _create_project_and_task(pg_session)

    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text("UPDATE cli_session_tasks SET status = 'invalid' WHERE id = :id"),
            {"id": task.id},
        )


@pytest.mark.asyncio
async def test_project_delete_nulls_task_parent(pg_session: AsyncSession) -> None:
    project, task = await _create_project_and_task(pg_session)

    await pg_session.execute(
        text("DELETE FROM cli_session_projects WHERE id = :id"),
        {"id": project.id},
    )
    fetched = await session_task_repository.get_task(
        pg_session,
        task_id=task.id,
        user_id=_USER_ID,
    )

    assert fetched is not None
    assert fetched.project_id is None


@pytest.mark.asyncio
async def test_owner_scope_survives_later_session(pg_session: AsyncSession) -> None:
    project, task = await _create_project_and_task(pg_session)

    resumed_tasks = await session_task_repository.list_project_tasks(
        pg_session,
        project_id=project.id,
        user_id=_USER_ID,
    )
    intruder = await session_task_repository.get_task(
        pg_session,
        task_id=task.id,
        user_id="pgtest-intruder",
    )

    assert [row.id for row in resumed_tasks] == [task.id]
    assert intruder is None
