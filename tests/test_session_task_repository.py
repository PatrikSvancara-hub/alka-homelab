"""Unit coverage for session_project_repository + session_task_repository.

Phase 2 of plan_session_continuity.md — explicit task / project tracking
backed by the ``cli_session_projects`` / ``cli_session_tasks`` tables.

The isolation guard is the most critical property. Since F2 the boundary
is ``user_id``, not ``session_id``: one account can never observe
another's rows, while its own rows stay reachable from a later session —
an OpenCode restart mints a new transport id and used to strand them.
Both halves are verified end-to-end here.
"""

from __future__ import annotations

import pytest

from src.common.enums import CliSessionStatus
from src.db.repositories import (
    session_project_repository,
    session_task_repository,
)


@pytest.mark.asyncio
async def test_create_and_fetch_project(db_session) -> None:
    row = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="Run Maven test suite",
        description="13 suites per OWU template",
        template_ref="fa3e4813-4ad0-41fd-836b-24809108d368",
    )
    assert row.id > 0
    assert row.session_id == "sess-A"
    assert row.title == "Run Maven test suite"
    assert row.description == "13 suites per OWU template"
    assert row.template_ref == "fa3e4813-4ad0-41fd-836b-24809108d368"
    assert row.status == CliSessionStatus.OPEN.value

    fetched = await session_project_repository.get_project(
        db_session,
        project_id=row.id,
        user_id="user-A",
    )
    assert fetched is not None
    assert fetched.id == row.id


@pytest.mark.asyncio
async def test_get_project_cross_user_returns_none(db_session) -> None:
    """Ownership guard — user_id is the trust boundary."""
    row = await session_project_repository.create_project(
        db_session,
        session_id="sess-owner",
        user_id="user-owner",
        title="Confidential",
    )
    leaked = await session_project_repository.get_project(
        db_session,
        project_id=row.id,
        user_id="user-intruder",
    )
    assert leaked is None


@pytest.mark.asyncio
async def test_list_projects_filters_by_session_and_status(db_session) -> None:
    p_open = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="open-1",
    )
    p_other = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="open-2",
    )
    await session_project_repository.create_project(
        db_session,
        session_id="sess-B",
        user_id="user-A",
        title="other-session",
    )
    await session_project_repository.update_status(
        db_session,
        project_id=p_other.id,
        user_id="user-A",
        status=CliSessionStatus.DONE.value,
    )

    open_only = await session_project_repository.list_projects(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        status=CliSessionStatus.OPEN.value,
    )
    assert {p.id for p in open_only} == {p_open.id}

    all_sess_a = await session_project_repository.list_projects(
        db_session,
        session_id="sess-A",
        user_id="user-A",
    )
    assert {p.id for p in all_sess_a} == {p_open.id, p_other.id}

    sess_b = await session_project_repository.list_projects(
        db_session,
        session_id="sess-B",
        user_id="user-A",
    )
    assert len(sess_b) == 1
    assert sess_b[0].session_id == "sess-B"


@pytest.mark.asyncio
async def test_create_task_with_project_and_standalone(db_session) -> None:
    project = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="parent",
    )

    in_project = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="step 1",
        project_id=project.id,
        seq=1,
    )
    standalone = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="standalone",
    )

    assert in_project.project_id == project.id
    assert in_project.seq == 1
    assert in_project.status == CliSessionStatus.OPEN.value
    assert standalone.project_id is None
    assert standalone.seq == 0


@pytest.mark.asyncio
async def test_list_open_tasks_ordered_by_seq_then_id(db_session) -> None:
    await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="third",
        seq=3,
    )
    await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="first",
        seq=1,
    )
    await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="second",
        seq=2,
    )

    rows = await session_task_repository.list_open_tasks(
        db_session,
        session_id="sess-A",
        user_id="user-A",
    )
    assert [r.title for r in rows] == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_list_open_tasks_isolation(db_session) -> None:
    """S12 — list_open never leaks across sessions."""
    await session_task_repository.create_task(
        db_session,
        session_id="sess-owner",
        user_id="user-owner",
        title="mine",
    )
    intruder = await session_task_repository.list_open_tasks(
        db_session,
        session_id="sess-intruder",
        user_id="user-intruder",
    )
    assert intruder == []


