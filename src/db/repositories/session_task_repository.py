"""Async repository for the ``cli_session_tasks`` table.

Exposes the primitives the CLI summary middleware / MCP task tools need:

  * :func:`create_task`            — insert one task.
  * :func:`get_task`               — fetch by id (owner-scoped guard).
  * :func:`list_open_tasks`        — MCP ``list_open_tasks`` + task listings.
  * :func:`list_project_tasks`     — full status snapshot for a project.
  * :func:`mark_task_done`         — flip ``open`` -> ``done`` and cascade close
    the parent project via
    :func:`session_project_repository.close_if_all_tasks_done`.

Raw SQL is used so the same code runs against Postgres production and
SQLite tests.

Scoping rule (F2 — see the matching note in
:mod:`src.db.repositories.session_project_repository`): ``user_id`` is
the trust boundary and filters every statement, always. Operations that
name a ``task_id`` / ``project_id`` outright scope on ``user_id`` alone so
the rows survive an OpenCode restart, which mints a new transport
``session_id``. :func:`list_open_tasks` takes an *optional* ``session_id``
— narrows to one namespace when given, spans every session the account
owns when omitted (mirrors ``list_projects``' ``scope`` parameter).
:func:`list_recent_completed` still narrows to one session unconditionally.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.enums import CliSessionStatus
from src.db.repositories import session_project_repository, session_registry_event_repository

TASK_STATUSES: frozenset[str] = frozenset(s.value for s in CliSessionStatus)


@dataclass(frozen=True)
class SessionTaskRow:
    """Snapshot of one ``cli_session_tasks`` row."""

    id: int
    session_id: str
    project_id: int | None
    seq: int
    title: str
    description: str | None
    status: str
    result_note: str | None
    created_at: datetime
    completed_at: datetime | None
    version: int


@dataclass(frozen=True)
class TaskReadiness:
    """Derived direct-dependency state; it is never persisted on the task row."""

    task_id: int
    predecessor_count: int
    unresolved_count: int

    @property
    def ready(self) -> bool:
        return self.unresolved_count == 0


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    raise TypeError(f"cannot coerce {type(value).__name__} to datetime: {value!r}")


def _coerce_optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    return _coerce_datetime(value)


def _row_to_task(row: Any) -> SessionTaskRow:
    return SessionTaskRow(
        id=int(row[0]),
        session_id=row[1] or "",
        project_id=int(row[2]) if row[2] is not None else None,
        seq=int(row[3]) if row[3] is not None else 0,
        title=row[4] or "",
        description=row[5],
        status=row[6] or CliSessionStatus.OPEN.value,
        result_note=row[7],
        created_at=_coerce_datetime(row[8]),
        completed_at=_coerce_optional_datetime(row[9]),
        version=int(row[10]),
    )


_SELECT_COLUMNS = (
    "id, session_id, project_id, seq, title, description, status, result_note, "
    "created_at, completed_at, version"
)


def _validate_status(status: str) -> None:
    if status not in TASK_STATUSES:
        raise ValueError(f"status must be one of {sorted(TASK_STATUSES)}, got {status!r}")


async def create_task(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    title: str,
    project_id: int | None = None,
    seq: int = 0,
    description: str | None = None,
) -> SessionTaskRow:
    """Insert a single task and return the persisted row."""
    if not session_id or not session_id.strip():
        raise ValueError("session_id must be non-empty")
    if not user_id or not user_id.strip():
        raise ValueError("user_id must be non-empty")
    if not title or not title.strip():
        raise ValueError("title must be non-empty")

    result = await session.execute(
        text(
            """
            INSERT INTO cli_session_tasks
                (session_id, user_id, project_id, seq, title, description)
            VALUES (:session_id, :user_id, :project_id, :seq, :title, :description)
            RETURNING id
            """
        ),
        {
            "session_id": session_id,
            "user_id": user_id,
            "project_id": project_id,
            "seq": seq,
            "title": title,
            "description": description,
        },
    )
    new_id = int(result.scalar_one())
    await session.flush()

    row = await get_task(session, task_id=new_id, user_id=user_id)
    if row is None:
        raise RuntimeError(
            f"cli_session_tasks insert succeeded but read-back returned no row for id={new_id}"
        )
    return row


async def get_task(
    session: AsyncSession,
    *,
    task_id: int,
    user_id: str,
    for_update: bool = False,
) -> SessionTaskRow | None:
    """Return the task iff it belongs to ``user_id`` (F2 owner scope).

    Task ids are globally unique (autoincrement PK), so an explicit id
    needs no session to disambiguate it — and closing a task opened in
    yesterday's session has to keep working.
    """
    if not user_id or task_id <= 0:
        return None

    dialect = session.bind.dialect.name if session.bind else ""
    lock_clause = " FOR UPDATE" if for_update and dialect == "postgresql" else ""

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_tasks
            WHERE id = :id
              AND user_id = :user_id
            {lock_clause}
            """
        ),
        {"id": task_id, "user_id": user_id},
    )
    row = result.fetchone()
    return _row_to_task(row) if row is not None else None


