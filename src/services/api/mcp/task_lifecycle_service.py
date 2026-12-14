"""Atomic MCP project/task lifecycle operations."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from src.common.enums import CliSessionStatus
from src.db.repositories import (
    session_project_repository,
    session_registry_event_repository,
    session_task_repository,
)
from src.interfaces.mcp.i_task_lifecycle_service import (
    ITaskLifecycleService,
    TaskLifecycleResult,
)


class TaskLifecycleService(ITaskLifecycleService):
    """Serialise project-scoped mutations through the parent project row."""

    @asynccontextmanager
    async def _transaction(self, session: AsyncSession) -> AsyncGenerator[None, None]:
        """Join the request transaction or isolate an existing caller scope."""
        if not session.in_transaction():
            yield
            return

        async with session.begin_nested():
            yield

    async def create_project(
        self,
        session: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        title: str,
        description: str | None,
        template_ref: str | None,
    ) -> TaskLifecycleResult:
        async with self._transaction(session):
            project = await session_project_repository.create_project(
                session,
                session_id=session_id,
                user_id=user_id,
                title=title,
                description=description,
                template_ref=template_ref,
            )
            event_id = await session_registry_event_repository.append_state_event(
                session,
                user_id=user_id,
                aggregate_type="project",
                aggregate_id=project.id,
                aggregate_version=project.version,
                project_id=project.id,
                task_id=None,
                event_type="project.created",
                payload={"status": CliSessionStatus.OPEN.value},
            )
            return TaskLifecycleResult(project=project, event_ids=(event_id,))

    async def create_task(
        self,
        session: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        title: str,
        project_id: int | None,
        seq: int,
        description: str | None,
    ) -> TaskLifecycleResult:
        async with self._transaction(session):
            if project_id is not None:
                project = await session_project_repository.get_project(
                    session,
                    project_id=project_id,
                    user_id=user_id,
                    for_update=True,
                )
                if project is None:
                    return TaskLifecycleResult(error=f"Project #{project_id} not found.")
                if project.status != CliSessionStatus.OPEN.value:
                    return TaskLifecycleResult(error=f"Project #{project_id} is closed.")

            task = await session_task_repository.create_task(
                session,
                session_id=session_id,
                user_id=user_id,
                title=title,
                project_id=project_id,
                seq=seq,
                description=description,
            )
            event_id = await session_registry_event_repository.append_state_event(
                session,
                user_id=user_id,
                aggregate_type="task",
                aggregate_id=task.id,
                aggregate_version=task.version,
                project_id=task.project_id,
                task_id=task.id,
                event_type="task.created",
                payload={"status": CliSessionStatus.OPEN.value, "seq": task.seq},
            )
            return TaskLifecycleResult(task=task, event_ids=(event_id,))

    async def mark_task_done(
        self,
        session: AsyncSession,
        *,
        task_id: int,
        user_id: str,
        result_note: str | None,
    ) -> TaskLifecycleResult:
        async with self._transaction(session):
            event_ids: list[int] = []
            task = await session_task_repository.get_task(
                session,
                task_id=task_id,
                user_id=user_id,
            )
            if task is None:
                return TaskLifecycleResult(error=f"Task #{task_id} not found.")

            if task.project_id is not None:
                await session_project_repository.get_project(
                    session,
                    project_id=task.project_id,
                    user_id=user_id,
                    for_update=True,
                )

            task = await session_task_repository.get_task(
                session,
                task_id=task_id,
                user_id=user_id,
                for_update=True,
            )
            if task is None:
                return TaskLifecycleResult(error=f"Task #{task_id} not found.")
            if task.status == CliSessionStatus.DONE.value:
                return TaskLifecycleResult(task=task)
            if task.status != CliSessionStatus.OPEN.value:
                return TaskLifecycleResult(error=f"Task #{task_id} is cancelled.")

            readiness = await session_task_repository.get_task_readiness(
                session, task_id=task.id, user_id=user_id
            )
            if not readiness.ready:
                return TaskLifecycleResult(
                    error=(
                        f"Task #{task_id} is blocked by {readiness.unresolved_count} "
                        "unfinished prerequisite(s)."
                    )
                )

            completed = await session_task_repository.mark_task_done_if_open(
                session,
                task_id=task.id,
                user_id=user_id,
                result_note=result_note,
            )
            if completed is None:
                return TaskLifecycleResult(error=f"Task #{task_id} not found.")
            event_ids.append(
                await session_registry_event_repository.append_state_event(
                    session,
                    user_id=user_id,
                    aggregate_type="task",
                    aggregate_id=completed.id,
                    aggregate_version=completed.version,
                    project_id=completed.project_id,
                    task_id=completed.id,
                    event_type="task.completed",
                    payload={
                        "from_status": CliSessionStatus.OPEN.value,
                        "to_status": CliSessionStatus.DONE.value,
                        "result_note_present": result_note is not None,
                    },
                )
            )

            auto_closed = False
            closed_project = None
            if completed.project_id is not None:
                closed_project = await session_project_repository.close_if_all_tasks_done(
                    session,
                    project_id=completed.project_id,
                    user_id=user_id,
                )
                auto_closed = closed_project is not None
                if closed_project is not None:
                    event_ids.append(
                        await session_registry_event_repository.append_state_event(
                            session,
                            user_id=user_id,
                            aggregate_type="project",
                            aggregate_id=closed_project.id,
                            aggregate_version=closed_project.version,
                            project_id=closed_project.id,
                            task_id=completed.id,
                            event_type="project.auto_closed",
                            payload={
                                "from_status": CliSessionStatus.OPEN.value,
                                "to_status": CliSessionStatus.DONE.value,
                                "reason": "all_tasks_terminal",
                                "trigger_event_type": "task.completed",
                            },
                        )
                    )

            return TaskLifecycleResult(
                task=completed,
                project=closed_project,
                auto_closed=auto_closed,
                event_ids=tuple(event_ids),
            )

    async def add_task_dependency(
        self,
        session: AsyncSession,
        *,
        task_id: int,
        depends_on_task_id: int,
        user_id: str,
    ) -> TaskLifecycleResult:
        if task_id == depends_on_task_id:
            return TaskLifecycleResult(error="A task cannot depend on itself.")
        async with self._transaction(session):
            dependent = await session_task_repository.get_task(
                session, task_id=task_id, user_id=user_id
            )
            if dependent is None:
                return TaskLifecycleResult(error=f"Task #{task_id} not found.")
            if dependent.project_id is None:
                return TaskLifecycleResult(error="Dependencies require tasks in the same project.")
            project = await session_project_repository.get_project(
                session, project_id=dependent.project_id, user_id=user_id, for_update=True
            )
            if project is None:
                return TaskLifecycleResult(error=f"Project #{dependent.project_id} not found.")
            first_id, second_id = sorted((task_id, depends_on_task_id))
            first = await session_task_repository.get_task(
                session, task_id=first_id, user_id=user_id, for_update=True
            )
            second = await session_task_repository.get_task(
                session, task_id=second_id, user_id=user_id, for_update=True
            )
            if first is None or second is None:
                return TaskLifecycleResult(error=f"Task #{depends_on_task_id} not found.")
            dependent = first if first.id == task_id else second
            predecessor = second if dependent is first else first
            if predecessor.project_id != dependent.project_id:
                return TaskLifecycleResult(error="Dependencies require tasks in the same project.")
            if (
                dependent.status != CliSessionStatus.OPEN.value
                or project.status != CliSessionStatus.OPEN.value
            ):
                return TaskLifecycleResult(
                    error="Dependencies can only be added to an open task in an open project."
                )
            if await session_task_repository.dependency_would_cycle(
                session, task_id=task_id, depends_on_task_id=depends_on_task_id
            ):
                return TaskLifecycleResult(error="Dependency would create a cycle.")
            await session_task_repository.add_task_dependency(
                session,
                task_id=task_id,
                depends_on_task_id=depends_on_task_id,
                project_id=dependent.project_id,
                user_id=user_id,
            )
            return TaskLifecycleResult(task=dependent)

    async def close_project(
        self,
        session: AsyncSession,
        *,
        project_id: int,
        user_id: str,
    ) -> TaskLifecycleResult:
        async with self._transaction(session):
            project = await session_project_repository.get_project(
                session,
                project_id=project_id,
                user_id=user_id,
                for_update=True,
            )
            if project is None:
                return TaskLifecycleResult(error=f"Project #{project_id} not found.")
            if project.status == CliSessionStatus.CANCELLED.value:
                return TaskLifecycleResult(error=f"Project #{project_id} is cancelled.")
            if project.status == CliSessionStatus.DONE.value:
                return TaskLifecycleResult(project=project)

            open_task_count = await session_project_repository.count_open_tasks(
                session,
                project_id=project_id,
                user_id=user_id,
            )

            closed = await session_project_repository.update_status(
                session,
                project_id=project_id,
                user_id=user_id,
                status=CliSessionStatus.DONE.value,
            )
            if closed is None:
                return TaskLifecycleResult(error=f"Project #{project_id} not found.")
            event_id = await session_registry_event_repository.append_state_event(
                session,
                user_id=user_id,
                aggregate_type="project",
                aggregate_id=closed.id,
                aggregate_version=closed.version,
                project_id=closed.id,
                task_id=None,
                event_type="project.closed",
                payload={
                    "from_status": CliSessionStatus.OPEN.value,
                    "to_status": CliSessionStatus.DONE.value,
                    "reason": "manual",
                    "open_task_count": open_task_count,
                },
            )
            return TaskLifecycleResult(project=closed, event_ids=(event_id,))

    async def record_work_event(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        project_id: int | None,
        task_id: int | None,
        event_type: str,
        payload: dict[str, object],
        artifact_uri: str | None,
        artifact_sha256: str | None,
    ) -> TaskLifecycleResult:
        if (project_id is None) == (task_id is None):
            return TaskLifecycleResult(error="provide exactly one project_id or task_id.")
        async with self._transaction(session):
            if task_id is not None:
                task = await session_task_repository.get_task(
                    session, task_id=task_id, user_id=user_id
                )
                if task is None:
                    return TaskLifecycleResult(error=f"Task #{task_id} not found.")
                event_id = await session_registry_event_repository.append_generic_event(
                    session,
                    user_id=user_id,
                    aggregate_type="task",
                    aggregate_id=task.id,
                    project_id=task.project_id,
                    task_id=task.id,
                    event_type=event_type,
                    payload=payload,
                    artifact_uri=artifact_uri,
                    artifact_sha256=artifact_sha256,
                )
                return TaskLifecycleResult(task=task, event_ids=(event_id,))
            project = await session_project_repository.get_project(
                session, project_id=project_id, user_id=user_id
            )
            if project is None:
                return TaskLifecycleResult(error=f"Project #{project_id} not found.")
            event_id = await session_registry_event_repository.append_generic_event(
                session,
                user_id=user_id,
                aggregate_type="project",
                aggregate_id=project.id,
                project_id=project.id,
                task_id=None,
                event_type=event_type,
                payload=payload,
                artifact_uri=artifact_uri,
                artifact_sha256=artifact_sha256,
            )
            return TaskLifecycleResult(project=project, event_ids=(event_id,))
