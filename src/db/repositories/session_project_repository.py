"""Async repository for the ``cli_session_projects`` table.

Exposes the CRUD primitives the CLI summary middleware / MCP task tools
need:

  * :func:`create_project` — open a new container for a multi-step goal.
  * :func:`get_project`    — fetch by id (owner-scoped guard).
  * :func:`list_projects`  — index for one session or the whole account.
  * :func:`update_status`  — flip ``open`` -> ``done`` | ``cancelled``.
  * :func:`close_if_all_tasks_done` — domain helper invoked by the task
    repository after ``mark_task_done`` so the project transitions
    deterministically once the last open task closes.

Raw SQL is used so the repository runs equivalently against the
Postgres production target and the SQLite test backend.

Scoping rule (F2 — supersedes the original S12 wording): ``user_id`` is
the trust boundary and every statement filters on it. ``session_id`` is a
*namespace*, not a security control — as :func:`create_project` already
documented, CLI sessions can share an id across users, so filtering reads
on it buys no isolation while silently stranding rows.

Operations that name a ``project_id`` outright therefore scope on
``user_id`` alone: a project outlives the session that opened it and must
stay addressable after an OpenCode restart mints a fresh transport id.
Enumeration (:func:`list_projects`) keeps ``session_id`` as an *optional*
filter so the default view is still the current chat's.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.enums import CliSessionStatus

PROJECT_STATUSES: frozenset[str] = frozenset(s.value for s in CliSessionStatus)


@dataclass(frozen=True)
class SessionProjectRow:
    """Snapshot of one ``cli_session_projects`` row."""

    id: int
    session_id: str
    title: str
    description: str | None
    status: str
    template_ref: str | None
    created_at: datetime
    updated_at: datetime
    version: int


def _coerce_datetime(value: Any) -> datetime:
    """Normalise a timestamp column to ``datetime`` across Postgres + SQLite.

    asyncpg returns ``datetime``; the SQLite test backend returns
    ISO-8601 strings. Coerce here so the dataclass contract holds
    regardless of dialect.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    raise TypeError(f"cannot coerce {type(value).__name__} to datetime: {value!r}")


def _row_to_project(row: Any) -> SessionProjectRow:
    return SessionProjectRow(
        id=int(row[0]),
        session_id=row[1] or "",
        title=row[2] or "",
        description=row[3],
        status=row[4] or CliSessionStatus.OPEN.value,
        template_ref=row[5],
        created_at=_coerce_datetime(row[6]),
        updated_at=_coerce_datetime(row[7]),
        version=int(row[8]),
    )


_SELECT_COLUMNS = (
    "id, session_id, title, description, status, template_ref, created_at, updated_at, version"
)


def _validate_status(status: str) -> None:
    if status not in PROJECT_STATUSES:
        raise ValueError(f"status must be one of {sorted(PROJECT_STATUSES)}, got {status!r}")


async def create_project(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    title: str,
    description: str | None = None,
    template_ref: str | None = None,
) -> SessionProjectRow:
    """Insert a new project for ``session_id`` + ``user_id`` and return it.

    Both keys are required because session_id alone is not a trust
    boundary (CLI sessions can share an id across users). user_id
    carries the OWU identity from the auth gate and is what every
    subsequent read filters on.
    """
    if not session_id or not session_id.strip():
        raise ValueError("session_id must be non-empty")
    if not user_id or not user_id.strip():
        raise ValueError("user_id must be non-empty")
    if not title or not title.strip():
        raise ValueError("title must be non-empty")

    result = await session.execute(
        text(
            """
            INSERT INTO cli_session_projects
                (session_id, user_id, title, description, template_ref)
            VALUES (:session_id, :user_id, :title, :description, :template_ref)
            RETURNING id
            """
        ),
        {
            "session_id": session_id,
            "user_id": user_id,
            "title": title,
            "description": description,
            "template_ref": template_ref,
        },
    )
    new_id = int(result.scalar_one())
    await session.flush()

    row = await get_project(session, project_id=new_id, user_id=user_id)
    if row is None:
        raise RuntimeError(
            f"cli_session_projects insert succeeded but read-back returned no row for id={new_id}"
        )
    return row