async def mark_task_done_if_open(
    session: AsyncSession,
    *,
    task_id: int,
    user_id: str,
    result_note: str | None = None,
) -> SessionTaskRow | None:
    """Transition one open task without performing the project cascade.

    The MCP lifecycle coordinator holds any required project/task locks before
    calling this primitive. Keeping the cascade outside lets one transaction
    serialise the task state and its parent project decision together.
    """
    dialect = session.bind.dialect.name if session.bind else ""
    completed_at_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"

    result = await session.execute(
        text(
            f"""
            UPDATE cli_session_tasks
            SET status = :done_status,
                result_note = COALESCE(:result_note, result_note),
                version = version + 1,
                completed_at = {completed_at_expr}
            WHERE id = :id
              AND user_id = :user_id
              AND status = :open_status
            RETURNING id
            """
        ),
        {
            "id": task_id,
            "user_id": user_id,
            "result_note": result_note,
            "done_status": CliSessionStatus.DONE.value,
            "open_status": CliSessionStatus.OPEN.value,
        },
    )
    updated_id = result.scalar_one_or_none()
    if updated_id is None:
        return await get_task(session, task_id=task_id, user_id=user_id)
    await session.flush()
    return await get_task(session, task_id=int(updated_id), user_id=user_id)


async def dependency_would_cycle(
    session: AsyncSession,
    *,
    task_id: int,
    depends_on_task_id: int,
) -> bool:
    """Return whether ``task_id -> depends_on_task_id`` closes a path back to task."""
    result = await session.execute(
        text(
            """
            WITH RECURSIVE predecessors(task_id) AS (
                SELECT CAST(:depends_on_task_id AS INTEGER)
                UNION
                SELECT dependency.depends_on_task_id
                FROM cli_session_task_dependencies AS dependency
                JOIN predecessors ON dependency.task_id = predecessors.task_id
            )
            SELECT EXISTS(SELECT 1 FROM predecessors WHERE task_id = :task_id)
            """
        ),
        {"task_id": task_id, "depends_on_task_id": depends_on_task_id},
    )
    return bool(result.scalar_one())


async def add_task_dependency(
    session: AsyncSession,
    *,
    task_id: int,
    depends_on_task_id: int,
    project_id: int,
    user_id: str,
) -> bool:
    """Insert an immutable edge; ``False`` means a matching edge already existed."""
    result = await session.execute(
        text(
            """
            INSERT INTO cli_session_task_dependencies
                (task_id, depends_on_task_id, project_id, user_id)
            VALUES (:task_id, :depends_on_task_id, :project_id, :user_id)
            ON CONFLICT (task_id, depends_on_task_id) DO NOTHING
            RETURNING task_id
            """
        ),
        {
            "task_id": task_id,
            "depends_on_task_id": depends_on_task_id,
            "project_id": project_id,
            "user_id": user_id,
        },
    )
    inserted = result.scalar_one_or_none() is not None
    await session.flush()
    return inserted


async def get_task_readiness(
    session: AsyncSession,
    *,
    task_id: int,
    user_id: str,
) -> TaskReadiness:
    result = await session.execute(
        text(
            """
            SELECT dependency.task_id,
                   COUNT(dependency.depends_on_task_id) AS predecessor_count,
                   COALESCE(SUM(CASE WHEN predecessor.status <> :done_status THEN 1 ELSE 0 END), 0)
                       AS unresolved_count
            FROM cli_session_tasks AS task
            LEFT JOIN cli_session_task_dependencies AS dependency
                ON dependency.task_id = task.id AND dependency.user_id = task.user_id
            LEFT JOIN cli_session_tasks AS predecessor
                ON predecessor.id = dependency.depends_on_task_id
            WHERE task.id = :task_id AND task.user_id = :user_id
            GROUP BY dependency.task_id
            """
        ),
        {"task_id": task_id, "user_id": user_id, "done_status": CliSessionStatus.DONE.value},
    )
    row = result.one()
    return TaskReadiness(
        task_id=task_id, predecessor_count=int(row[1]), unresolved_count=int(row[2])
    )


async def list_open_tasks(
    session: AsyncSession,
    *,
    user_id: str,
    session_id: str | None = None,
    project_id: int | None = None,
    limit: int = 50,
) -> Sequence[SessionTaskRow]:
    """List ``status=OPEN`` tasks for ``user_id``, ordered by seq/id.

    ``session_id`` narrows the result to one namespace; ``None`` spans every
    session the account owns (F2, mirrors ``session_project_repository.list_projects``).
    ``user_id`` is the trust boundary in either case — never dropped.
    """
    if not user_id:
        return []

    params: dict[str, Any] = {
        "user_id": user_id,
        "limit": max(1, min(limit, 200)),
        "open_status": CliSessionStatus.OPEN.value,
    }
    filters = ""
    if session_id:
        filters += "AND session_id = :session_id\n              "
        params["session_id"] = session_id
    if project_id is not None:
        filters += "AND project_id = :project_id\n              "
        params["project_id"] = project_id

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_tasks
            WHERE user_id = :user_id
              AND status = :open_status
              {filters}
            ORDER BY seq ASC, id ASC
            LIMIT :limit
            """
        ),
        params,
    )
    return [_row_to_task(row) for row in result.fetchall()]


async def list_project_tasks(
    session: AsyncSession,
    *,
    user_id: str,
    project_id: int,
    limit: int = 100,
) -> Sequence[SessionTaskRow]:
    """Full snapshot for ``project_id``, owner-scoped (F2).

    Spans every session that contributed to the project — resuming work
    after a restart writes new tasks under a fresh ``session_id`` and a
    "full status snapshot" that hid them would be a lie.
    """
    if not user_id or project_id <= 0:
        return []

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_tasks
            WHERE user_id = :user_id
              AND project_id = :project_id
            ORDER BY seq ASC, id ASC
            LIMIT :limit
            """
        ),
        {
            "user_id": user_id,
            "project_id": project_id,
            "limit": max(1, min(limit, 500)),
        },
    )
    return [_row_to_task(row) for row in result.fetchall()]


