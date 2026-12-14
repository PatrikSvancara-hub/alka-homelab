"""MCP tool catalogue — descriptors advertised over ``tools/list``.

Split out of ``mcp_service`` (session-isolation MCP refactor): this module
holds the pure *data* — the ``_TOOLS`` list of ``McpToolDescriptor`` and the
descriptor-shaping constants. No behaviour lives here; the JSON-RPC service
imports ``_TOOLS`` and dispatches by ``McpToolName``.

The wire contract (names) is owned by ``McpToolName``; adding a member there
without registering a descriptor here fails ``test_tools_list_returns_catalogue``.
"""

from __future__ import annotations

from typing import Any

from src.common.api.mcp import McpInputSchema, McpToolDescriptor
from src.common.enums import CliSessionStatus
from src.common.enums.mcp.tool_name import McpToolName
from src.core.search_time_range import SearchTimeRange

_LIST_PROJECTS_DEFAULT_LIMIT: int = 20
_LIST_PROJECTS_MAX_LIMIT: int = 100
_LIST_PROJECT_TASKS_LIMIT: int = 100
_LIST_OPEN_TASKS_LIMIT: int = 50

_OWU_DEFAULT_MAX_FILES: int = 5
_OWU_HARD_MAX_FILES: int = 20
_OWU_PER_FILE_CHAR_CAP_DEFAULT: int = 150_000
_OWU_PER_FILE_CHAR_CAP_HARD: int = 500_000

_CHAT_SESSION_ID_PROP: dict[str, Any] = {
    "chat_session_id": {
        "type": "string",
        "description": (
            "Verbatim 'Alka chat session:' system line value ('ses_…'). Survives MCP reconnects."
        ),
    },
}

_IDEMPOTENCY_KEY_PROP: dict[str, Any] = {
    "idempotency_key": {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "description": "Optional opaque retry key; reuse only for the same mutation.",
    },
}


_SCOPE_SESSION: str = "session"
_SCOPE_ALL: str = "all"

