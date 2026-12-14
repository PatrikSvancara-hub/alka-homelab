"""
MCP tool name registry — single source of truth for the public tool
identifiers exposed over the ``/api/v1/mcp`` JSON-RPC surface.

The MCP wire protocol is a string contract: clients (OpenCode CLI,
n8n, scripted curl) discover names via ``tools/list`` and invoke them
via ``tools/call``. The same literal therefore appears at two
physically separated callsites inside
:mod:`src.services.api.mcp_service`:

  * tool **registration** inside the ``_TOOLS`` catalogue, and
  * tool **dispatch** inside the ``_execute_tool`` chain.

Funnelling both callsites through this enum turns a future typo on
one side into an obvious mismatch at the other rather than a silent
``unknown tool`` 404 at runtime. The read-only architectural invariant
— no write tool against OWU is registered — is checked separately by
``test_tools_list_returns_catalogue.forbidden`` in
``tests/test_mcp_endpoint.py``; adding a member here does NOT register
a tool by itself.

``StrEnum`` keeps each member identical to its wire literal so callers
that compare against a raw string (incoming JSON-RPC payloads, log
lines, legacy tests) continue to work without ``.value`` indirection.
"""

from __future__ import annotations

from enum import StrEnum


class McpToolName(StrEnum):
    """Canonical wire identifiers for every Alka-Homelab MCP tool.

    Grouped by domain, in source order matching the ``_TOOLS``
    catalogue so the registration block in
    :mod:`src.services.api.mcp_service` reads top to bottom:

      * **Session tasks / projects** — explicit goal tracking backed by
        the ``cli_session_projects`` / ``cli_session_tasks`` tables.
        Phase 2 of plan_session_continuity.md. ``list_projects`` (F1) is
        the recovery entry point: everything else needs an id the model
        may have lost to ``/compact`` or an OpenCode restart.
      * **OWU read-only bridge** — proxies the Open WebUI workspace
        (knowledge collections, prompt templates, tools, skills) for
        read-only access from headless CLI clients. OWU 0.6.40+ keeps
        tools (Python functions, admin-only) and skills (reusable
        instruction sets) in **separate** workspaces; the MCP surface
        exposes a distinct list/get pair per kind.
      * **Web search** — self-hosted SearXNG proxy with the qwen3
        relevance filter (plan_opencode_searxng_websearch F2).
    """

    CREATE_PROJECT = "create_project"
    CREATE_TASK = "create_task"
    MARK_TASK_DONE = "mark_task_done"
    LIST_PROJECTS = "list_projects"
    LIST_OPEN_TASKS = "list_open_tasks"
    GET_OPEN_TASK_DETAIL = "get_open_task_detail"
    LIST_PROJECT_TASKS = "list_project_tasks"
    CLOSE_PROJECT = "close_project"
    GET_PROJECT_CONTEXT = "get_project_context"
    GET_TASK_CONTEXT = "get_task_context"
    RECORD_WORK_EVENT = "record_work_event"
    LIST_RELATED_EVENTS = "list_related_events"
    ADD_TASK_DEPENDENCY = "add_task_dependency"

    OWU_READ_KNOWLEDGE = "owu_read_knowledge"
    OWU_LIST_COLLECTIONS = "owu_list_collections"
    OWU_LIST_PROMPTS = "owu_list_prompts"
    OWU_GET_PROMPT = "owu_get_prompt"
    OWU_LIST_TOOLS = "owu_list_tools"
    OWU_GET_TOOL = "owu_get_tool"
    OWU_LIST_SKILLS = "owu_list_skills"
    OWU_GET_SKILL = "owu_get_skill"

    WEB_SEARCH = "web_search"