async def list_recent_completed(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    project_id: int | None = None,
    limit: int = 5,
) -> Sequence[SessionTaskRow]:
    """Most recently completed tasks for the build_context project block."""
    if not session_id or not user_id:
        return []

    params: dict[str, Any] = {
        "session_id": session_id,
        "user_id": user_id,
        "limit": max(1, min(limit, 50)),
        "done_status": CliSessionStatus.DONE.value,
    }
    project_filter = ""
    if project_id is not None:
        project_filter = "AND project_id = :project_id"
        params["project_id"] = project_id

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_tasks
            WHERE session_id = :session_id
              AND user_id = :user_id
              AND status = :done_status
              {project_filter}
            ORDER BY completed_at DESC, id DESC
            LIMIT :limit
            """
        ),
        params,
    )
    return [_row_to_task(row) for row in result.fetchall()]


async def mark_task_done(
    session: AsyncSession,
    *,
    task_id: int,
    user_id: str,
    result_note: str | None = None,
) -> SessionTaskRow | None:
    """Flip ``open`` -> ``done`` and cascade-close the parent project."""
    task = await get_task(session, task_id=task_id, user_id=user_id)
    if task is None:
        return None
    if task.status == CliSessionStatus.DONE.value:
        return task

    completed = await mark_task_done_if_open(
        session,
        task_id=task_id,
        user_id=user_id,
        result_note=result_note,
    )
    if completed is None or completed.status != CliSessionStatus.DONE.value:
        return completed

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

    if task.project_id is not None:
        closed_project = await session_project_repository.close_if_all_tasks_done(
            session,
            project_id=task.project_id,
            user_id=user_id,
        )
        if closed_project is not None:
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

    return completed


async def cancel_task(
    session: AsyncSession,
    *,
    task_id: int,
    user_id: str,
    result_note: str | None = None,
) -> SessionTaskRow | None:
    """Flip ``open`` -> ``cancelled``. Cascades into the parent project.

    No MCP tool reaches this today — ``cancelled`` is reachable only from
    a direct repository caller. Kept in sync with :func:`mark_task_done`
    so the pair cannot drift apart.
    """
    task = await get_task(session, task_id=task_id, user_id=user_id)
    if task is None or task.status != CliSessionStatus.OPEN.value:
        return task

    dialect = session.bind.dialect.name if session.bind else ""
    completed_at_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"

    await session.execute(
        text(
            f"""
            UPDATE cli_session_tasks
            SET status = :cancelled_status,
                result_note = COALESCE(:result_note, result_note),
                version = version + 1,
                completed_at = {completed_at_expr}
            WHERE id = :id
              AND user_id = :user_id
            """
        ),
        {
            "id": task_id,
            "user_id": user_id,
            "result_note": result_note,
            "cancelled_status": CliSessionStatus.CANCELLED.value,
        },
    )
    await session.flush()

    cancelled = await get_task(session, task_id=task_id, user_id=user_id)
    if cancelled is None:
        return None
    await session_registry_event_repository.append_state_event(
        session,
        user_id=user_id,
        aggregate_type="task",
        aggregate_id=cancelled.id,
        aggregate_version=cancelled.version,
        project_id=cancelled.project_id,
        task_id=cancelled.id,
        event_type="task.cancelled",
        payload={
            "from_status": CliSessionStatus.OPEN.value,
            "to_status": CliSessionStatus.CANCELLED.value,
            "result_note_present": result_note is not None,
        },
    )

    if cancelled.project_id is not None:
        closed_project = await session_project_repository.close_if_all_tasks_done(
            session,
            project_id=cancelled.project_id,
            user_id=user_id,
        )
        if closed_project is not None:
            await session_registry_event_repository.append_state_event(
                session,
                user_id=user_id,
                aggregate_type="project",
                aggregate_id=closed_project.id,
                aggregate_version=closed_project.version,
                project_id=closed_project.id,
                task_id=cancelled.id,
                event_type="project.auto_closed",
                payload={
                    "from_status": CliSessionStatus.OPEN.value,
                    "to_status": CliSessionStatus.DONE.value,
                    "reason": "all_tasks_terminal",
                    "trigger_event_type": "task.cancelled",
                },
            )

    return cancelled
