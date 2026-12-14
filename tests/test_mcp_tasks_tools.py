"""End-to-end coverage for the Phase 2 task / project MCP tools.

Walks the eight task/project tools through the MCP JSON-RPC endpoint with
the ``cli_tasks_enabled`` feature flag on. Pins:

  * Flag off → every tool returns a clear "feature disabled" message.
  * Flag on  → create_project + create_task + mark_task_done round-trip
    and cascade-close the parent project when the last open task closes.
  * F2 — a task/project named by id stays reachable from a *different*
    session of the same account (the ``/sessions``-resume regression);
    the cross-account guard lives at the repository layer.
  * F1 — ``list_projects`` hands back the ids after a restart, both
    session-scoped and account-wide.
  * The repository functions read back the persisted rows so the wire
    response carries the new ids the model needs for follow-ups.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text

from src.common.enums.mcp.tool_name import McpToolName
from src.core.config import settings
from tests.conftest import AUTH_HEADERS

MCP_URL = "/api/v1/mcp"


def _envelope(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": method,
        "params": params or {},
    }


def _sse_payload(resp: Response) -> dict[str, Any]:
    body = resp.text
    assert body.startswith("data: "), f"unexpected response: {body[:80]!r}"
    line, _, _ = body.partition("\n\n")
    return json.loads(line[len("data: ") :])


def _tool_call(name: str, arguments: dict[str, Any]) -> dict:
    return _envelope(
        "tools/call",
        {"name": str(name), "arguments": arguments},
    )


def _result_text(payload: dict[str, Any]) -> str:
    """Concatenate the text blocks from a ``tools/call`` content array."""
    content = payload["result"]["content"]
    return "\n".join(block.get("text", "") for block in content if block.get("type") == "text")


def _is_error(payload: dict[str, Any]) -> bool:
    return bool(payload["result"].get("isError"))


@pytest.fixture
def _enable_tasks(monkeypatch: pytest.MonkeyPatch):
    """Flip ``settings.cli_tasks_enabled`` to True for tests that need it."""
    monkeypatch.setattr(settings, "cli_tasks_enabled", True)


@pytest.mark.asyncio
async def test_create_project_when_flag_off_returns_disabled_error(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tools must refuse cleanly when ``cli_tasks_enabled`` is False.

    The flag is monkey-patched here rather than relied on as the default
    because production ``.env`` flips it to True (Phase 2 task/project
    layer is enabled in prod — see project_issue_ctx_open_work). The
    pre-change behaviour was "default False" so the test asserted on
    that; now it pins the flag-off semantics explicitly so it survives
    the env flip.
    """
    monkeypatch.setattr(settings, "cli_tasks_enabled", False)
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "blocked"},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert _is_error(payload)
    assert "disabled" in _result_text(payload).lower()