_TOOLS: list[McpToolDescriptor] = [
    McpToolDescriptor(
        name=McpToolName.CREATE_PROJECT,
        title="Create a session project",
        description=(
            "Open a project container for a multi-step goal. Session-scoped; "
            "returns the project id for ``create_task``/``mark_task_done``. "
            "Use for multi-round plans, not single-step asks."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "title": {
                    "type": "string",
                    "description": "Short goal name shown to the user.",
                },
                "description": {
                    "type": "string",
                    "description": "Optional longer description.",
                },
                "template_ref": {
                    "type": "string",
                    "description": (
                        "Optional source template ref (e.g. OWU prompt_id) to reopen later."
                    ),
                },
                **_IDEMPOTENCY_KEY_PROP,
            },
            required=["title"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.CREATE_TASK,
        title="Create a single session task",
        description=(
            "Insert one actionable step. ``project_id`` attaches it to "
            "a project (omit for standalone). ``seq`` orders tasks "
            "(1, 2, 3 …) — set explicitly when adding to an existing list."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "title": {
                    "type": "string",
                    "description": "Short, actionable step description.",
                },
                "description": {
                    "type": "string",
                    "description": (
                        "Optional context — why this task exists, what 'done' means. No update "
                        "tool: write everything needed post-/compact. To replace an earlier task, "
                        "note 'supersedes task #<id>' here."
                    ),
                },
                "project_id": {
                    "type": "integer",
                    "description": ("Optional parent project id returned by ``create_project``."),
                },
                "seq": {
                    "type": "integer",
                    "description": (
                        "Optional position within the project "
                        "(1-indexed). Defaults to 0 (= unordered)."
                    ),
                },
                **_IDEMPOTENCY_KEY_PROP,
            },
            required=["title"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.MARK_TASK_DONE,
        title="Mark a task as completed",
        description=(
            "Flip a task ``open``→``done``, optional ``result_note`` (e.g. '5/5 OK'). "
            "Auto-closes the parent project if this was its last open task. "
            "Terminal — no reopen; create a new task instead."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "task_id": {
                    "type": "integer",
                    "description": "Task id to close.",
                },
                "result_note": {
                    "type": "string",
                    "description": (
                        "Optional outcome summary surfaced in the "
                        "project block injected into context."
                    ),
                },
                **_IDEMPOTENCY_KEY_PROP,
            },
            required=["task_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.LIST_PROJECTS,
        title="List session projects",
        description=(
            "Find projects and their ids — start here after ``/compact``, a restart, or a "
            "``/sessions`` resume; don't guess an id. ``scope='session'`` (default) = this "
            "chat; ``scope='all'`` = whole account, needed after a restart (new session id). "
            "Defaults to open projects; pass ``status`` for closed. ``query`` filters by "
            "keyword — cheaper than paging through a long ``scope='all'`` listing when you "
            "roughly remember what the project was about but not its id. With ``query`` and "
            "no explicit ``status``, searches every state (the work you're looking up by tag "
            "is usually already closed by the time you go looking) — pass ``status`` "
            "explicitly to narrow. Also the cheapest duplicate check before opening a second "
            "project."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "scope": {
                    "type": "string",
                    "enum": [_SCOPE_SESSION, _SCOPE_ALL],
                    "description": (
                        "'session' (default) = this chat; 'all' = whole account — use when "
                        "an expected project is missing."
                    ),
                },
                "status": {
                    "type": "string",
                    "enum": [s.value for s in CliSessionStatus],
                    "description": (
                        "Filter by state. Default 'open'; pass 'done' or "
                        "'cancelled' to review finished work."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "Up to 3 space-separated keywords — extra ones are dropped, not an "
                        "error, so keep it precise. Every keyword must match (case-insensitive) "
                        "somewhere in title OR description; a tag/specific string you put there "
                        "on purpose (e.g. at ``create_project`` time) works best. Combine with "
                        "``scope='all'`` to search every session on the account."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        f"Max projects to return (default "
                        f"{_LIST_PROJECTS_DEFAULT_LIMIT}, max "
                        f"{_LIST_PROJECTS_MAX_LIMIT}). Newest activity first."
                    ),
                },
            },
            required=[],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.LIST_OPEN_TASKS,
        title="List open session tasks",
        description=(
            "Open tasks only, no ``status`` param — for done/cancelled use "
            "``list_project_tasks(project_id)``. Ordered by seq, titles only (use "
            "``get_open_task_detail`` for description). ``project_id`` narrows to one "
            "project; ``scope='all'`` spans every session."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "project_id": {
                    "type": "integer",
                    "description": ("Optional project filter — omit for session-wide open tasks."),
                },
                "scope": {
                    "type": "string",
                    "enum": [_SCOPE_SESSION, _SCOPE_ALL],
                    "description": (
                        "'session' (default) = this chat; 'all' = every session of this "
                        "account. Use 'all' to find open work from an earlier session."
                    ),
                },
            },
            required=[],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.GET_OPEN_TASK_DETAIL,
        title="Open task detail",
        description=(
            "Open tasks only, no ``status`` param — for done/cancelled use "
            "``list_project_tasks(project_id)``. Returns title, description, status, seq "
            "per task. ``project_id`` narrows to one project; ``scope='all'`` spans every "
            "session."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "project_id": {
                    "type": "integer",
                    "description": ("Optional project filter — omit for session-wide open tasks."),
                },
                "scope": {
                    "type": "string",
                    "enum": [_SCOPE_SESSION, _SCOPE_ALL],
                    "description": (
                        "'session' (default) = this chat; 'all' = every session of this "
                        "account. Use 'all' to find open work from an earlier session."
                    ),
                },
            },
            required=[],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.LIST_PROJECT_TASKS,
        title="List every task of a project",
        description=(
            "Full status snapshot of one project — open/done/cancelled tasks, ordered by "
            "seq, across every session that touched it. Use for a status summary or to "
            "resume a project from ``list_projects``."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "project_id": {
                    "type": "integer",
                    "description": "Project id.",
                },
            },
            required=["project_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.CLOSE_PROJECT,
        title="Manually close a session project",
        description=(
            "Mark the project ``done`` even with open tasks (they stay open for the audit "
            "trail). Use when the user explicitly cancels/completes early. Terminal — no "
            "reopen; create a new project if more work surfaces."
        ),
        inputSchema=McpInputSchema(
            properties={
                **_CHAT_SESSION_ID_PROP,
                "project_id": {
                    "type": "integer",
                    "description": "Project id to close.",
                },
                **_IDEMPOTENCY_KEY_PROP,
            },
            required=["project_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.GET_PROJECT_CONTEXT,
        title="Get project context",
        description="Project state, ordered tasks, versions and bounded latest work events.",
        inputSchema=McpInputSchema(
            properties={
                "project_id": {"type": "integer", "description": "Project id."},
                "event_limit": {
                    "type": "integer",
                    "description": "Latest events per type (default 5, max 20).",
                },
            },
            required=["project_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.ADD_TASK_DEPENDENCY,
        title="Add task dependency",
        description=(
            "Add an immutable prerequisite edge between two open tasks in the same project. "
            "A cancelled prerequisite blocks completion; no remove or override tool exists."
        ),
        inputSchema=McpInputSchema(
            properties={
                "task_id": {"type": "integer", "description": "Dependent task id."},
                "depends_on_task_id": {
                    "type": "integer",
                    "description": "Prerequisite task id.",
                },
            },
            required=["task_id", "depends_on_task_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.GET_TASK_CONTEXT,
        title="Get task context",
        description="Task state, immutable description and bounded latest work events.",
        inputSchema=McpInputSchema(
            properties={
                "task_id": {"type": "integer", "description": "Task id."},
                "event_limit": {
                    "type": "integer",
                    "description": "Latest events per type (default 5, max 20).",
                },
            },
            required=["task_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.RECORD_WORK_EVENT,
        title="Record bounded work evidence",
        description=(
            "Append a validated decision, evidence, test result, review or handoff event "
            "to one project or task."
        ),
        inputSchema=McpInputSchema(
            properties={
                "project_id": {
                    "type": "integer",
                    "description": "Project target; provide exactly one target.",
                },
                "task_id": {
                    "type": "integer",
                    "description": "Task target; provide exactly one target.",
                },
                "event_type": {
                    "type": "string",
                    "enum": ["decision", "evidence", "test_result", "review", "handoff"],
                    "description": "Work event type.",
                },
                "payload": {"type": "object", "description": "Typed bounded event payload."},
                "artifact_uri": {
                    "type": "string",
                    "description": "Optional external artifact URI.",
                },
                "artifact_sha256": {
                    "type": "string",
                    "description": "Optional lowercase SHA-256 for artifact_uri.",
                },
                **_IDEMPOTENCY_KEY_PROP,
            },
            required=["event_type", "payload"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.LIST_RELATED_EVENTS,
        title="List related work events",
        description=(
            "Bounded latest-first work events for one project or task, with type filtering "
            "and truncation."
        ),
        inputSchema=McpInputSchema(
            properties={
                "project_id": {
                    "type": "integer",
                    "description": "Project filter; provide exactly one target.",
                },
                "task_id": {
                    "type": "integer",
                    "description": "Task filter; provide exactly one target.",
                },
                "event_type": {
                    "type": "string",
                    "enum": ["decision", "evidence", "test_result", "review", "handoff"],
                    "description": "Optional type filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum events (default 20, max 100).",
                },
            },
            required=[],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_READ_KNOWLEDGE,
        title="Read Open WebUI knowledge files",
        description=(
            "Read raw text of files from an OWU workspace knowledge collection "
            "(Workspace → Knowledge). Use when the user references uploaded docs. "
            "Read-only. Returns extracted text with file headers. Pass "
            "``collection_name`` when known to avoid scanning every collection."
        ),
        inputSchema=McpInputSchema(
            properties={
                "collection_name": {
                    "type": "string",
                    "description": (
                        "Display name as shown in the OWU workspace UI. Matched case-insensitively."
                    ),
                },
                "file_filter": {
                    "type": "string",
                    "description": (
                        "Optional case-insensitive filename substring. Empty → all files."
                    ),
                },
                "max_files": {
                    "type": "integer",
                    "description": (
                        f"Cap on files read (default {_OWU_DEFAULT_MAX_FILES}, max "
                        f"{_OWU_HARD_MAX_FILES}); unread filenames still listed to refine "
                        "the filter."
                    ),
                },
                "max_chars_per_file": {
                    "type": "integer",
                    "description": (
                        f"Per-file char cap (default {_OWU_PER_FILE_CHAR_CAP_DEFAULT}, max "
                        f"{_OWU_PER_FILE_CHAR_CAP_HARD}) — raise for large specs, lower when "
                        "reading many files. Truncated files show original length."
                    ),
                },
            },
            required=["collection_name"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_LIST_COLLECTIONS,
        title="List Open WebUI knowledge collections",
        description=(
            "List knowledge collections visible to the OWU token — name, id, description, "
            "owner, no content. Use before ``owu_read_knowledge``. Read-only."
        ),
        inputSchema=McpInputSchema(properties={}),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_LIST_PROMPTS,
        title="List Open WebUI prompt templates",
        description=(
            "List OWU prompt templates (Workspace → Prompts) — command, name, active flag. "
            "Metadata only; fetch the body via ``owu_get_prompt``. Read-only."
        ),
        inputSchema=McpInputSchema(properties={}),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_GET_PROMPT,
        title="Get one Open WebUI prompt template by id",
        description=(
            "Full detail of one prompt template — body, structured ``data``, ``meta``, "
            "tags, version. Use after ``owu_list_prompts``. Read-only."
        ),
        inputSchema=McpInputSchema(
            properties={
                "prompt_id": {
                    "type": "string",
                    "description": (
                        "Prompt id (UUID) from ``owu_list_prompts`` — internal id, not the "
                        "slash command."
                    ),
                },
            },
            required=["prompt_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_LIST_TOOLS,
        title="List Open WebUI tools",
        description=(
            "List OWU tools (Workspace → Tools) — Python functions, distinct from skills. "
            "Metadata only; fetch source via ``owu_get_tool``. Read-only."
        ),
        inputSchema=McpInputSchema(properties={}),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_GET_TOOL,
        title="Get one Open WebUI tool by id",
        description=(
            "Full Python source + function specs for one tool, from ``owu_list_tools``. Read-only."
        ),
        inputSchema=McpInputSchema(
            properties={
                "tool_id": {
                    "type": "string",
                    "description": ("Tool id (UUID) as returned by ``owu_list_tools``."),
                },
            },
            required=["tool_id"],
        ),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_LIST_SKILLS,
        title="List Open WebUI skills",
        description=(
            "List OWU skills (Workspace → Skills) — reusable instruction sets, distinct "
            "from tools. Metadata only; fetch body via ``owu_get_skill``. Read-only."
        ),
        inputSchema=McpInputSchema(properties={}),
    ),
    McpToolDescriptor(
        name=McpToolName.OWU_GET_SKILL,
        title="Get one Open WebUI skill by id",
        description=(
            "Full instruction body (Markdown/text) + metadata for one skill, from "
            "``owu_list_skills``. Read-only."
        ),
        inputSchema=McpInputSchema(
            properties={
                "skill_id": {
                    "type": "string",
                    "description": ("Skill id (UUID) as returned by ``owu_list_skills``."),
                },
            },
            required=["skill_id"],
        ),
    ),
]

_SEARCH_TOOLS: list[McpToolDescriptor] = [
    McpToolDescriptor(
        name=McpToolName.WEB_SEARCH,
        title="Search the web (self-hosted SearXNG)",
        description=(
            "Search the web via self-hosted SearXNG — title, URL, date, snippet per "
            "result, relevance-filtered by default. For latest/lookup queries also embeds "
            "page text of top hits inline. Canonical sources (allowlisted official domains, "
            "WEB_SEARXNG_CANONICAL_HOSTS) are preferred to the top position for latest/lookup "
            "queries. Do not search when the user's supplied text or local "
            "reasoning already answers the question. One call normally supplies enough sources: "
            "do not repeat a semantically equivalent query. If one promising result needs more "
            "detail and a URL-fetch tool is available, fetch that URL instead of searching again; "
            "refine the query only when the returned evidence is genuinely insufficient. Read-only."
        ),
        inputSchema=McpInputSchema(
            properties={
                "query": {
                    "type": "string",
                    "description": "Search query — concise keywords work best.",
                },
                "language": {
                    "type": "string",
                    "description": "ISO 639-1 result language (e.g. sk, en); default auto.",
                },
                "time_range": {
                    "type": "string",
                    "enum": [m.value for m in SearchTimeRange],
                    "description": "Freshness window for 'latest'/news queries.",
                },
                "categories": {
                    "type": "string",
                    "description": (
                        "Comma-separated SearXNG categories (general, news, it, "
                        "science, …); default general,news."
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "Max results to return (default 7, clamped server-side).",
                },
                "filter": {
                    "type": "boolean",
                    "description": (
                        "Relevance-filter the snippets (default true); false = raw engine output."
                    ),
                },
                "include_content": {
                    "type": "boolean",
                    "description": (
                        "Append page text of top results. Default true for latest/lookup "
                        "queries, false for listing ones."
                    ),
                },
            },
            required=["query"],
        ),
    ),
]
