"""``mcp.alka`` — the Open WebUI bridge + session task/project MCP server.

Implements :class:`IMcpService` and exposes a read-only bridge to the
Open WebUI workspace (knowledge / prompts / tools / skills) plus
Alka's own session task/project tracking to MCP-compatible clients —
primarily **OpenCode CLI 1.17.x**, plus any HTTP client that speaks
MCP (n8n, custom).

The endpoint is mounted at ``POST /api/v1/mcp``.

Web search (``web_search``) uses its own MCP server at ``/api/v1/mcp/search``
with the same Bearer authentication. OpenCode can enable it independently
of the OWU bridge and project/task tools.

OpenCode's config declares this server as ``mcp.alka``:

    {
      "mcp": {
        "alka": {
          "type": "remote",
          "url": "http://<STACK_HOSTNAME>/api/v1/mcp",
          "headers": { "Authorization": "Bearer ${ALKA_API_KEY}" },
          "enabled": true
        }
      }
    }

Three lifecycle methods OpenCode invokes are implemented in the shared
base class (:class:`McpProtocolServiceBase`):

    * ``initialize``         — handshake; advertises tool capability.
    * ``tools/list``         — discovery of available tools.
    * ``tools/call``         — execute one tool with args.

Tools exposed:

    Session tasks / projects (``cli_session_projects`` / ``cli_session_tasks``):
      * ``create_project``      — open or replay a project goal.
      * ``create_task``         — append a single planned task.
      * ``mark_task_done``      — terminal state transition.
      * ``list_projects``       — find project ids (recovery entry point).
      * ``list_open_tasks``     — fetch open tasks for the session, titles only.
      * ``get_open_task_detail`` — same as above, with each task's full description.
      * ``list_project_tasks``  — full task feed for one project.
      * ``close_project``       — terminal state for the project row.

    OWU read-only bridge (via ``OwuKnowledgeService``):
      * ``owu_list_collections`` — discovery of knowledge bases.
      * ``owu_read_knowledge``   — read files from a collection.
      * ``owu_list_prompts``     — slash-command templates.
      * ``owu_get_prompt``       — one template with params + meta.
      * ``owu_list_tools``       — tool catalogue (Python functions),
        metadata only.
      * ``owu_get_tool``         — one tool with Python source.
      * ``owu_list_skills``      — skill catalogue (instruction
        sets), metadata only.
      * ``owu_get_skill``        — one skill with full content body.

OWU is the single source of truth for knowledge / prompts / tools / skills —
all writes happen in the OWU UI. CLI clients use this MCP surface
strictly read-only; if the model decides new content belongs in the
knowledge base it suggests a local ``suggested_kb_entry.md`` file for
the user to upload manually.

Auth: the FastAPI dependency :func:`require_api_key` lives in
:mod:`src.services.api.api_key_auth` — it is the shared strict
Bearer ``sk-`` gate used by every headless API_KEY surface (MCP,
OpenCode CLI). MCP business logic stays in this module; auth is a
cross-cutting concern owned by the dedicated module so swapping the
HTTP route, or introducing additional API_KEY surfaces, does not
require duplicating the auth code.

Error model: protocol-level failures (unknown method, bad params)
return :class:`McpJsonRpcFailure` with one of the standard JSON-RPC
codes. Application-level failures inside a ``tools/call`` (missing
argument, name not found) surface as :class:`McpJsonRpcSuccess`
carrying a :class:`McpToolCallResult` with ``isError: true`` per MCP
spec.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.common.api.mcp import (
    McpToolCallResult,
)
from src.common.enums import CliSessionStatus
from src.common.enums.mcp.tool_name import McpToolName
from src.db.repositories import (
    session_command_receipt_repository,
    session_project_repository,
    session_registry_event_repository,
    session_task_repository,
)
from src.interfaces.mcp.i_task_lifecycle_service import ITaskLifecycleService
from src.interfaces.owu.i_owu_knowledge_service import IOwuKnowledgeService
from src.services.api.mcp.catalog import (
    _LIST_OPEN_TASKS_LIMIT,
    _LIST_PROJECT_TASKS_LIMIT,
    _LIST_PROJECTS_DEFAULT_LIMIT,
    _LIST_PROJECTS_MAX_LIMIT,
    _OWU_DEFAULT_MAX_FILES,
    _OWU_HARD_MAX_FILES,
    _OWU_PER_FILE_CHAR_CAP_DEFAULT,
    _OWU_PER_FILE_CHAR_CAP_HARD,
    _SCOPE_SESSION,
    _TOOLS,
)
from src.services.api.mcp.protocol_base import McpProtocolServiceBase
from src.services.api.mcp.results import (
    _err,
    _ok,
    _paginate,
    _project_to_line,
    _project_to_text,
    _task_to_line,
    _task_to_line_lean,
)
from src.services.api.mcp.session import (
    _require_positive_int,
    _require_session_id,
    _require_tasks_enabled,
    _require_user_id,
    _resolve_scope,
)
from src.services.api.mcp.task_lifecycle_service import TaskLifecycleService
from src.services.owu.owu_knowledge_service import (
    OwuKnowledgeError,
    OwuKnowledgeService,
)

logger = logging.getLogger(__name__)

_REPAIRABLE_PAYLOAD_MAX_CHARS = 8192


@dataclass
class _ReceiptScope:
    """A receipt reservation that shares its savepoint with the mutation."""

    session: AsyncSession
    transaction: Any
    receipt_id: int
    release_savepoint: bool

    async def finalize(
        self,
        *,
        response_text: str,
        project_id: int | None,
        task_id: int | None,
        event_ids: tuple[int, ...],
    ) -> None:
        await session_command_receipt_repository.finalize_receipt(
            self.session,
            receipt_id=self.receipt_id,
            response_text=response_text,
            project_id=project_id,
            task_id=task_id,
            event_ids=event_ids,
        )
        if self.release_savepoint:
            await self.transaction.commit()

    async def rollback(self) -> None:
        await self.transaction.rollback()


class McpService(McpProtocolServiceBase):
    """``mcp.alka`` — session task/project tables + the (read-only) Open
    WebUI knowledge bridge. Protocol skeleton (dispatch/initialize/
    tools-list/tools-call) lives in :class:`McpProtocolServiceBase`."""

    _tools = _TOOLS

    def __init__(
        self,
        owu_knowledge_service: IOwuKnowledgeService | None = None,
        task_lifecycle_service: ITaskLifecycleService | None = None,
    ) -> None:
        """Optionally inject a custom OWU backend for tests. Production
        callers leave the argument out and the service constructs the
        default implementation."""
        self._owu = owu_knowledge_service or OwuKnowledgeService()
        self._task_lifecycle = task_lifecycle_service or TaskLifecycleService()

    @staticmethod
    def _idempotency_key(args: dict[str, Any]) -> tuple[str | None, McpToolCallResult | None]:
        key = args.get("idempotency_key")
        if key is None:
            return None, None
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            return None, _err("'idempotency_key' must be a non-empty string up to 128 characters.")
        return key, None

    @staticmethod
    def _request_fingerprint(inputs: dict[str, object]) -> str:
        canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def _reserve_receipt(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        operation: McpToolName,
        idempotency_key: str | None,
        fingerprint_inputs: dict[str, object],
    ) -> _ReceiptScope | McpToolCallResult | None:
        if idempotency_key is None:
            return None

        release_savepoint = session.in_transaction()
        transaction = await session.begin_nested() if release_savepoint else await session.begin()
        fingerprint = self._request_fingerprint(fingerprint_inputs)
        receipt = await session_command_receipt_repository.reserve_receipt(
            session,
            user_id=user_id,
            operation=str(operation),
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
        )
        if receipt is not None:
            return _ReceiptScope(
                session=session,
                transaction=transaction,
                receipt_id=receipt.id,
                release_savepoint=release_savepoint,
            )

        existing = await session_command_receipt_repository.get_receipt(
            session,
            user_id=user_id,
            operation=str(operation),
            idempotency_key=idempotency_key,
        )
        await transaction.rollback()
        if existing is None:
            return _err("server error: idempotency receipt was not found")
        if existing.request_fingerprint != fingerprint:
            return _err("idempotency_key conflicts with a different request.")
        if existing.response_text is None or existing.completed_at is None:
            return _err("server error: idempotency receipt is incomplete")
        return _ok(existing.response_text)

    async def _execute_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        if name == McpToolName.CREATE_PROJECT:
            return await self._tool_create_project(arguments, session)
        if name == McpToolName.CREATE_TASK:
            return await self._tool_create_task(arguments, session)
        if name == McpToolName.MARK_TASK_DONE:
            return await self._tool_mark_task_done(arguments, session)
        if name == McpToolName.LIST_PROJECTS:
            return await self._tool_list_projects(arguments, session)
        if name == McpToolName.LIST_OPEN_TASKS:
            return await self._tool_list_open_tasks(arguments, session)
        if name == McpToolName.GET_OPEN_TASK_DETAIL:
            return await self._tool_get_open_task_detail(arguments, session)
        if name == McpToolName.LIST_PROJECT_TASKS:
            return await self._tool_list_project_tasks(arguments, session)
        if name == McpToolName.CLOSE_PROJECT:
            return await self._tool_close_project(arguments, session)
        if name == McpToolName.ADD_TASK_DEPENDENCY:
            return await self._tool_add_task_dependency(arguments, session)
        if name == McpToolName.GET_PROJECT_CONTEXT:
            return await self._tool_get_project_context(arguments, session)
        if name == McpToolName.GET_TASK_CONTEXT:
            return await self._tool_get_task_context(arguments, session)
        if name == McpToolName.RECORD_WORK_EVENT:
            return await self._tool_record_work_event(arguments, session)
        if name == McpToolName.LIST_RELATED_EVENTS:
            return await self._tool_list_related_events(arguments, session)
        if name == McpToolName.OWU_READ_KNOWLEDGE:
            return await self._tool_owu_read_knowledge(arguments)
        if name == McpToolName.OWU_LIST_COLLECTIONS:
            return await self._tool_owu_list_collections()
        if name == McpToolName.OWU_LIST_PROMPTS:
            return await self._tool_owu_list_prompts()
        if name == McpToolName.OWU_GET_PROMPT:
            return await self._tool_owu_get_prompt(arguments)
        if name == McpToolName.OWU_LIST_TOOLS:
            return await self._tool_owu_list_tools()
        if name == McpToolName.OWU_GET_TOOL:
            return await self._tool_owu_get_tool(arguments)
        if name == McpToolName.OWU_LIST_SKILLS:
            return await self._tool_owu_list_skills()
        if name == McpToolName.OWU_GET_SKILL:
            return await self._tool_owu_get_skill(arguments)
        return _err(f"unknown tool: {name}")

    async def _tool_create_project(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        session_id, err = _require_session_id(args)
        if err is not None:
            return err
        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        title = (args.get("title") or "").strip()
        if not title:
            return _err("'title' is required and must be non-empty.")

        description = args.get("description")
        if description is not None and not isinstance(description, str):
            return _err("'description' must be a string if provided.")

        template_ref = args.get("template_ref")
        if template_ref is not None and not isinstance(template_ref, str):
            return _err("'template_ref' must be a string if provided.")

        idempotency_key, err = self._idempotency_key(args)
        if err is not None:
            return err
        receipt = await self._reserve_receipt(
            session,
            user_id=user_id,
            operation=McpToolName.CREATE_PROJECT,
            idempotency_key=idempotency_key,
            fingerprint_inputs={
                "session_id": session_id,
                "title": title,
                "description": description,
                "template_ref": template_ref,
            },
        )
        if isinstance(receipt, McpToolCallResult):
            return receipt

        lifecycle = await self._task_lifecycle.create_project(
            session,
            session_id=session_id,
            user_id=user_id,
            title=title,
            description=description,
            template_ref=template_ref,
        )
        if lifecycle.error is not None:
            if receipt is not None:
                await receipt.rollback()
            return _err(lifecycle.error)
        row = lifecycle.project
        if row is None:
            if receipt is not None:
                await receipt.rollback()
            return _err("server error: missing created project")
        message = (
            f"Created project #{row.id} '{row.title}' for session "
            f"{session_id} at {row.created_at.isoformat()}."
        )
        if receipt is not None:
            await receipt.finalize(
                response_text=message,
                project_id=row.id,
                task_id=None,
                event_ids=lifecycle.event_ids,
            )
        return _ok(message)

    async def _tool_create_task(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        session_id, err = _require_session_id(args)
        if err is not None:
            return err
        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        title = (args.get("title") or "").strip()
        if not title:
            return _err("'title' is required and must be non-empty.")

        description = (args.get("description") or "").strip() or None

        project_id_raw = args.get("project_id")
        project_id: int | None
        if project_id_raw is None:
            project_id = None
        else:
            try:
                project_id = int(project_id_raw)
            except (TypeError, ValueError):
                return _err("'project_id' must be an integer if provided.")
            if project_id <= 0:
                return _err("'project_id' must be a positive integer.")
        seq_raw = args.get("seq")
        if seq_raw is None:
            seq = 0
        else:
            try:
                seq = int(seq_raw)
            except (TypeError, ValueError):
                return _err("'seq' must be an integer if provided.")

        idempotency_key, err = self._idempotency_key(args)
        if err is not None:
            return err
        receipt = await self._reserve_receipt(
            session,
            user_id=user_id,
            operation=McpToolName.CREATE_TASK,
            idempotency_key=idempotency_key,
            fingerprint_inputs={
                "session_id": session_id,
                "title": title,
                "description": description,
                "project_id": project_id,
                "seq": seq,
            },
        )
        if isinstance(receipt, McpToolCallResult):
            return receipt

        lifecycle = await self._task_lifecycle.create_task(
            session,
            session_id=session_id,
            user_id=user_id,
            title=title,
            project_id=project_id,
            seq=seq,
            description=description,
        )
        if lifecycle.error is not None:
            if receipt is not None:
                await receipt.rollback()
            return _err(lifecycle.error)
        row = lifecycle.task
        if row is None:
            if receipt is not None:
                await receipt.rollback()
            return _err("server error: missing created task")
        message = (
            f"Created task #{row.id} (seq {row.seq}) '{row.title}'"
            + (f" under project #{row.project_id}" if row.project_id else "")
            + "."
        )
        if receipt is not None:
            await receipt.finalize(
                response_text=message,
                project_id=row.project_id,
                task_id=row.id,
                event_ids=lifecycle.event_ids,
            )
        return _ok(message)

    async def _tool_mark_task_done(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        task_id, err = _require_positive_int(args, "task_id")
        if err is not None:
            return err

        result_note = args.get("result_note")
        if result_note is not None and not isinstance(result_note, str):
            return _err("'result_note' must be a string if provided.")

        idempotency_key, err = self._idempotency_key(args)
        if err is not None:
            return err
        receipt = await self._reserve_receipt(
            session,
            user_id=user_id,
            operation=McpToolName.MARK_TASK_DONE,
            idempotency_key=idempotency_key,
            fingerprint_inputs={"task_id": task_id, "result_note": result_note},
        )
        if isinstance(receipt, McpToolCallResult):
            return receipt

        lifecycle = await self._task_lifecycle.mark_task_done(
            session,
            task_id=task_id,
            user_id=user_id,
            result_note=result_note,
        )
        if lifecycle.error is not None:
            if receipt is not None:
                await receipt.rollback()
            return _err(lifecycle.error)
        row = lifecycle.task
        if row is None:
            if receipt is not None:
                await receipt.rollback()
            return _err(f"Task #{task_id} not found.")

        msg = (
            f"Marked task #{row.id} '{row.title}' as done"
            f" at {row.completed_at.isoformat() if row.completed_at else 'now'}."
        )
        if lifecycle.auto_closed:
            project = lifecycle.project
            if project is not None:
                msg += f" Project #{project.id} '{project.title}' auto-closed (no open tasks left)."
        if receipt is not None:
            await receipt.finalize(
                response_text=msg,
                project_id=row.project_id,
                task_id=row.id,
                event_ids=lifecycle.event_ids,
            )
        return _ok(msg)

    async def _tool_list_projects(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        """Session-isolation F1 — the recovery entry point.

        Every other project tool needs an id. Before this tool existed the
        only way to hold one across a ``/compact`` or an OpenCode restart
        was for the model to re-emit it verbatim each turn, and a resumed
        session (fresh transport id) stranded the project for good.
        """
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        scope, err = _resolve_scope(args)
        if err is not None:
            return err

        session_id, sess_err = _require_session_id(args)
        if scope == _SCOPE_SESSION and sess_err is not None:
            return sess_err

        query = (args.get("query") or "").strip() or None

        status = args.get("status")
        if status is not None:
            if not isinstance(status, str):
                return _err("'status' must be a string if provided.")
            if status not in {s.value for s in CliSessionStatus}:
                return _err(
                    f"'status' must be one of {sorted(s.value for s in CliSessionStatus)}.",
                )
        elif query:
            status = None
        else:
            status = CliSessionStatus.OPEN.value

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = _LIST_PROJECTS_DEFAULT_LIMIT
        else:
            try:
                limit = int(limit_raw)
            except (TypeError, ValueError):
                return _err("'limit' must be an integer if provided.")
            limit = max(1, min(limit, _LIST_PROJECTS_MAX_LIMIT))

        rows = await session_project_repository.list_projects(
            session,
            user_id=user_id,
            session_id=session_id if scope == _SCOPE_SESSION else None,
            status=status,
            query=query,
            limit=limit + 1,
        )
        rows, notice = _paginate(rows, limit)

        where = f"session {session_id}" if scope == _SCOPE_SESSION else "all sessions"
        query_note = f" matching {query!r}" if query else ""
        status_label = status.capitalize() if status else "All"
        if not rows:
            hints = []
            if scope == _SCOPE_SESSION:
                hints.append("scope='all' — a resumed session gets a new id")
            if query:
                hints.append("a broader/different query")
            hint = f" Retry with {' or '.join(hints)}." if hints else ""
            no_projects = "No projects" if status is None else f"No {status_label} projects"
            return _ok(f"{no_projects}{query_note} in {where}.{hint}")

        header = f"{status_label} projects{query_note} ({len(rows)}) in {where}:"
        lines = [header] + [_project_to_line(row, current_session_id=session_id) for row in rows]
        return _ok("\n".join(lines) + notice)

    async def _tool_list_open_tasks(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        scope, err = _resolve_scope(args)
        if err is not None:
            return err

        session_id, sess_err = _require_session_id(args)
        if scope == _SCOPE_SESSION and sess_err is not None:
            return sess_err

        project_id: int | None
        if args.get("project_id") is None:
            project_id = None
        else:
            project_id, err = _require_positive_int(args, "project_id")
            if err is not None:
                return err

        rows = await session_task_repository.list_open_tasks(
            session,
            user_id=user_id,
            session_id=session_id if scope == _SCOPE_SESSION else None,
            project_id=project_id,
            limit=_LIST_OPEN_TASKS_LIMIT + 1,
        )
        rows, notice = _paginate(rows, _LIST_OPEN_TASKS_LIMIT)

        if project_id is not None:
            where = f"project #{project_id}"
        elif scope == _SCOPE_SESSION:
            where = f"session {session_id}"
        else:
            where = "all sessions"
        if not rows:
            hint = (
                " Retry with scope='all' — a resumed session gets a new id."
                if scope == _SCOPE_SESSION
                else ""
            )
            return _ok(f"No open tasks in {where}.{hint}")

        lines = [f"Open tasks ({len(rows)}) for {where}:"] + [
            _task_to_line_lean(row) for row in rows
        ]
        return _ok("\n".join(lines) + notice)

    async def _tool_get_open_task_detail(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        """Same as ``_tool_list_open_tasks``, minus the lean rendering.

        Identical filters/scope; the only difference is ``_task_to_line``
        (with ``description``) instead of ``_task_to_line_lean``. Kept as a
        separate tool rather than a parameter on ``list_open_tasks`` so the
        cheap listing path never pays for description text it didn't ask for.
        """
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        scope, err = _resolve_scope(args)
        if err is not None:
            return err

        session_id, sess_err = _require_session_id(args)
        if scope == _SCOPE_SESSION and sess_err is not None:
            return sess_err

        project_id: int | None
        if args.get("project_id") is None:
            project_id = None
        else:
            project_id, err = _require_positive_int(args, "project_id")
            if err is not None:
                return err

        rows = await session_task_repository.list_open_tasks(
            session,
            user_id=user_id,
            session_id=session_id if scope == _SCOPE_SESSION else None,
            project_id=project_id,
            limit=_LIST_OPEN_TASKS_LIMIT + 1,
        )
        rows, notice = _paginate(rows, _LIST_OPEN_TASKS_LIMIT)

        if project_id is not None:
            where = f"project #{project_id}"
        elif scope == _SCOPE_SESSION:
            where = f"session {session_id}"
        else:
            where = "all sessions"
        if not rows:
            hint = (
                " Retry with scope='all' — a resumed session gets a new id."
                if scope == _SCOPE_SESSION
                else ""
            )
            return _ok(f"No open tasks in {where}.{hint}")

        lines = [f"Open tasks ({len(rows)}) for {where}:"] + [_task_to_line(row) for row in rows]
        return _ok("\n".join(lines) + notice)

    async def _tool_list_project_tasks(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        project_id, err = _require_positive_int(args, "project_id")
        if err is not None:
            return err

        project = await session_project_repository.get_project(
            session,
            project_id=project_id,
            user_id=user_id,
        )
        if project is None:
            return _err(f"Project #{project_id} not found.")

        rows = await session_task_repository.list_project_tasks(
            session,
            user_id=user_id,
            project_id=project_id,
            limit=_LIST_PROJECT_TASKS_LIMIT + 1,
        )
        rows, notice = _paginate(rows, _LIST_PROJECT_TASKS_LIMIT)
        header = _project_to_text(project)
        if not rows:
            return _ok(f"{header}\n\n(no tasks yet)")
        lines = [header, "\nTasks:"] + [_task_to_line(row) for row in rows]
        return _ok("\n".join(lines) + notice)

    async def _tool_add_task_dependency(
        self, args: dict[str, Any], session: AsyncSession
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate
        user_id, err = _require_user_id(args)
        if err is not None:
            return err
        task_id, err = _require_positive_int(args, "task_id")
        if err is not None:
            return err
        depends_on_task_id, err = _require_positive_int(args, "depends_on_task_id")
        if err is not None:
            return err
        lifecycle = await self._task_lifecycle.add_task_dependency(
            session,
            task_id=task_id,
            depends_on_task_id=depends_on_task_id,
            user_id=user_id,
        )
        if lifecycle.error is not None:
            return _err(lifecycle.error)
        return _ok(f"Task #{task_id} now depends on task #{depends_on_task_id}.")

    async def _tool_list_related_events(
        self, args: dict[str, Any], session: AsyncSession
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate
        user_id, err = _require_user_id(args)
        if err is not None:
            return err
        project_id, task_id, err = self._event_target(args)
        if err is not None:
            return err
        event_type = args.get("event_type")
        if (
            event_type is not None
            and event_type not in session_registry_event_repository.GENERIC_EVENT_TYPES
        ):
            return _err("'event_type' must be a supported generic event type.")
        limit = self._bounded_limit(args.get("limit"), default=20, maximum=100)
        if limit is None:
            return _err("'limit' must be an integer if provided.")
        rows = await session_registry_event_repository.list_related_events(
            session,
            user_id=user_id,
            project_id=project_id,
            task_id=task_id,
            event_type=event_type,
            limit=limit + 1,
        )
        rows, notice = _paginate(rows, limit)
        target = f"project #{project_id}" if project_id is not None else f"task #{task_id}"
        if not rows:
            return _ok(f"No related work events for {target}.")
        lines = [f"Related work events ({len(rows)}) for {target}:"]
        lines.extend(self._event_to_line(row) for row in rows)
        return _ok("\n".join(lines) + notice)

    async def _tool_get_project_context(
        self, args: dict[str, Any], session: AsyncSession
    ) -> McpToolCallResult:
        user_id, err = _require_user_id(args)
        if err is not None:
            return err
        project_id, err = _require_positive_int(args, "project_id")
        if err is not None:
            return err
        project = await session_project_repository.get_project(
            session, project_id=project_id, user_id=user_id
        )
        if project is None:
            return _err(f"Project #{project_id} not found.")
        limit = self._bounded_limit(args.get("event_limit"), default=5, maximum=20)
        if limit is None:
            return _err("'event_limit' must be an integer if provided.")
        tasks = await session_task_repository.list_project_tasks(
            session, user_id=user_id, project_id=project_id, limit=_LIST_PROJECT_TASKS_LIMIT + 1
        )
        tasks, task_notice = _paginate(tasks, _LIST_PROJECT_TASKS_LIMIT)
        events = await session_registry_event_repository.list_related_events(
            session,
            user_id=user_id,
            project_id=project_id,
            task_id=None,
            event_type=None,
            limit=limit + 1,
        )
        events, event_notice = _paginate(events, limit)
        lines = [_project_to_text(project), "\nTasks:"]
        if tasks:
            for row in tasks:
                readiness = await session_task_repository.get_task_readiness(
                    session, task_id=row.id, user_id=user_id
                )
                label = "ready" if readiness.ready else f"blocked: {readiness.unresolved_count}"
                lines.append(f"{_task_to_line(row)} [{label}]")
        else:
            lines.append("  (no tasks yet)")
        lines.append("\nLatest work events:")
        lines.extend(self._event_to_line(row) for row in events) if events else lines.append(
            "  (none)"
        )
        return _ok("\n".join(lines) + task_notice + event_notice)

    async def _tool_get_task_context(
        self, args: dict[str, Any], session: AsyncSession
    ) -> McpToolCallResult:
        user_id, err = _require_user_id(args)
        if err is not None:
            return err
        task_id, err = _require_positive_int(args, "task_id")
        if err is not None:
            return err
        task = await session_task_repository.get_task(session, task_id=task_id, user_id=user_id)
        if task is None:
            return _err(f"Task #{task_id} not found.")
        limit = self._bounded_limit(args.get("event_limit"), default=5, maximum=20)
        if limit is None:
            return _err("'event_limit' must be an integer if provided.")
        events = await session_registry_event_repository.list_related_events(
            session,
            user_id=user_id,
            project_id=None,
            task_id=task_id,
            event_type=None,
            limit=limit + 1,
        )
        events, notice = _paginate(events, limit)
        readiness = await session_task_repository.get_task_readiness(
            session, task_id=task.id, user_id=user_id
        )
        readiness_label = "ready" if readiness.ready else f"blocked: {readiness.unresolved_count}"
        lines = [_task_to_line(task), f"Readiness: {readiness_label}", "\nLatest work events:"]
        lines.extend(self._event_to_line(row) for row in events) if events else lines.append(
            "  (none)"
        )
        return _ok("\n".join(lines) + notice)

    async def _tool_record_work_event(
        self, args: dict[str, Any], session: AsyncSession
    ) -> McpToolCallResult:
        user_id, err = _require_user_id(args)
        if err is not None:
            return err
        project_id, task_id, err = self._event_target(args)
        if err is not None:
            return err
        event_type, payload = args.get("event_type"), args.get("payload")
        if isinstance(payload, str):
            if len(payload) > _REPAIRABLE_PAYLOAD_MAX_CHARS:
                return _err(
                    f"'payload' string form exceeds {_REPAIRABLE_PAYLOAD_MAX_CHARS} characters."
                )
            try:
                decoded = json.loads(payload)
            except json.JSONDecodeError:
                return _err("'payload' arrived as a string that is not valid JSON.")
            if not isinstance(decoded, dict):
                return _err("'payload' string must decode to a JSON object.")
            payload = decoded
        if not isinstance(event_type, str):
            return _err("'event_type' is required and must be a string.")
        if not isinstance(payload, dict):
            return _err("'payload' is required and must be a JSON object.")
        artifact_uri, artifact_sha256 = args.get("artifact_uri"), args.get("artifact_sha256")
        if artifact_uri is not None and not isinstance(artifact_uri, str):
            return _err("'artifact_uri' must be a string if provided.")
        if artifact_sha256 is not None and not isinstance(artifact_sha256, str):
            return _err("'artifact_sha256' must be a string if provided.")
        try:
            session_registry_event_repository.validate_generic_event(event_type, payload)
        except ValueError as exc:
            return _err(str(exc))
        if artifact_uri is not None and (not artifact_uri or len(artifact_uri) > 2048):
            return _err("invalid artifact_uri")
        if artifact_sha256 is not None and (
            artifact_uri is None
            or len(artifact_sha256) != 64
            or any(char not in "0123456789abcdef" for char in artifact_sha256)
        ):
            return _err("invalid artifact_sha256")
        try:
            idempotency_key, key_err = self._idempotency_key(args)
            if key_err is not None:
                return key_err
            receipt = await self._reserve_receipt(
                session,
                user_id=user_id,
                operation=McpToolName.RECORD_WORK_EVENT,
                idempotency_key=idempotency_key,
                fingerprint_inputs={
                    "project_id": project_id,
                    "task_id": task_id,
                    "event_type": event_type,
                    "payload": payload,
                    "artifact_uri": artifact_uri,
                    "artifact_sha256": artifact_sha256,
                },
            )
            if isinstance(receipt, McpToolCallResult):
                return receipt
            lifecycle = await self._task_lifecycle.record_work_event(
                session,
                user_id=user_id,
                project_id=project_id,
                task_id=task_id,
                event_type=event_type,
                payload=payload,
                artifact_uri=artifact_uri,
                artifact_sha256=artifact_sha256,
            )
        except ValueError as exc:
            return _err(str(exc))
        if lifecycle.error is not None:
            if receipt is not None:
                await receipt.rollback()
            return _err(lifecycle.error)
        target = f"project #{project_id}" if project_id is not None else f"task #{task_id}"
        message = f"Recorded {event_type} event for {target}."
        if receipt is not None:
            receipt_project_id = project_id
            if receipt_project_id is None and lifecycle.task is not None:
                receipt_project_id = lifecycle.task.project_id
            await receipt.finalize(
                response_text=message,
                project_id=receipt_project_id,
                task_id=task_id,
                event_ids=lifecycle.event_ids,
            )
        return _ok(message)

    @staticmethod
    def _bounded_limit(value: object, *, default: int, maximum: int) -> int | None:
        if value is None:
            return default
        try:
            return max(1, min(int(value), maximum))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _event_target(
        args: dict[str, Any],
    ) -> tuple[int | None, int | None, McpToolCallResult | None]:
        project_id = args.get("project_id")
        task_id = args.get("task_id")
        if (project_id is None) == (task_id is None):
            return None, None, _err("Provide exactly one of 'project_id' or 'task_id'.")
        key = "project_id" if project_id is not None else "task_id"
        target, err = _require_positive_int(args, key)
        return (target, None, err) if key == "project_id" else (None, target, err)

    @staticmethod
    def _event_to_line(row: session_registry_event_repository.SessionRegistryEventRow) -> str:
        return (
            f"  #{row.id} [{row.event_type}] {row.payload.get('summary', '')} ({row.occurred_at})"
        )

    async def _tool_close_project(
        self,
        args: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        gate = _require_tasks_enabled()
        if gate is not None:
            return gate

        user_id, err = _require_user_id(args)
        if err is not None:
            return err

        project_id, err = _require_positive_int(args, "project_id")
        if err is not None:
            return err

        idempotency_key, err = self._idempotency_key(args)
        if err is not None:
            return err
        receipt = await self._reserve_receipt(
            session,
            user_id=user_id,
            operation=McpToolName.CLOSE_PROJECT,
            idempotency_key=idempotency_key,
            fingerprint_inputs={"project_id": project_id},
        )
        if isinstance(receipt, McpToolCallResult):
            return receipt

        lifecycle = await self._task_lifecycle.close_project(
            session,
            project_id=project_id,
            user_id=user_id,
        )
        if lifecycle.error is not None:
            if receipt is not None:
                await receipt.rollback()
            return _err(lifecycle.error)
        row = lifecycle.project
        if row is None:
            if receipt is not None:
                await receipt.rollback()
            return _err(f"Project #{project_id} not found.")
        message = f"Closed project #{row.id} '{row.title}' at {row.updated_at.isoformat()}."
        if receipt is not None:
            await receipt.finalize(
                response_text=message,
                project_id=row.id,
                task_id=None,
                event_ids=lifecycle.event_ids,
            )
        return _ok(message)

    async def _tool_owu_read_knowledge(
        self,
        args: dict[str, Any],
    ) -> McpToolCallResult:
        """Proxy to the Open WebUI knowledge bridge.

        Reads raw file content (extracted plaintext as OWU stored it)
        and returns it as one concatenated text block. The model never
        sees OWU's vector store, embedding model, or schema — just the
        per-file plaintext + filenames left unread so it can refine
        the filter on the next call.
        """
        collection_name = (args.get("collection_name") or "").strip()
        if not collection_name:
            return _err("'collection_name' is required and must be non-empty.")

        file_filter_raw = args.get("file_filter") or ""
        if not isinstance(file_filter_raw, str):
            return _err("'file_filter' must be a string if provided.")
        file_filter = file_filter_raw.strip().lower()

        try:
            max_files_requested = int(
                args.get("max_files") or _OWU_DEFAULT_MAX_FILES,
            )
        except (TypeError, ValueError):
            return _err("'max_files' must be an integer if provided.")
        max_files = max(1, min(max_files_requested, _OWU_HARD_MAX_FILES))

        try:
            max_chars_requested = int(
                args.get("max_chars_per_file") or _OWU_PER_FILE_CHAR_CAP_DEFAULT,
            )
        except (TypeError, ValueError):
            return _err(
                "'max_chars_per_file' must be an integer if provided.",
            )
        max_chars_per_file = max(
            1,
            min(max_chars_requested, _OWU_PER_FILE_CHAR_CAP_HARD),
        )

        try:
            collections = await self._owu.list_collections()
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        match = next(
            (c for c in collections if c.name.lower() == collection_name.lower()),
            None,
        )
        if match is None:
            names = sorted(c.name for c in collections)
            available = ", ".join(names) if names else "(none)"
            return _err(
                f"OWU collection '{collection_name}' not found. Available: {available}.",
            )

        try:
            detail = await self._owu.get_collection(match.id)
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        if file_filter:
            matched = [f for f in detail.files if file_filter in f.display_name.lower()]
        else:
            matched = list(detail.files)

        if not matched:
            available = ", ".join(f.display_name for f in detail.files[:10]) or "(empty collection)"
            return _err(
                f"No files in '{collection_name}' match filter "
                f"'{file_filter}'. First files: {available}.",
            )

        to_read = matched[:max_files]
        lines: list[str] = [
            f"=== Collection: {detail.name} "
            f"({len(detail.files)} files total, "
            f"{len(matched)} matched filter, "
            f"reading {len(to_read)}) ===",
        ]

        for file in to_read:
            if file.content is not None:
                raw = file.content
            else:
                try:
                    raw = await self._owu.get_file_content(file.id)
                except OwuKnowledgeError as exc:
                    lines.append(
                        f"\n--- File: {file.display_name} — unreadable: {exc} ---",
                    )
                    continue

            full_len = len(raw)
            truncated = raw[:max_chars_per_file]
            note = (
                ""
                if full_len <= max_chars_per_file
                else (
                    f" (truncated to {max_chars_per_file} of "
                    f"{full_len} chars — raise ``max_chars_per_file`` "
                    "if you need the rest)"
                )
            )
            lines.append(
                f"\n--- File: {file.display_name} ({full_len} chars{note}) ---\n{truncated}",
            )

        unread = matched[max_files:]
        if unread:
            unread_names = ", ".join(f.display_name for f in unread)
            lines.append(
                f"\n--- {len(unread)} more matched file(s) not read this round: {unread_names} ---",
            )

        return _ok("\n".join(lines))

    async def _tool_owu_list_collections(self) -> McpToolCallResult:
        """List knowledge collections — one line per collection.

        Returns id + name + description so the model can pick the right
        collection_name to pass to ``owu_read_knowledge``.
        """
        try:
            collections = await self._owu.list_collections()
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        if not collections:
            return _ok(
                "No knowledge collections in this OWU workspace yet. "
                "Use the OWU UI (Workspace → Knowledge) to create one.",
            )

        lines = [f"Knowledge collections ({len(collections)}):", ""]
        for col in collections:
            desc = f" — {col.description}" if col.description else ""
            lines.append(f"- {col.name}{desc} [id={col.id}]")
        return _ok("\n".join(lines))

    async def _tool_owu_list_prompts(self) -> McpToolCallResult:
        """List prompt-template metadata — no body.

        Same shape pattern as ``owu_list_tools``/``owu_list_skills``:
        the catalogue listing stays compact regardless of how many
        templates exist or how long their bodies are; the model fetches
        one full body via ``owu_get_prompt`` when it decides to read it.
        """
        try:
            prompts = await self._owu.list_prompts()
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        if not prompts:
            return _ok(
                "No prompt templates in this OWU workspace yet. "
                "Use the OWU UI (Workspace → Prompts) to create one — "
                "the CLI does not write to OWU.",
            )

        lines = [f"Prompt templates ({len(prompts)}):"]
        for p in prompts:
            active = "" if p.is_active else " (inactive)"
            lines.append(f"  /{p.command} — {p.name}{active} [id={p.id or '?'}]")
        return _ok("\n".join(lines))

    async def _tool_owu_get_prompt(
        self,
        args: dict[str, Any],
    ) -> McpToolCallResult:
        """Fetch one prompt template with parameters + metadata."""
        prompt_id = (args.get("prompt_id") or "").strip()
        if not prompt_id:
            return _err("'prompt_id' is required and must be non-empty.")

        try:
            detail = await self._owu.get_prompt(prompt_id)
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        meta_desc = (detail.meta or {}).get("description") if detail.meta else None
        tags = ", ".join(detail.tags) if detail.tags else "(none)"
        active = "active" if detail.is_active else "inactive"

        lines = [
            f"=== Prompt: /{detail.command} — {detail.name} ({active}) ===",
            f"Id: {detail.id or '?'}",
            f"Tags: {tags}",
        ]
        if meta_desc:
            lines.append(f"Description: {meta_desc}")
        if detail.data:
            lines.append(
                f"Parameters: {json.dumps(detail.data, ensure_ascii=False)}",
            )
        lines.extend(["", "--- Template ---", detail.content])
        return _ok("\n".join(lines))

    async def _tool_owu_list_tools(self) -> McpToolCallResult:
        """List tool metadata — no Python source.

        Use ``owu_get_tool`` to materialise the source of a single
        tool when the model decides it's worth reading. Listing every
        body would balloon the model's context for workspaces with
        many tools.
        """
        try:
            tools = await self._owu.list_tools()
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        if not tools:
            return _ok(
                "No tools in this OWU workspace yet. Use the OWU UI "
                "(Workspace → Tools) to register one — the CLI does "
                "not write to OWU.",
            )

        lines = [f"Tools ({len(tools)}):", ""]
        for t in tools:
            desc = f" — {t.meta.description}" if t.meta and t.meta.description else ""
            lines.append(f"- {t.name}{desc} [id={t.id}]")
        lines.append(
            "\nCall owu_get_tool with one of the id values above to read the Python source.",
        )
        return _ok("\n".join(lines))

    async def _tool_owu_get_tool(
        self,
        args: dict[str, Any],
    ) -> McpToolCallResult:
        """Fetch one tool's Python source and OpenAPI-style specs."""
        tool_id = (args.get("tool_id") or "").strip()
        if not tool_id:
            return _err("'tool_id' is required and must be non-empty.")

        try:
            detail = await self._owu.get_tool(tool_id)
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        meta_desc = detail.meta.description if detail.meta else None
        lines = [
            f"=== Tool: {detail.name} [id={detail.id}] ===",
        ]
        if meta_desc:
            lines.append(f"Description: {meta_desc}")
        if detail.specs:
            lines.extend(
                [
                    "",
                    "--- Specs ---",
                    json.dumps(detail.specs, indent=2, ensure_ascii=False),
                ]
            )
        lines.extend(["", "--- Python source ---", detail.content])
        return _ok("\n".join(lines))

    async def _tool_owu_list_skills(self) -> McpToolCallResult:
        """List skill metadata — no instruction body.

        Use ``owu_get_skill`` to materialise the content of a
        single skill when the model decides it's worth reading. Skills
        are reusable instruction sets — listing every body would
        balloon the model's context for workspaces with many skills.
        """
        try:
            skills = await self._owu.list_skills()
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        if not skills:
            return _ok(
                "No skills in this OWU workspace yet. Use the OWU UI "
                "(Workspace → Skills) to create one — the CLI does "
                "not write to OWU.",
            )

        lines = [f"Skills ({len(skills)}):", ""]
        for s in skills:
            tags_suffix = f" [tags: {', '.join(s.meta.tags)}]" if s.meta and s.meta.tags else ""
            inactive_suffix = "" if s.is_active else " [inactive]"
            desc = f" — {s.description}" if s.description else ""
            lines.append(
                f"- {s.name}{desc}{tags_suffix}{inactive_suffix} [id={s.id}]",
            )
        lines.append(
            "\nCall owu_get_skill with one of the id values above "
            "to read the full instruction body.",
        )
        return _ok("\n".join(lines))

    async def _tool_owu_get_skill(
        self,
        args: dict[str, Any],
    ) -> McpToolCallResult:
        """Fetch one skill's full instruction body + metadata."""
        skill_id = (args.get("skill_id") or "").strip()
        if not skill_id:
            return _err("'skill_id' is required and must be non-empty.")

        try:
            detail = await self._owu.get_skill(skill_id)
        except OwuKnowledgeError as exc:
            return _err(str(exc))

        lines = [f"=== Skill: {detail.name} [id={detail.id}] ==="]
        if detail.description:
            lines.append(f"Description: {detail.description}")
        if detail.meta and detail.meta.tags:
            lines.append(f"Tags: {', '.join(detail.meta.tags)}")
        if not detail.is_active:
            lines.append("Status: inactive (OWU excludes it from injection)")
        lines.extend(["", "--- Content ---", detail.content])
        return _ok("\n".join(lines))