@pytest.mark.asyncio
async def test_task_project_tools_registered(client: AsyncClient) -> None:
    resp = await client.post(
        MCP_URL,
        json=_envelope("tools/list"),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    names = {t["name"] for t in payload["result"]["tools"]}
    expected = {
        McpToolName.CREATE_PROJECT,
        McpToolName.CREATE_TASK,
        McpToolName.MARK_TASK_DONE,
        McpToolName.LIST_PROJECTS,
        McpToolName.LIST_OPEN_TASKS,
        McpToolName.LIST_PROJECT_TASKS,
        McpToolName.CLOSE_PROJECT,
        McpToolName.ADD_TASK_DEPENDENCY,
    }
    assert expected <= names
    tools_by_name = {tool["name"]: tool for tool in payload["result"]["tools"]}
    for name in (
        McpToolName.CREATE_PROJECT,
        McpToolName.CREATE_TASK,
        McpToolName.MARK_TASK_DONE,
        McpToolName.CLOSE_PROJECT,
    ):
        schema = tools_by_name[str(name)]["inputSchema"]
        assert "idempotency_key" in schema["properties"]
        assert "idempotency_key" not in schema["required"]
    dependency_schema = tools_by_name[str(McpToolName.ADD_TASK_DEPENDENCY)]["inputSchema"]
    assert dependency_schema["required"] == ["task_id", "depends_on_task_id"]

    assert {
        McpToolName.GET_PROJECT_CONTEXT,
        McpToolName.GET_TASK_CONTEXT,
        McpToolName.RECORD_WORK_EVENT,
        McpToolName.LIST_RELATED_EVENTS,
    } <= names


@pytest.mark.asyncio
async def test_record_work_event_replays_and_appears_in_context(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    created = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT, {"session_id": "event-session", "title": "events"}
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(created)).split("#")[1].split(" ")[0])
    args = {
        "project_id": project_id,
        "event_type": "test_result",
        "payload": {
            "command": "uv run pytest tests/test_mcp_tasks_tools.py",
            "outcome": "passed",
            "environment": "sqlite",
            "summary": "Phase 4 MCP coverage passed.",
        },
        "idempotency_key": "phase4-event-1",
    }
    first = _sse_payload(
        await client.post(
            MCP_URL, json=_tool_call(McpToolName.RECORD_WORK_EVENT, args), headers=AUTH_HEADERS
        )
    )
    second = _sse_payload(
        await client.post(
            MCP_URL, json=_tool_call(McpToolName.RECORD_WORK_EVENT, args), headers=AUTH_HEADERS
        )
    )
    assert not _is_error(first)
    assert _result_text(second) == _result_text(first)

    listed = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.LIST_RELATED_EVENTS, {"project_id": project_id}),
            headers=AUTH_HEADERS,
        )
    )
    assert "Phase 4 MCP coverage passed." in _result_text(listed)
    context = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.GET_PROJECT_CONTEXT, {"project_id": project_id}),
            headers=AUTH_HEADERS,
        )
    )
    assert "Latest work events:" in _result_text(context)


@pytest.mark.asyncio
async def test_record_work_event_rejects_bad_target_and_payload(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    bad_target = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {"event_type": "decision", "payload": {"summary": "x"}},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert _is_error(bad_target)
    assert "exactly one" in _result_text(bad_target).lower()
    bad_payload = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {"project_id": 1, "event_type": "decision", "payload": {"wrong": "x"}},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert _is_error(bad_payload)
    assert "invalid payload" in _result_text(bad_payload)


@pytest.mark.asyncio
async def test_record_work_event_repairs_stringified_payload(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    created = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT, {"session_id": "stringify-session", "title": "repair"}
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(created)).split("#")[1].split(" ")[0])
    summary = "Obnova po stringifikacii – diakritika, pomlčka, šípka →."
    base = {"project_id": project_id, "event_type": "handoff"}
    repaired = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {
                    **base,
                    "payload": json.dumps({"summary": summary}),
                    "idempotency_key": "stringify-repair-1",
                },
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert not _is_error(repaired)
    listed = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.LIST_RELATED_EVENTS, {"project_id": project_id}),
            headers=AUTH_HEADERS,
        )
    )
    assert summary in _result_text(listed)
    replay = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {**base, "payload": {"summary": summary}, "idempotency_key": "stringify-repair-1"},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert not _is_error(replay)
    assert _result_text(replay) == _result_text(repaired)
    for bad_value, fragment in (
        ("not json at all", "not valid JSON"),
        ("[1,2]", "must decode to a JSON object"),
        ('{"wrong": "x"}', "invalid payload"),
    ):
        rejected = _sse_payload(
            await client.post(
                MCP_URL,
                json=_tool_call(
                    McpToolName.RECORD_WORK_EVENT,
                    {
                        **base,
                        "payload": bad_value,
                        "idempotency_key": f"stringify-bad-{fragment[:6]}",
                    },
                ),
                headers=AUTH_HEADERS,
            )
        )
        assert _is_error(rejected)
        assert fragment in _result_text(rejected)