@pytest.mark.asyncio
async def test_mark_task_done_cascades_close_project(db_session) -> None:
    project = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="cascading",
    )
    t1 = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="t1",
        project_id=project.id,
        seq=1,
    )
    t2 = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="t2",
        project_id=project.id,
        seq=2,
    )

    await session_task_repository.mark_task_done(
        db_session,
        task_id=t1.id,
        user_id="user-A",
        result_note="green",
    )
    p_mid = await session_project_repository.get_project(
        db_session,
        project_id=project.id,
        user_id="user-A",
    )
    assert p_mid is not None and p_mid.status == CliSessionStatus.OPEN.value

    closed = await session_task_repository.mark_task_done(
        db_session,
        task_id=t2.id,
        user_id="user-A",
    )
    assert closed is not None and closed.status == CliSessionStatus.DONE.value
    p_final = await session_project_repository.get_project(
        db_session,
        project_id=project.id,
        user_id="user-A",
    )
    assert p_final is not None and p_final.status == CliSessionStatus.DONE.value


@pytest.mark.asyncio
async def test_mark_task_done_cross_user_returns_none(db_session) -> None:
    """Ownership guard — a task is invisible to another account."""
    task = await session_task_repository.create_task(
        db_session,
        session_id="sess-owner",
        user_id="user-owner",
        title="mine",
    )
    leaked = await session_task_repository.mark_task_done(
        db_session,
        task_id=task.id,
        user_id="user-intruder",
    )
    assert leaked is None

    still_open = await session_task_repository.get_task(
        db_session,
        task_id=task.id,
        user_id="user-owner",
    )
    assert still_open is not None and still_open.status == CliSessionStatus.OPEN.value


@pytest.mark.asyncio
async def test_mark_task_done_idempotent(db_session) -> None:
    task = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="once",
    )
    first = await session_task_repository.mark_task_done(
        db_session,
        task_id=task.id,
        user_id="user-A",
        result_note="ok",
    )
    second = await session_task_repository.mark_task_done(
        db_session,
        task_id=task.id,
        user_id="user-A",
    )
    assert first is not None and first.status == CliSessionStatus.DONE.value
    assert second is not None and second.status == CliSessionStatus.DONE.value
    assert second.result_note == "ok"


@pytest.mark.asyncio
async def test_list_recent_completed_orders_by_completion(db_session) -> None:
    t1 = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="t1",
    )
    t2 = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="t2",
    )
    t3 = await session_task_repository.create_task(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="t3",
    )
    await session_task_repository.mark_task_done(
        db_session,
        task_id=t1.id,
        user_id="user-A",
    )
    await session_task_repository.mark_task_done(
        db_session,
        task_id=t2.id,
        user_id="user-A",
    )
    await session_task_repository.mark_task_done(
        db_session,
        task_id=t3.id,
        user_id="user-A",
    )

    recent = await session_task_repository.list_recent_completed(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        limit=5,
    )
    assert recent[0].id == t3.id


@pytest.mark.asyncio
async def test_status_validation(db_session) -> None:
    project = await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="x",
    )
    with pytest.raises(ValueError):
        await session_project_repository.update_status(
            db_session,
            project_id=project.id,
            user_id="user-A",
            status="invalid-status",
        )


@pytest.mark.asyncio
async def test_project_reachable_from_a_later_session(db_session) -> None:
    """The regression this whole change exists for.

    OpenCode reopened via ``/sessions`` arrives under a fresh transport
    id. Before F2 every read filtered on ``session_id``, so the project
    created in the previous run was unreachable — ``get_project`` returned
    None and the model could not recover its own work.
    """
    project = await session_project_repository.create_project(
        db_session,
        session_id="opencode-d0e1b195af29bd4ede1b0cef",
        user_id="user-A",
        title="Maven suite",
    )
    task = await session_task_repository.create_task(
        db_session,
        session_id="opencode-d0e1b195af29bd4ede1b0cef",
        user_id="user-A",
        title="step 1",
        project_id=project.id,
        seq=1,
    )

    found = await session_project_repository.get_project(
        db_session,
        project_id=project.id,
        user_id="user-A",
    )
    assert found is not None and found.id == project.id

    rows = await session_task_repository.list_project_tasks(
        db_session,
        user_id="user-A",
        project_id=project.id,
    )
    assert [r.id for r in rows] == [task.id]

    closed = await session_task_repository.mark_task_done(
        db_session,
        task_id=task.id,
        user_id="user-A",
    )
    assert closed is not None and closed.status == CliSessionStatus.DONE.value


