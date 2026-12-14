"""Scope semantics of the task/project MCP tools (F1 + F2).

Drives ``McpService._execute_tool`` straight against the SQLite session —
no HTTP, no app boot — so the tool-level contract is pinned independently
of the transport tests in ``test_mcp_tasks_tools.py``.

The regression under test: OpenCode closed and reopened through
``/sessions`` reconnects with a freshly minted transport id
(``ses_<hex>``). Every read used to filter on
that id, so the projects and tasks from the previous run became unreachable — the model
still held ``project_id=90`` but no tool would act on it.

F2 — anything named by an explicit id is scoped to ``user_id`` alone.
F1 — ``list_projects`` recovers the ids, session-scoped by default and
account-wide on request.
"""

from __future__ import annotations

import pytest

from src.common.enums import CliSessionStatus
from src.common.enums.mcp.tool_name import McpToolName
from src.core.config import settings
from src.services.api.mcp_service import McpService

RUN_1 = "opencode-d0e1b195af29bd4ede1b0cef"
RUN_2 = "opencode-0ba357d3f6ce7cbda5748614"
OWNER = "user-owner"
OTHER = "user-other"


@pytest.fixture
def _enable_tasks(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "cli_tasks_enabled", True)


@pytest.fixture
def svc() -> McpService:
    return McpService(owu_knowledge_service=object())


async def _call(svc: McpService, session, name: McpToolName, **args) -> tuple[str, bool]:
    """Run one tool and return (rendered text, is_error)."""
    result = await svc._execute_tool(str(name), args, session)
    text = "\n".join(b.text for b in result.content if getattr(b, "text", None))
    return text, bool(result.isError)


def _first_id(text: str) -> int:
    """Pull the ``#<id>`` the create tools report back."""
    return int(text.split("#")[1].split(" ")[0].rstrip("'.,"))


@pytest.mark.asyncio
async def test_project_and_tasks_survive_a_new_transport_id(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    text, err = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="Maven suite",
    )
    assert not err
    project_id = _first_id(text)

    text, err = await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OWNER,
        title="step 1",
        project_id=project_id,
        seq=1,
    )
    assert not err
    task_id = _first_id(text)

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECT_TASKS,
        session_id=RUN_2,
        user_id=OWNER,
        project_id=project_id,
    )
    assert not err, text
    assert "Maven suite" in text and "step 1" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.MARK_TASK_DONE,
        session_id=RUN_2,
        user_id=OWNER,
        task_id=task_id,
        result_note="5/5 OK",
    )
    assert not err, text
    assert "auto-closed" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.CLOSE_PROJECT,
        session_id=RUN_2,
        user_id=OWNER,
        project_id=project_id,
    )
    assert not err, text


@pytest.mark.asyncio
async def test_explicit_id_tools_still_reject_another_account(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """Dropping the session filter must not widen the trust boundary."""
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="Confidential",
    )
    project_id = _first_id(text)
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OWNER,
        title="private",
        project_id=project_id,
    )
    task_id = _first_id(text)

    for name, args in (
        (McpToolName.LIST_PROJECT_TASKS, {"project_id": project_id}),
        (McpToolName.CLOSE_PROJECT, {"project_id": project_id}),
        (McpToolName.MARK_TASK_DONE, {"task_id": task_id}),
    ):
        text, err = await _call(svc, db_session, name, session_id=RUN_1, user_id=OTHER, **args)
        assert err, f"{name} leaked to another account: {text}"
        assert "not found" in text.lower()


@pytest.mark.asyncio
async def test_explicit_id_tools_do_not_require_a_session_id(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """Recovery must not demand the id the restart just threw away."""
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="orphaned",
    )
    project_id = _first_id(text)

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECT_TASKS,
        user_id=OWNER,
        project_id=project_id,
    )
    assert not err, text
    assert "orphaned" in text


@pytest.mark.asyncio
async def test_list_projects_default_scope_then_all(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="from run 1",
    )
    project_id = _first_id(text)

    text, err = await _call(
        svc, db_session, McpToolName.LIST_PROJECTS, session_id=RUN_2, user_id=OWNER
    )
    assert not err
    assert f"#{project_id}" not in text
    assert "scope='all'" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
    )
    assert not err
    assert f"#{project_id}" in text
    assert RUN_1 in text


@pytest.mark.asyncio
async def test_list_projects_is_account_scoped(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OTHER,
        title="someone else's work",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
    )
    assert not err
    assert "someone else" not in text


@pytest.mark.asyncio
async def test_list_projects_status_filter(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="to close",
    )
    project_id = _first_id(text)
    await _call(
        svc,
        db_session,
        McpToolName.CLOSE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        project_id=project_id,
    )

    text, _ = await _call(
        svc, db_session, McpToolName.LIST_PROJECTS, session_id=RUN_1, user_id=OWNER
    )
    assert f"#{project_id}" not in text, "default listing must show open projects only"

    text, _ = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        status=CliSessionStatus.DONE.value,
    )
    assert f"#{project_id}" in text


@pytest.mark.asyncio
async def test_list_projects_query_matches_title_or_description(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="Refactor auth module",
    )
    auth_id = _first_id(text)
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="misc cleanup",
        description="long forgotten SearXNG relevance tuning",
    )
    searxng_id = _first_id(text)

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="AUTH",
    )
    assert not err
    assert f"#{auth_id}" in text
    assert f"#{searxng_id}" not in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="searxng",
    )
    assert not err
    assert f"#{searxng_id}" in text
    assert f"#{auth_id}" not in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="nonexistent-keyword",
    )
    assert not err
    assert f"#{auth_id}" not in text
    assert "nonexistent-keyword" in text