@pytest.mark.asyncio
async def test_record_work_event_names_offending_parameter(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    missing_payload = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {"project_id": 1, "event_type": "decision"},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert _is_error(missing_payload)
    assert "'payload' is required" in _result_text(missing_payload)
    missing_type = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.RECORD_WORK_EVENT,
                {"project_id": 1, "payload": {"summary": "x"}},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert _is_error(missing_type)
    assert "'event_type' is required" in _result_text(missing_type)


@pytest.mark.asyncio
async def test_task_dependency_blocks_completion_until_predecessor_done(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    project = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.CREATE_PROJECT, {"session_id": "dependency", "title": "plan"}
            ),
            headers=AUTH_HEADERS,
        )
    )
    project_id = int(_result_text(project).split("#")[1].split(" ")[0])
    task_ids: list[int] = []
    for title in ("first", "second"):
        response = _sse_payload(
            await client.post(
                MCP_URL,
                json=_tool_call(
                    McpToolName.CREATE_TASK,
                    {"session_id": "dependency", "project_id": project_id, "title": title},
                ),
                headers=AUTH_HEADERS,
            )
        )
        task_ids.append(int(_result_text(response).split("#")[1].split(" ")[0]))

    added = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.ADD_TASK_DEPENDENCY,
                {"task_id": task_ids[1], "depends_on_task_id": task_ids[0]},
            ),
            headers=AUTH_HEADERS,
        )
    )
    assert not _is_error(added)
    blocked = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.MARK_TASK_DONE, {"task_id": task_ids[1]}),
            headers=AUTH_HEADERS,
        )
    )
    assert _is_error(blocked)
    assert "blocked" in _result_text(blocked)

    await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.MARK_TASK_DONE, {"task_id": task_ids[0]}),
        headers=AUTH_HEADERS,
    )
    completed = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.MARK_TASK_DONE, {"task_id": task_ids[1]}),
            headers=AUTH_HEADERS,
        )
    )
    assert not _is_error(completed)