@pytest.mark.asyncio
async def test_list_project_tasks_spans_sessions(db_session) -> None:
    """A resumed project collects tasks under a second session_id — the
    "full status snapshot" must show both."""
    project = await session_project_repository.create_project(
        db_session,
        session_id="sess-first",
        user_id="user-A",
        title="two-run project",
    )
    t1 = await session_task_repository.create_task(
        db_session,
        session_id="sess-first",
        user_id="user-A",
        title="from run 1",
        project_id=project.id,
        seq=1,
    )
    t2 = await session_task_repository.create_task(
        db_session,
        session_id="sess-second",
        user_id="user-A",
        title="from run 2",
        project_id=project.id,
        seq=2,
    )

    rows = await session_task_repository.list_project_tasks(
        db_session,
        user_id="user-A",
        project_id=project.id,
    )
    assert [r.id for r in rows] == [t1.id, t2.id]


@pytest.mark.asyncio
async def test_cascade_close_counts_tasks_from_every_session(db_session) -> None:
    """Cascade must not fire while another session still has open work.

    Counting open tasks per-session would see zero in ``sess-second``
    after its own task closed and close a project that ``sess-first``
    still has live work in.
    """
    project = await session_project_repository.create_project(
        db_session,
        session_id="sess-first",
        user_id="user-A",
        title="split across runs",
    )
    first = await session_task_repository.create_task(
        db_session,
        session_id="sess-first",
        user_id="user-A",
        title="still open",
        project_id=project.id,
        seq=1,
    )
    second = await session_task_repository.create_task(
        db_session,
        session_id="sess-second",
        user_id="user-A",
        title="closed in run 2",
        project_id=project.id,
        seq=2,
    )

    await session_task_repository.mark_task_done(db_session, task_id=second.id, user_id="user-A")
    mid = await session_project_repository.get_project(
        db_session, project_id=project.id, user_id="user-A"
    )
    assert mid is not None and mid.status == CliSessionStatus.OPEN.value

    await session_task_repository.mark_task_done(db_session, task_id=first.id, user_id="user-A")
    final = await session_project_repository.get_project(
        db_session, project_id=project.id, user_id="user-A"
    )
    assert final is not None and final.status == CliSessionStatus.DONE.value


@pytest.mark.asyncio
async def test_list_projects_scope_all_spans_sessions(db_session) -> None:
    p_old = await session_project_repository.create_project(
        db_session,
        session_id="sess-old",
        user_id="user-A",
        title="from a previous run",
    )
    p_new = await session_project_repository.create_project(
        db_session,
        session_id="sess-new",
        user_id="user-A",
        title="from this run",
    )
    await session_project_repository.create_project(
        db_session,
        session_id="sess-new",
        user_id="user-B",
        title="someone else's",
    )

    scoped = await session_project_repository.list_projects(
        db_session, user_id="user-A", session_id="sess-new"
    )
    assert {p.id for p in scoped} == {p_new.id}

    account_wide = await session_project_repository.list_projects(db_session, user_id="user-A")
    assert {p.id for p in account_wide} == {p_old.id, p_new.id}


@pytest.mark.asyncio
async def test_list_projects_without_user_id_returns_empty(db_session) -> None:
    """The trust boundary holds even with the session filter dropped."""
    await session_project_repository.create_project(
        db_session,
        session_id="sess-A",
        user_id="user-A",
        title="owned",
    )
    assert await session_project_repository.list_projects(db_session, user_id="") == []
