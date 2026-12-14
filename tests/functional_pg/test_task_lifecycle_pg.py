"""PostgreSQL interleaving coverage for MCP task/project lifecycle mutations."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.common.api.mcp import McpJsonRpcRequest
from src.common.enums import CliSessionStatus
from src.common.enums.mcp.tool_name import McpToolName
from src.core.config import settings
from src.db.repositories import (
    session_project_repository,
    session_registry_event_repository,
    session_task_repository,
)
from src.services.api import mcp_service as mcp_module
from src.services.api.mcp.task_lifecycle_service import TaskLifecycleService
from src.services.api.mcp_service import McpService

_OWNER = "pgtest-lifecycle-owner"
_INTRUDER = "pgtest-lifecycle-intruder"
_SESSION_ID = "pgtest-lifecycle-session"


def _response_text(response) -> str:
    assert response is not None
    return "\n".join(
        block["text"] for block in response.result["content"] if block["type"] == "text"
    )


async def _dispatch_mutation(
    session_factory: async_sessionmaker[AsyncSession],
    name: McpToolName,
    arguments: dict[str, object],
):
    request = McpJsonRpcRequest(
        id=1,
        method="tools/call",
        params={"name": str(name), "arguments": arguments},
    )
    async with session_factory() as session:
        response = await McpService().dispatch(request, session)
        await session.commit()
    return response


async def _seed_project(
    session_factory: async_sessionmaker[AsyncSession],
    task_count: int,
) -> tuple[int, list[int]]:
    async with session_factory() as session:
        project = await session_project_repository.create_project(
            session,
            session_id=_SESSION_ID,
            user_id=_OWNER,
            title="Concurrent lifecycle project",
        )
        tasks = [
            await session_task_repository.create_task(
                session,
                session_id=_SESSION_ID,
                user_id=_OWNER,
                project_id=project.id,
                title=f"Task {seq}",
                seq=seq,
            )
            for seq in range(1, task_count + 1)
        ]
        await session.commit()
    return project.id, [task.id for task in tasks]


async def _complete_task(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: int,
):
    async with session_factory() as session:
        result = await TaskLifecycleService().mark_task_done(
            session,
            task_id=task_id,
            user_id=_OWNER,
            result_note=None,
        )
        await session.commit()
    return result


@pytest.mark.asyncio
async def test_concurrent_final_completions_close_project_once(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    project_id, task_ids = await _seed_project(pg_session_factory, task_count=2)
    barrier = asyncio.Barrier(2)

    async def complete_after_barrier(task_id: int):
        await barrier.wait()
        return await _complete_task(pg_session_factory, task_id)

    results = await asyncio.gather(*(complete_after_barrier(task_id) for task_id in task_ids))

    assert all(result.error is None for result in results)
    assert sum(result.auto_closed for result in results) == 1
    async with pg_session_factory() as session:
        project = await session_project_repository.get_project(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
        tasks = await session_task_repository.list_project_tasks(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
    assert project is not None
    assert project.status == CliSessionStatus.DONE.value
    assert {task.status for task in tasks} == {CliSessionStatus.DONE.value}


@pytest.mark.asyncio
async def test_create_and_final_completion_never_leave_done_project_with_open_task(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    project_id, (task_id,) = await _seed_project(pg_session_factory, task_count=1)
    barrier = asyncio.Barrier(2)

    async def complete_after_barrier():
        await barrier.wait()
        return await _complete_task(pg_session_factory, task_id)

    async def create_after_barrier():
        await barrier.wait()
        async with pg_session_factory() as session:
            result = await TaskLifecycleService().create_task(
                session,
                session_id=_SESSION_ID,
                user_id=_OWNER,
                title="Racing task",
                project_id=project_id,
                seq=2,
                description=None,
            )
            await session.commit()
        return result

    completed, created = await asyncio.gather(complete_after_barrier(), create_after_barrier())

    assert completed.error is None
    async with pg_session_factory() as session:
        project = await session_project_repository.get_project(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
        tasks = await session_task_repository.list_project_tasks(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
    assert project is not None
    if created.task is not None:
        assert created.error is None
        assert project.status == CliSessionStatus.OPEN.value
        assert any(task.status == CliSessionStatus.OPEN.value for task in tasks)
    else:
        assert created.error == f"Project #{project_id} is closed."
        assert project.status == CliSessionStatus.DONE.value
        assert all(task.status == CliSessionStatus.DONE.value for task in tasks)


@pytest.mark.asyncio
async def test_terminal_parent_rejects_new_task(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    project_id, _ = await _seed_project(pg_session_factory, task_count=0)
    async with pg_session_factory() as session:
        closed = await TaskLifecycleService().close_project(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
        await session.commit()
    assert closed.error is None

    async with pg_session_factory() as session:
        created = await TaskLifecycleService().create_task(
            session,
            session_id=_SESSION_ID,
            user_id=_OWNER,
            title="Forbidden task",
            project_id=project_id,
            seq=1,
            description=None,
        )
        await session.commit()
    assert created.task is None
    assert created.error == f"Project #{project_id} is closed."


@pytest.mark.asyncio
async def test_lifecycle_mutations_remain_owner_scoped(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    project_id, (task_id,) = await _seed_project(pg_session_factory, task_count=1)
    async with pg_session_factory() as session:
        service = TaskLifecycleService()
        created = await service.create_task(
            session,
            session_id=_SESSION_ID,
            user_id=_INTRUDER,
            title="Intruder task",
            project_id=project_id,
            seq=2,
            description=None,
        )
        completed = await service.mark_task_done(
            session,
            task_id=task_id,
            user_id=_INTRUDER,
            result_note=None,
        )
        closed = await service.close_project(
            session,
            project_id=project_id,
            user_id=_INTRUDER,
        )
    assert created.error == f"Project #{project_id} not found."
    assert completed.error == f"Task #{task_id} not found."
    assert closed.error == f"Project #{project_id} not found."

    async with pg_session_factory() as session:
        project = await session_project_repository.get_project(
            session,
            project_id=project_id,
            user_id=_OWNER,
        )
        task = await session_task_repository.get_task(
            session,
            task_id=task_id,
            user_id=_OWNER,
        )
    assert project is not None
    assert project.status == CliSessionStatus.OPEN.value
    assert task is not None
    assert task.status == CliSessionStatus.OPEN.value


@pytest.mark.asyncio
async def test_post_write_mcp_failure_rolls_back_postgresql_mutation(
    pg_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raise_after_write(_: str):
        raise RuntimeError("injected post-write failure")

    monkeypatch.setattr(settings, "cli_tasks_enabled", True)
    monkeypatch.setattr(mcp_module, "_ok", raise_after_write)
    request = McpJsonRpcRequest(
        id=1,
        method="tools/call",
        params={
            "name": str(McpToolName.CREATE_PROJECT),
            "arguments": {
                "session_id": _SESSION_ID,
                "user_id": _OWNER,
                "title": "must roll back",
            },
        },
    )

    async with pg_session_factory() as session:
        response = await McpService().dispatch(request, session)
        assert response is not None
        assert response.result["isError"] is True
        await session.commit()

    async with pg_session_factory() as session:
        projects = await session_project_repository.list_projects(session, user_id=_OWNER)
    assert not [project for project in projects if project.title == "must roll back"]


@pytest.mark.asyncio
async def test_concurrent_keyed_create_project_and_task_replay_once(
    pg_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "cli_tasks_enabled", True)
    barrier = asyncio.Barrier(2)

    async def create_project_after_barrier():
        await barrier.wait()
        return await _dispatch_mutation(
            pg_session_factory,
            McpToolName.CREATE_PROJECT,
            {
                "session_id": _SESSION_ID,
                "user_id": _OWNER,
                "title": "Concurrent idempotent project",
                "idempotency_key": "concurrent-project-key",
            },
        )

    project_responses = await asyncio.gather(
        create_project_after_barrier(), create_project_after_barrier()
    )
    project_texts = [_response_text(response) for response in project_responses]
    assert project_texts[0] == project_texts[1]
    project_id = int(project_texts[0].split("#")[1].split(" ")[0])

    task_barrier = asyncio.Barrier(2)

    async def create_task_after_barrier():
        await task_barrier.wait()
        return await _dispatch_mutation(
            pg_session_factory,
            McpToolName.CREATE_TASK,
            {
                "session_id": _SESSION_ID,
                "user_id": _OWNER,
                "project_id": project_id,
                "title": "Concurrent idempotent task",
                "idempotency_key": "concurrent-task-key",
            },
        )

    task_responses = await asyncio.gather(create_task_after_barrier(), create_task_after_barrier())
    task_texts = [_response_text(response) for response in task_responses]
    assert task_texts[0] == task_texts[1]

    async with pg_session_factory() as session:
        project_count = await session.scalar(
            text("SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :user_id"),
            {"user_id": _OWNER},
        )
        task_count = await session.scalar(
            text("SELECT COUNT(*) FROM cli_session_tasks WHERE user_id = :user_id"),
            {"user_id": _OWNER},
        )
        receipt_count = await session.scalar(
            text("SELECT COUNT(*) FROM cli_session_command_receipts WHERE user_id = :user_id"),
            {"user_id": _OWNER},
        )
        event_count = await session.scalar(
            text("SELECT COUNT(*) FROM cli_session_registry_events WHERE user_id = :user_id"),
            {"user_id": _OWNER},
        )
    assert project_count == 1
    assert task_count == 1
    assert receipt_count == 2
    assert event_count == 2


@pytest.mark.asyncio
async def test_generic_event_is_unversioned_and_owner_scoped(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    project_id, _ = await _seed_project(pg_session_factory, task_count=0)
    async with pg_session_factory() as session:
        result = await TaskLifecycleService().record_work_event(
            session,
            user_id=_OWNER,
            project_id=project_id,
            task_id=None,
            event_type="evidence",
            payload={"summary": "PostgreSQL generic event verified."},
            artifact_uri="https://example.test/evidence",
            artifact_sha256="a" * 64,
        )
        await session.commit()
    assert result.error is None
    assert result.event_ids

    async with pg_session_factory() as session:
        events = await session_registry_event_repository.list_related_events(
            session,
            user_id=_OWNER,
            project_id=project_id,
            task_id=None,
            event_type="evidence",
            limit=2,
        )
        intruder_events = await session_registry_event_repository.list_related_events(
            session,
            user_id=_INTRUDER,
            project_id=project_id,
            task_id=None,
            event_type=None,
            limit=2,
        )
    assert len(events) == 1
    assert events[0].payload["summary"] == "PostgreSQL generic event verified."
    assert not intruder_events


@pytest.mark.asyncio
async def test_dependency_blocks_completion_until_predecessor_done(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, task_ids = await _seed_project(pg_session_factory, task_count=2)
    async with pg_session_factory() as session:
        service = TaskLifecycleService()
        dependency = await service.add_task_dependency(
            session,
            task_id=task_ids[1],
            depends_on_task_id=task_ids[0],
            user_id=_OWNER,
        )
        blocked = await service.mark_task_done(
            session, task_id=task_ids[1], user_id=_OWNER, result_note=None
        )
        completed = await service.mark_task_done(
            session, task_id=task_ids[0], user_id=_OWNER, result_note=None
        )
        unblocked = await service.mark_task_done(
            session, task_id=task_ids[1], user_id=_OWNER, result_note=None
        )
        await session.commit()
    assert dependency.error is None
    assert blocked.error is not None
    assert "blocked" in blocked.error
    assert completed.error is None
    assert unblocked.error is None