@pytest.mark.asyncio
async def test_task_dependency_rejects_cycle(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    project = _sse_payload(
        await client.post(
            MCP_URL,
            json=_tool_call(McpToolName.CREATE_PROJECT, {"session_id": "cycle", "title": "cycle"}),
            headers=AUTH_HEADERS,
        )
    )
    project_id = int(_result_text(project).split("#")[1].split(" ")[0])
    ids: list[int] = []
    for title in ("one", "two"):
        response = _sse_payload(
            await client.post(
                MCP_URL,
                json=_tool_call(
                    McpToolName.CREATE_TASK,
                    {"session_id": "cycle", "project_id": project_id, "title": title},
                ),
                headers=AUTH_HEADERS,
            )
        )
        ids.append(int(_result_text(response).split("#")[1].split(" ")[0]))
    for dependent, prerequisite in ((ids[0], ids[1]), (ids[1], ids[0])):
        response = _sse_payload(
            await client.post(
                MCP_URL,
                json=_tool_call(
                    McpToolName.ADD_TASK_DEPENDENCY,
                    {"task_id": dependent, "depends_on_task_id": prerequisite},
                ),
                headers=AUTH_HEADERS,
            )
        )
        if dependent == ids[0]:
            assert not _is_error(response)
        else:
            assert _is_error(response)
            assert "cycle" in _result_text(response).lower()


@pytest.mark.asyncio
async def test_create_project_then_tasks_then_mark_done_cascade(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Full round trip: project → tasks → both closed → cascade.

    Step 2 used to call a ``create_tasks_batch`` tool. That tool is gone —
    ``create_task`` inserts one step per call, as its descriptor says — so
    the two tasks go in one at a time with explicit ``seq``.
    """
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {
                "session_id": "sess-A",
                "title": "Maven Test Run",
                "description": "13 suites",
            },
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "Created project" in text
    project_id = int(text.split("#")[1].split(" ")[0])

    task_ids: list[int] = []
    for seq, title in enumerate(("t1", "t2"), start=1):
        resp = await client.post(
            MCP_URL,
            json=_tool_call(
                McpToolName.CREATE_TASK,
                {
                    "session_id": "sess-A",
                    "project_id": project_id,
                    "title": title,
                    "seq": seq,
                },
            ),
            headers=AUTH_HEADERS,
        )
        text = _result_text(_sse_payload(resp))
        assert "Created task" in text
        assert f"under project #{project_id}" in text
        task_ids.append(int(text.split("#")[1].split(" ")[0]))
    assert len(task_ids) == 2

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.MARK_TASK_DONE,
            {
                "session_id": "sess-A",
                "task_id": task_ids[0],
                "result_note": "green",
            },
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "as done" in text
    assert "auto-closed" not in text

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.MARK_TASK_DONE,
            {"session_id": "sess-A", "task_id": task_ids[1]},
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "auto-closed" in text


@pytest.mark.asyncio
async def test_list_open_tasks_shows_creation_then_emptys_after_done(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "sess-A", "title": "alone", "seq": 1},
        ),
        headers=AUTH_HEADERS,
    )

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_OPEN_TASKS,
            {"session_id": "sess-A"},
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "Open tasks (1)" in text
    assert "alone" in text

    task_id = int(
        next(
            line.strip().split("#")[1].split(" ")[0] for line in text.split("\n") if "alone" in line
        )
    )
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.MARK_TASK_DONE,
            {"session_id": "sess-A", "task_id": task_id},
        ),
        headers=AUTH_HEADERS,
    )

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_OPEN_TASKS,
            {"session_id": "sess-A"},
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "No open tasks" in text


@pytest.mark.asyncio
async def test_list_open_tasks_omits_description_get_open_task_includes_it(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """``list_open_tasks`` is the cheap listing; ``get_open_task_detail`` is the
    same filters/scope with each task's full ``description`` included."""
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "sess-A", "title": "with detail", "description": "the long part"},
        ),
        headers=AUTH_HEADERS,
    )

    resp = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.LIST_OPEN_TASKS, {"session_id": "sess-A"}),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "with detail" in text
    assert "the long part" not in text

    resp = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.GET_OPEN_TASK_DETAIL, {"session_id": "sess-A"}),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    assert "with detail" in text
    assert "the long part" in text


@pytest.mark.asyncio
async def test_mark_task_done_works_from_a_later_session(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """The ``/sessions``-resume regression, at the wire level.

    Same account, different session id — previously "not found", which
    left the model holding an id it could no longer act on. Cross-*user*
    isolation is unaffected and covered in
    ``tests/test_session_task_repository.py``.
    """
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "opencode-d0e1b195af29bd", "title": "from run 1"},
        ),
        headers=AUTH_HEADERS,
    )
    text = _result_text(_sse_payload(resp))
    task_id = int(text.split("#")[1].split(" ")[0])

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.MARK_TASK_DONE,
            {"session_id": "opencode-0ba357d3f6ce", "task_id": task_id},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload)
    assert f"#{task_id}" in _result_text(payload)


@pytest.mark.asyncio
async def test_list_project_tasks_from_a_later_session(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """``alka_list_project_tasks [project_id=N]`` after a resume."""
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "opencode-old-transport", "title": "Maven suite"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(resp)).split("#")[1].split(" ")[0])
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {
                "session_id": "opencode-old-transport",
                "title": "step 1",
                "project_id": project_id,
                "seq": 1,
            },
        ),
        headers=AUTH_HEADERS,
    )

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_PROJECT_TASKS,
            {"session_id": "opencode-new-transport", "project_id": project_id},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload)
    body = _result_text(payload)
    assert "Maven suite" in body
    assert "step 1" in body


