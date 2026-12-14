"""Lifecycle vocabulary for CliSessionProject and CliSessionTask."""

from __future__ import annotations

from enum import StrEnum


class CliSessionStatus(StrEnum):
    """Status values stored in ``cli_session_projects.status`` and
    ``cli_session_tasks.status``.

    Mirrors the SQL CHECK constraint declared in the
    ``p8q9r0s1t2u3_add_cli_session_projects_and_tasks`` migration —
    keep them aligned. Every consumer (entity defaults, repository
    SQL bind params, MCP tool implementations, context-builder
    project block) MUST reach for this enum instead of repeating the
    string literal.

    ``StrEnum`` so members compare equal to the underlying SQL value:
    callers can hand the enum member directly to SQLAlchemy bind
    parameters and to ``server_default`` declarations without
    sprinkling ``.value`` everywhere.

      * ``OPEN``      — newly created; injected into context, counted
                        against the project's "open count" rollup.
      * ``DONE``      — explicitly completed via
                        ``mark_task_done`` (task) or
                        ``close_project`` (project), or
                        auto-closed by the cascade in
                        ``mark_task_done`` when the last open task
                        under a project closes.
      * ``CANCELLED`` — task explicitly cancelled by
                        ``cancel_task``. Counts towards completion
                        for the cascade so a fully-cancelled project
                        still auto-closes rather than getting
                        stranded "open".
    """

    OPEN = "open"
    DONE = "done"
    CANCELLED = "cancelled"
