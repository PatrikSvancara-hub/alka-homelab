"""MCP result + envelope builders and row→text formatters.

Split out of ``mcp_service`` (MCP refactor). Pure helpers with no state:

  * ``_ok`` / ``_err``      — tool-call result payloads (``isError`` flag).
  * ``_success`` / ``_failure`` — JSON-RPC 2.0 envelopes.
  * ``_project_to_text`` / ``_task_to_line`` — render DB rows for tool output.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from src.common.api.mcp import (
    McpJsonRpcErrorBody,
    McpJsonRpcFailure,
    McpJsonRpcSuccess,
    McpToolCallResult,
)
from src.db.repositories.session_project_repository import SessionProjectRow
from src.db.repositories.session_task_repository import SessionTaskRow


def _ok(text: str) -> McpToolCallResult:
    return McpToolCallResult.from_text(text)


def _err(message: str) -> McpToolCallResult:
    return McpToolCallResult.error(message)


def _success(
    req_id: int | str | None,
    result: dict[str, Any],
) -> McpJsonRpcSuccess:
    return McpJsonRpcSuccess(jsonrpc="2.0", id=req_id, result=result)


def _failure(
    req_id: int | str | None,
    code: int,
    message: str,
) -> McpJsonRpcFailure:
    return McpJsonRpcFailure(
        jsonrpc="2.0",
        id=req_id,
        error=McpJsonRpcErrorBody(code=code, message=message),
    )


def _paginate[RowT](rows: Sequence[RowT], limit: int) -> tuple[list[RowT], str]:
    """Trim a ``limit + 1`` probe back to ``limit`` and describe the cut.

    Listing tools ask the repository for one row more than they intend to
    render. Getting it back proves more rows exist without a second
    ``COUNT(*)``, so a truncated listing can say so — a silently clipped
    "full snapshot" is worse than a short one, because the model treats
    the tail as absent rather than unseen.
    """
    if len(rows) > limit:
        return list(rows[:limit]), (
            f"\n… more than {limit} rows exist — showing the first {limit}. "
            f"Narrow the query (status / project_id) to see the rest."
        )
    return list(rows), ""


def _project_to_line(row: SessionProjectRow, *, current_session_id: str = "") -> str:
    """One-line project entry for ``list_projects``.

    The originating session is printed only when it is not the caller's,
    which flags rows recovered from a previous OpenCode run without
    adding noise to the common single-session listing.
    """
    origin = "" if row.session_id == current_session_id else f" (session {row.session_id})"
    return f"  #{row.id} [{row.status}] {row.title}{origin} — updated {row.updated_at.isoformat()}"


def _project_to_text(row: SessionProjectRow) -> str:
    status_marker = f"[{row.status}]"
    template_line = f"\nTemplate ref: {row.template_ref}" if row.template_ref else ""
    desc_line = f"\n{row.description}" if row.description else ""
    return (
        f"Project #{row.id} {status_marker} {row.title}"
        f"{desc_line}{template_line}\n"
        f"Created: {row.created_at.isoformat()} — "
        f"Updated: {row.updated_at.isoformat()}"
    )


def _task_to_line(row: SessionTaskRow) -> str:
    desc_line = f"\n     {row.description}" if row.description else ""
    note = f" — {row.result_note}" if row.result_note else ""
    return f"  {row.seq}. [{row.status}] #{row.id} {row.title}{note}{desc_line}"


def _task_to_line_lean(row: SessionTaskRow) -> str:
    """Same as ``_task_to_line`` minus ``description`` — for ``list_open_tasks``.

    Description text is often the bulk of a task row; a session with many
    open tasks pays for all of it on every listing call even when the
    caller only wants "what's open". ``get_open_task_detail`` returns the full
    ``_task_to_line`` shape when the description is actually needed.
    """
    note = f" — {row.result_note}" if row.result_note else ""
    return f"  {row.seq}. [{row.status}] #{row.id} {row.title}{note}"