@pytest.mark.asyncio
async def test_list_projects_session_scope_then_account_wide(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Default scope hides the previous run; ``scope='all'`` recovers it."""
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-run-1", "title": "opened before the restart"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(resp)).split("#")[1].split(" ")[0])

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_PROJECTS,
            {"session_id": "sess-run-2"},
        ),
        headers=AUTH_HEADERS,
    )
    scoped = _result_text(_sse_payload(resp))
    assert f"#{project_id}" not in scoped
    assert "scope='all'" in scoped

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_PROJECTS,
            {"session_id": "sess-run-2", "scope": "all"},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload)
    body = _result_text(payload)
    assert f"#{project_id}" in body
    assert "sess-run-1" in body


@pytest.mark.asyncio
async def test_list_projects_status_filter_and_bad_scope(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-status", "title": "to be closed"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(resp)).split("#")[1].split(" ")[0])
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CLOSE_PROJECT,
            {"session_id": "sess-status", "project_id": project_id},
        ),
        headers=AUTH_HEADERS,
    )

    resp = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.LIST_PROJECTS, {"session_id": "sess-status"}),
        headers=AUTH_HEADERS,
    )
    assert f"#{project_id}" not in _result_text(_sse_payload(resp))

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_PROJECTS,
            {"session_id": "sess-status", "status": "done"},
        ),
        headers=AUTH_HEADERS,
    )
    assert f"#{project_id}" in _result_text(_sse_payload(resp))

    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.LIST_PROJECTS,
            {"session_id": "sess-status", "scope": "everything"},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert _is_error(payload)
    assert "scope" in _result_text(payload)


@pytest.mark.asyncio
async def test_list_projects_scope_all_needs_no_session_id(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Recovery must not require the very id the model just lost."""
    await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-orphan", "title": "stranded work"},
        ),
        headers=AUTH_HEADERS,
    )
    resp = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.LIST_PROJECTS, {"scope": "all"}),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload)
    assert "stranded work" in _result_text(payload)


@pytest.mark.asyncio
async def test_create_project_requires_session_id(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """No X-Session-Id header and no fallback in args → clear error.

    The controller pulls the active session id from ``X-Session-Id``;
    leaving the header off here (and not passing ``session_id`` in
    args either) exercises the path where the service must refuse
    rather than silently writing under a fabricated value.
    """
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "x"},
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert _is_error(payload)
    assert "X-Session-Id" in _result_text(payload)


@pytest.mark.asyncio
async def test_create_project_uses_x_session_id_header(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """``X-Session-Id`` header is the authoritative session source.

    No ``session_id`` in args — the server pulls it from the header and
    injects it before the tool runs. Confirms the production OpenCode
    path where the client never has to teach the model about session
    ids; the transport always carries the truth.
    """
    headers = {**AUTH_HEADERS, "X-Session-Id": "sess-header-test"}
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "via-header"},
        ),
        headers=headers,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)
    assert "sess-header-test" in _result_text(payload)


@pytest.mark.asyncio
async def test_x_session_id_header_overrides_args_session_id(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """Header wins over any fabricated ``session_id`` the model might pass.

    Pins the invariant that prevents the historical ``"default"``
    regression: even if a misconfigured client (or a model that
    ignored the schema) puts a literal in args, the server replaces
    it with the header value before the row is written.
    """
    headers = {**AUTH_HEADERS, "X-Session-Id": "sess-real-header"}
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "with-overrides", "session_id": "default"},
        ),
        headers=headers,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)
    text = _result_text(payload)
    assert "sess-real-header" in text
    assert "default" not in text


@pytest.mark.asyncio
async def test_mcp_session_id_header_is_authoritative_per_spec(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """MCP spec §3.5 ``Mcp-Session-Id`` is the canonical session header.

    This is the round-trip OpenCode's SDK does automatically: server
    minted the id on ``initialize``, client echoes it on every
    follow-up request. Verifies the server consumes that spec header
    in preference to anything else.
    """
    headers = {**AUTH_HEADERS, "Mcp-Session-Id": "opencode-aabbccddeeff0011"}
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "via-spec-header"},
        ),
        headers=headers,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)
    assert "opencode-aabbccddeeff0011" in _result_text(payload)


