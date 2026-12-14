"""Regression coverage for session and account isolation.

**Task-namespace resolution** (``_require_session_id``) — priority header
> validated ``chat_session_id`` > transport id, so newly created
projects/tasks bind to the OpenCode CHAT rather than the shared MCP
connection, and a hallucinated id can never namespace them.

Reads no longer depend on getting this right: since F2 every tool that
names a ``project_id`` / ``task_id`` scopes on ``user_id`` alone. See
``tests/test_mcp_tasks_scope.py``.
"""

from __future__ import annotations

from src.common.enums.mcp.tool_name import McpToolName
from src.services.api.mcp.catalog import _SEARCH_TOOLS, _TOOLS
from src.services.api.mcp.session import (
    _CHAT_SESSION_RE,
    _LEGACY_SESSION_ARG,
    _require_session_id,
)

_TASK_TOOLS = {
    McpToolName.CREATE_PROJECT,
    McpToolName.CREATE_TASK,
    McpToolName.MARK_TASK_DONE,
    McpToolName.LIST_PROJECTS,
    McpToolName.LIST_OPEN_TASKS,
    McpToolName.LIST_PROJECT_TASKS,
    McpToolName.CLOSE_PROJECT,
}


def test_chat_session_regex_accepts_opencode_ids() -> None:
    assert _CHAT_SESSION_RE.match("ses_09b2364a9ffe7MkqG0B9AXBKU8")
    assert _CHAT_SESSION_RE.match("ses_abc123")


def test_chat_session_regex_rejects_garbage() -> None:
    for bad in ("", "opencode-deadbeef", "ses_", "ses_has space", "../ses_x", "SES_x"):
        assert not _CHAT_SESSION_RE.match(bad), bad


def test_explicit_legacy_header_wins() -> None:
    args = {
        _LEGACY_SESSION_ARG: "ftest_explicit",
        "chat_session_id": "ses_modelvalue",
        "session_id": "opencode-transport",
    }
    session_id, err = _require_session_id(args)
    assert err is None
    assert session_id == "ftest_explicit"


def test_valid_chat_session_id_beats_transport() -> None:
    args = {"chat_session_id": "ses_realchat01", "session_id": "opencode-transport"}
    session_id, err = _require_session_id(args)
    assert err is None
    assert session_id == "ses_realchat01"


def test_malformed_chat_session_id_falls_back_to_transport() -> None:
    args = {"chat_session_id": "not-a-session", "session_id": "opencode-transport"}
    session_id, err = _require_session_id(args)
    assert err is None
    assert session_id == "opencode-transport"


def test_transport_only_is_last_resort() -> None:
    args = {"session_id": "opencode-transport"}
    session_id, err = _require_session_id(args)
    assert err is None
    assert session_id == "opencode-transport"


def test_no_session_id_returns_error() -> None:
    session_id, err = _require_session_id({})
    assert session_id == ""
    assert err is not None


def test_task_tools_advertise_chat_session_id() -> None:
    by_name = {t.name: t for t in _TOOLS}
    for name in _TASK_TOOLS:
        props = by_name[name].inputSchema.properties
        assert "chat_session_id" in props, f"{name} missing chat_session_id"


def test_non_task_tools_do_not_advertise_chat_session_id() -> None:
    by_name = {t.name: t for t in _SEARCH_TOOLS}
    props = by_name[McpToolName.WEB_SEARCH].inputSchema.properties
    assert "chat_session_id" not in props
