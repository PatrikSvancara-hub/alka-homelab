"""add description to cli_session_tasks

`cli_session_projects.description` already exists (write-once, set at
create_project, never edited). `cli_session_tasks` had no equivalent —
only `title` (short, action-oriented) plus `status`/`result_note` which
change over the task lifecycle. When a long session hits `/compact` or
context-window compaction, the message history that originally explained
*why* a task exists is gone; `title` alone often isn't enough to
reconstruct intent ("Fix auth bug" — which bug, where, why).

This migration adds `description` — set once at `create_task` /
`create_tasks_batch`, surfaced in both the on-demand task list output
and the `context_builder` project-block system-prompt injection so it
survives compaction (re-read from DB on every request, not carried in
message history). No update path is added — same as `title`, this
column is immutable after insert by application convention (no DB-level
constraint enforces it).

Revision ID: f6g7h8i9j0k1
Revises:     a1b2c3d4e5f6
"""

import sqlalchemy as sa
from alembic import op

revision = "f6g7h8i9j0k1"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cli_session_tasks",
        sa.Column("description", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cli_session_tasks", "description")