@pytest.mark.asyncio
async def test_explicit_x_session_id_wins_over_minted_mcp_session_id(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    """If a client sends both, the explicit ``X-Session-Id`` wins.

    Session-isolation F1 reversed the previous spec-first order. The
    minted ``Mcp-Session-Id`` is per-CONNECTION (shared across an
    OpenCode process's chats, reset on reconnect), so it is only the
    last-resort task-namespace key. An explicit ``X-Session-Id`` is an
    operator-controlled signal (curl / n8n / functional scripts) and is
    therefore authoritative when present. Real OpenCode never sends both
    headers, so this only affects deliberate callers.
    """
    headers = {
        **AUTH_HEADERS,
        "Mcp-Session-Id": "opencode-transport-1234",
        "X-Session-Id": "explicit-wins-5678",
    }
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"title": "session-priority"},
        ),
        headers=headers,
    )
    payload = _sse_payload(resp)
    assert not _is_error(payload), _result_text(payload)
    text = _result_text(payload)
    assert "explicit-wins-5678" in text
    assert "opencode-transport-1234" not in text


@pytest.mark.asyncio
async def test_create_task_with_unknown_project_id_returns_error(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {
                "session_id": "sess-A",
                "title": "orphan",
                "project_id": 999_999,
            },
        ),
        headers=AUTH_HEADERS,
    )
    payload = _sse_payload(resp)
    assert _is_error(payload)
    assert "not found" in _result_text(payload).lower()


@pytest.mark.asyncio
async def test_close_project_idempotent(
    client: AsyncClient,
    _enable_tasks: None,
) -> None:
    resp = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "manual"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(resp)).split("#")[1].split(" ")[0])

    first = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CLOSE_PROJECT,
            {"session_id": "sess-A", "project_id": project_id},
        ),
        headers=AUTH_HEADERS,
    )
    second = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CLOSE_PROJECT,
            {"session_id": "sess-A", "project_id": project_id},
        ),
        headers=AUTH_HEADERS,
    )
    assert "Closed project" in _result_text(_sse_payload(first))
    assert "Closed project" in _result_text(_sse_payload(second))


@pytest.mark.asyncio
async def test_mutations_replay_exact_success_for_idempotency_key(
    client: AsyncClient,
    db_engine,
    _enable_tasks: None,
) -> None:
    async def call(name: McpToolName, arguments: dict[str, Any]) -> dict[str, Any]:
        response = await client.post(
            MCP_URL,
            json=_tool_call(name, arguments),
            headers=AUTH_HEADERS,
        )
        return _sse_payload(response)

    project_args = {
        "session_id": "sess-A",
        "title": "idempotent project",
        "idempotency_key": "project-key",
    }
    project_first = await call(McpToolName.CREATE_PROJECT, project_args)
    project_second = await call(McpToolName.CREATE_PROJECT, project_args)
    assert not _is_error(project_first)
    assert _result_text(project_first) == _result_text(project_second)
    project_id = int(_result_text(project_first).split("#")[1].split(" ")[0])

    task_args = {
        "session_id": "sess-A",
        "project_id": project_id,
        "title": "idempotent task",
        "idempotency_key": "task-key",
    }
    task_first = await call(McpToolName.CREATE_TASK, task_args)
    task_second = await call(McpToolName.CREATE_TASK, task_args)
    assert not _is_error(task_first)
    assert _result_text(task_first) == _result_text(task_second)
    task_id = int(_result_text(task_first).split("#")[1].split(" ")[0])

    done_args = {"task_id": task_id, "idempotency_key": "done-key"}
    done_first = await call(McpToolName.MARK_TASK_DONE, done_args)
    done_second = await call(McpToolName.MARK_TASK_DONE, done_args)
    assert not _is_error(done_first)
    assert _result_text(done_first) == _result_text(done_second)

    close_project = await call(
        McpToolName.CREATE_PROJECT,
        {"session_id": "sess-A", "title": "manual close"},
    )
    close_project_id = int(_result_text(close_project).split("#")[1].split(" ")[0])
    close_args = {"project_id": close_project_id, "idempotency_key": "close-key"}
    close_first = await call(McpToolName.CLOSE_PROJECT, close_args)
    close_second = await call(McpToolName.CLOSE_PROJECT, close_args)
    assert not _is_error(close_first)
    assert _result_text(close_first) == _result_text(close_second)

    async with db_engine.connect() as connection:
        receipt_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_command_receipts"),
        )
        task_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_tasks WHERE title = 'idempotent task'"),
        )
        event_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_registry_events"),
        )
    assert receipt_count == 4
    assert task_count == 1
    assert event_count == 6