@pytest.mark.asyncio
async def test_list_projects_query_is_account_scoped(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """A ``query`` must never surface another account's projects, scope='all' or not."""
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OTHER,
        title="auth module for other user",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
        query="auth",
    )
    assert not err
    assert "other user" not in text


@pytest.mark.asyncio
async def test_list_projects_query_escapes_like_wildcards(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """A literal ``%``/``_`` in the query must not act as a SQL LIKE wildcard."""
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="normal project",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="50%",
    )
    assert not err
    assert "normal project" not in text


@pytest.mark.asyncio
async def test_list_projects_query_searches_every_status_by_default(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """``query`` without an explicit ``status`` must not default to
    open-only — the work you're tag-searching for is usually already
    closed by the time you go looking for it."""
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="widget-tests archive",
    )
    project_id = _first_id(text)
    await _call(
        svc,
        db_session,
        McpToolName.CLOSE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        project_id=project_id,
    )

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="widget",
    )
    assert not err
    assert f"#{project_id}" in text
    assert "All projects" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="widget",
        status="open",
    )
    assert not err
    assert f"#{project_id}" not in text


@pytest.mark.asyncio
async def test_list_projects_query_caps_at_three_words(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """A 4th+ word is silently dropped, not an error — a runaway caller
    can't turn ``query`` into an unbounded search."""
    text, _ = await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="alka maven widget suite",
    )
    project_id = _first_id(text)

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="alka maven widget",
    )
    assert not err
    assert f"#{project_id}" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        query="alka maven widget nonexistent-4th-word",
    )
    assert not err
    assert f"#{project_id}" in text


@pytest.mark.asyncio
async def test_list_projects_rejects_bad_scope_and_status(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        scope="everything",
    )
    assert err and "scope" in text

    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        status="archived",
    )
    assert err and "status" in text


@pytest.mark.asyncio
async def test_list_projects_scope_all_needs_no_session_id(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_PROJECT,
        session_id=RUN_1,
        user_id=OWNER,
        title="stranded",
    )
    text, err = await _call(svc, db_session, McpToolName.LIST_PROJECTS, user_id=OWNER, scope="all")
    assert not err, text
    assert "stranded" in text

    _, err = await _call(svc, db_session, McpToolName.LIST_PROJECTS, user_id=OWNER)
    assert err


@pytest.mark.asyncio
async def test_list_projects_truncation_is_announced(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """A clipped listing must say so — a silent cut reads as 'nothing more'."""
    for i in range(4):
        await _call(
            svc,
            db_session,
            McpToolName.CREATE_PROJECT,
            session_id=RUN_1,
            user_id=OWNER,
            title=f"p{i}",
        )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_PROJECTS,
        session_id=RUN_1,
        user_id=OWNER,
        limit=2,
    )
    assert not err
    assert "more than 2 rows exist" in text


@pytest.mark.asyncio
async def test_list_open_tasks_stays_session_scoped(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OWNER,
        title="from run 1",
    )
    text, err = await _call(
        svc, db_session, McpToolName.LIST_OPEN_TASKS, session_id=RUN_2, user_id=OWNER
    )
    assert not err
    assert "from run 1" not in text
    assert "scope='all'" in text


@pytest.mark.asyncio
async def test_list_open_tasks_scope_all_recovers_across_sessions(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """F2, mirrors ``list_projects``: default scope misses run 1's task from
    run 2; ``scope='all'`` finds it, same account."""
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OWNER,
        title="from run 1",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_OPEN_TASKS,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
    )
    assert not err
    assert "from run 1" in text


@pytest.mark.asyncio
async def test_list_open_tasks_scope_all_is_account_scoped(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """``scope='all'`` spans every session of the caller's own account —
    it must never leak another user's tasks."""
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OTHER,
        title="someone else's task",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_OPEN_TASKS,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
    )
    assert not err
    assert "someone else" not in text


@pytest.mark.asyncio
async def test_get_open_task_detail_scope_all_is_account_scoped(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """Same account-isolation guarantee on the sibling ``get_open_task_detail``
    dispatch path, not just the shared repository call."""
    await _call(
        svc,
        db_session,
        McpToolName.CREATE_TASK,
        session_id=RUN_1,
        user_id=OTHER,
        title="someone else's task",
        description="private detail",
    )
    text, err = await _call(
        svc,
        db_session,
        McpToolName.GET_OPEN_TASK_DETAIL,
        session_id=RUN_2,
        user_id=OWNER,
        scope="all",
    )
    assert not err
    assert "someone else" not in text
    assert "private detail" not in text


@pytest.mark.asyncio
async def test_list_open_tasks_rejects_non_positive_project_id(
    db_session, svc: McpService, _enable_tasks: None
) -> None:
    """A 0 used to pass as a real filter while the empty-result message
    claimed the whole session was clear."""
    text, err = await _call(
        svc,
        db_session,
        McpToolName.LIST_OPEN_TASKS,
        session_id=RUN_1,
        user_id=OWNER,
        project_id=0,
    )
    assert err
    assert "positive" in text