async def get_project(
    session: AsyncSession,
    *,
    project_id: int,
    user_id: str,
    for_update: bool = False,
) -> SessionProjectRow | None:
    """Return the project iff it belongs to ``user_id`` (F2 owner scope).

    Deliberately **not** filtered by ``session_id``: the caller named this
    project explicitly, so there is nothing to disambiguate, and the row
    has to stay reachable from the next OpenCode session — which arrives
    under a different transport id.
    """
    if not user_id or project_id <= 0:
        return None

    dialect = session.bind.dialect.name if session.bind else ""
    lock_clause = " FOR UPDATE" if for_update and dialect == "postgresql" else ""

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_projects
            WHERE id = :id AND user_id = :user_id
            {lock_clause}
            """
        ),
        {"id": project_id, "user_id": user_id},
    )
    row = result.fetchone()
    return _row_to_project(row) if row is not None else None


_QUERY_MAX_WORDS: int = 3


def _like_pattern(word: str) -> str:
    """Escape SQL LIKE wildcards in one user-supplied search word.

    Without this, a word containing ``%`` or ``_`` would silently act as a
    SQL wildcard instead of a literal character — used with ``ESCAPE '\\'``
    below.
    """
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def list_projects(
    session: AsyncSession,
    *,
    user_id: str,
    session_id: str | None = None,
    status: str | None = None,
    query: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Sequence[SessionProjectRow]:
    """List ``user_id``'s projects, newest ``updated_at`` first.

    ``session_id`` narrows the result to one namespace; ``None`` spans
    every session the account owns, which is what the recovery path after
    an OpenCode restart needs. ``status`` filters to one state. ``query``
    is space-separated keywords (**at most 3** — extra words are silently
    dropped, not an error, so a runaway caller can't turn this into an
    unbounded query); every keyword must match, case-insensitively,
    somewhere in ``title`` OR ``description`` (AND across keywords, OR
    across the two columns) — the cheap way to find one project by a tag
    or specific string instead of paging through a long ``scope='all'``
    listing.
    """
    if not user_id:
        return []
    if status is not None:
        _validate_status(status)

    params: dict[str, Any] = {
        "user_id": user_id,
        "limit": max(1, min(limit, 200)),
        "offset": max(0, offset),
    }
    filters = ""
    if session_id:
        filters += "AND session_id = :session_id\n              "
        params["session_id"] = session_id
    if status is not None:
        filters += "AND status = :status\n              "
        params["status"] = status
    if query:
        words = query.split()[:_QUERY_MAX_WORDS]
        for i, word in enumerate(words):
            param_name = f"query_word_{i}"
            filters += (
                f"AND (LOWER(title) LIKE LOWER(:{param_name}) ESCAPE '\\' "
                f"OR LOWER(description) LIKE LOWER(:{param_name}) ESCAPE '\\')\n              "
            )
            params[param_name] = _like_pattern(word)

    result = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM cli_session_projects
            WHERE user_id = :user_id
              {filters}
            ORDER BY updated_at DESC, id DESC
            LIMIT :limit OFFSET :offset
            """
        ),
        params,
    )
    return [_row_to_project(row) for row in result.fetchall()]


async def update_status(
    session: AsyncSession,
    *,
    project_id: int,
    user_id: str,
    status: str,
) -> SessionProjectRow | None:
    """Flip the project's status. Returns the refreshed row or ``None``
    if the project belongs to a different user (silent no-op)."""
    _validate_status(status)
    if not user_id or project_id <= 0:
        return None

    dialect = session.bind.dialect.name if session.bind else ""
    updated_at_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"

    result = await session.execute(
        text(
            f"""
            UPDATE cli_session_projects
            SET status = :status, version = version + 1, updated_at = {updated_at_expr}
            WHERE id = :id
              AND user_id = :user_id
            """
        ),
        {
            "id": project_id,
            "user_id": user_id,
            "status": status,
        },
    )
    await session.flush()
    if (result.rowcount or 0) == 0:
        return None
    return await get_project(session, project_id=project_id, user_id=user_id)


async def close_if_all_tasks_done(
    session: AsyncSession,
    *,
    project_id: int,
    user_id: str,
) -> SessionProjectRow | None:
    """Cascade close: when no task under ``project_id`` is ``open``,
    flip the project to ``done``.

    The open-task count spans **every** session, not just the calling
    one. A project resumed after an OpenCode restart collects tasks under
    a second ``session_id``; counting only the caller's namespace would
    see zero open rows and close a project that still has live work in
    it. ``user_id`` filters every step, so no cross-user side effect can
    sneak in through the cascade.
    """
    project = await get_project(session, project_id=project_id, user_id=user_id)
    if project is None or project.status != CliSessionStatus.OPEN.value:
        return None

    open_count = await count_open_tasks(session, project_id=project_id, user_id=user_id)
    if open_count > 0:
        return None

    return await update_status(
        session,
        project_id=project_id,
        user_id=user_id,
        status=CliSessionStatus.DONE.value,
    )


async def count_open_tasks(
    session: AsyncSession,
    *,
    project_id: int,
    user_id: str,
) -> int:
    """Count owner-scoped open children while the caller holds the project lock."""
    result = await session.execute(
        text(
            """
            SELECT COUNT(*)
            FROM cli_session_tasks
            WHERE project_id = :pid
              AND user_id = :user_id
              AND status = :open_status
            """
        ),
        {
            "pid": project_id,
            "user_id": user_id,
            "open_status": CliSessionStatus.OPEN.value,
        },
    )
    return int(result.scalar_one())