@pytest.mark.asyncio
async def test_idempotency_key_rejects_different_authorized_inputs(
    client: AsyncClient,
    db_engine,
    _enable_tasks: None,
) -> None:
    first = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "first", "idempotency_key": "same-key"},
        ),
        headers=AUTH_HEADERS,
    )
    conflict = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "different", "idempotency_key": "same-key"},
        ),
        headers=AUTH_HEADERS,
    )

    assert not _is_error(_sse_payload(first))
    conflict_payload = _sse_payload(conflict)
    assert _is_error(conflict_payload)
    assert _result_text(conflict_payload) == "idempotency_key conflicts with a different request."
    async with db_engine.connect() as connection:
        project_count = await connection.scalar(text("SELECT COUNT(*) FROM cli_session_projects"))
        receipt_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_command_receipts"),
        )
    assert project_count == 1
    assert receipt_count == 1


@pytest.mark.asyncio
async def test_idempotent_post_response_failure_rolls_back_receipt(
    client: AsyncClient,
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
    _enable_tasks: None,
) -> None:
    from src.services.api import mcp_service as mcp_module

    monkeypatch.setattr(mcp_module, "_ok", _raise_after_durable_write)
    response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {
                "session_id": "sess-A",
                "title": "receipt must roll back",
                "idempotency_key": "rollback-key",
            },
        ),
        headers=AUTH_HEADERS,
    )

    assert _is_error(_sse_payload(response))
    async with db_engine.connect() as connection:
        project_count = await connection.scalar(text("SELECT COUNT(*) FROM cli_session_projects"))
        receipt_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_command_receipts"),
        )
    assert project_count == 0
    assert receipt_count == 0


def _raise_after_durable_write(_: str):
    raise RuntimeError("injected post-write failure")


@pytest.mark.asyncio
async def test_post_write_project_response_failure_rolls_back(
    client: AsyncClient,
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
    _enable_tasks: None,
) -> None:
    from src.services.api import mcp_service as mcp_module

    monkeypatch.setattr(mcp_module, "_ok", _raise_after_durable_write)
    response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "must roll back"},
        ),
        headers=AUTH_HEADERS,
    )

    assert _is_error(_sse_payload(response))
    async with db_engine.connect() as connection:
        result = await connection.execute(
            text("SELECT COUNT(*) FROM cli_session_projects WHERE title = :title"),
            {"title": "must roll back"},
        )
    assert result.scalar_one() == 0


@pytest.mark.asyncio
async def test_post_write_task_completion_response_failure_rolls_back(
    client: AsyncClient,
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
    _enable_tasks: None,
) -> None:
    from src.services.api import mcp_service as mcp_module

    project_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "completion rollback"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(project_response)).split("#")[1].split(" ")[0])
    task_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "sess-A", "project_id": project_id, "title": "open task"},
        ),
        headers=AUTH_HEADERS,
    )
    task_id = int(_result_text(_sse_payload(task_response)).split("#")[1].split(" ")[0])

    monkeypatch.setattr(mcp_module, "_ok", _raise_after_durable_write)
    response = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.MARK_TASK_DONE, {"task_id": task_id}),
        headers=AUTH_HEADERS,
    )

    assert _is_error(_sse_payload(response))
    async with db_engine.connect() as connection:
        task_status = await connection.scalar(
            text("SELECT status FROM cli_session_tasks WHERE id = :id"),
            {"id": task_id},
        )
        project_status = await connection.scalar(
            text("SELECT status FROM cli_session_projects WHERE id = :id"),
            {"id": project_id},
        )
    assert task_status == "open"
    assert project_status == "open"


@pytest.mark.asyncio
async def test_post_write_project_close_response_failure_rolls_back(
    client: AsyncClient,
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
    _enable_tasks: None,
) -> None:
    from src.services.api import mcp_service as mcp_module

    project_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "close rollback"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(project_response)).split("#")[1].split(" ")[0])

    monkeypatch.setattr(mcp_module, "_ok", _raise_after_durable_write)
    response = await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.CLOSE_PROJECT, {"project_id": project_id}),
        headers=AUTH_HEADERS,
    )

    assert _is_error(_sse_payload(response))
    async with db_engine.connect() as connection:
        project_status = await connection.scalar(
            text("SELECT status FROM cli_session_projects WHERE id = :id"),
            {"id": project_id},
        )
    assert project_status == "open"


@pytest.mark.asyncio
async def test_lifecycle_writes_versioned_state_events(
    client: AsyncClient,
    db_engine,
    _enable_tasks: None,
) -> None:
    project_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "event journal"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(project_response)).split("#")[1].split(" ")[0])
    task_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "sess-A", "project_id": project_id, "title": "tracked"},
        ),
        headers=AUTH_HEADERS,
    )
    task_id = int(_result_text(_sse_payload(task_response)).split("#")[1].split(" ")[0])
    await client.post(
        MCP_URL,
        json=_tool_call(McpToolName.MARK_TASK_DONE, {"task_id": task_id}),
        headers=AUTH_HEADERS,
    )

    async with db_engine.connect() as connection:
        project_version = await connection.scalar(
            text("SELECT version FROM cli_session_projects WHERE id = :id"),
            {"id": project_id},
        )
        task_version = await connection.scalar(
            text("SELECT version FROM cli_session_tasks WHERE id = :id"),
            {"id": task_id},
        )
        event_types = (
            (
                await connection.execute(
                    text("SELECT event_type FROM cli_session_registry_events ORDER BY id"),
                )
            )
            .scalars()
            .all()
        )
    assert project_version == 2
    assert task_version == 2
    assert event_types == [
        "project.created",
        "task.created",
        "task.completed",
        "project.auto_closed",
    ]


@pytest.mark.asyncio
async def test_event_append_failure_rolls_back_task_creation(
    client: AsyncClient,
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
    _enable_tasks: None,
) -> None:
    from src.services.api.mcp import task_lifecycle_service as lifecycle_module

    project_response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_PROJECT,
            {"session_id": "sess-A", "title": "event failure"},
        ),
        headers=AUTH_HEADERS,
    )
    project_id = int(_result_text(_sse_payload(project_response)).split("#")[1].split(" ")[0])

    async def raise_event_failure(*_args, **_kwargs) -> None:
        raise RuntimeError("injected event append failure")

    monkeypatch.setattr(
        lifecycle_module.session_registry_event_repository,
        "append_state_event",
        raise_event_failure,
    )
    response = await client.post(
        MCP_URL,
        json=_tool_call(
            McpToolName.CREATE_TASK,
            {"session_id": "sess-A", "project_id": project_id, "title": "must roll back"},
        ),
        headers=AUTH_HEADERS,
    )

    assert _is_error(_sse_payload(response))
    async with db_engine.connect() as connection:
        task_count = await connection.scalar(
            text("SELECT COUNT(*) FROM cli_session_tasks WHERE project_id = :id"),
            {"id": project_id},
        )
    assert task_count == 0
