"""add user_id to cli_session_* and conversation_summaries (A1-F3)

A1-F1 wired per-user filtering on the legacy workspace
(``projects`` + ``tasks``). This migration extends the same posture to
the CLI side of the platform:

  * ``cli_session_projects`` and ``cli_session_tasks`` — CLI workspace
    used by MCP tools (``alka_create_project``, ``alka_create_task``,
    etc.). Before A1-F3 they isolated only by ``session_id``; a caller
    sharing a session_id with another user (or knowing it from log
    output) could read or mutate their rows.
  * ``cli_conversation_summaries`` + ``owu_conversation_summaries`` —
    rolling LLM-generated summaries keyed by a deterministic
    ``conversation_id`` hash. Two users opening a conversation with the
    same first-N messages would collide on the same row.

Pre-migration step (executed out of band by the operator per the same
clean-slate policy as A1-F1): truncate every affected table. Without
that step, the new ``user_id`` column lands with the default empty
string on every legacy row and the repository filter (``WHERE
user_id=$1``) silently hides them all — better to make the cut explicit.

Conversation summary primary key is replaced from ``(conversation_id)``
to the composite ``(user_id, conversation_id)``. Same conversation hash
under two different users now coexists as two rows; the upsert path
keys on both columns.

Revision ID: w5x6y7z8a9b0
Revises:     v4w5x6y7z8a9

Downgrade drops the columns and restores the single-column PKs. Code
written against A1-F3 will throw on the missing column the moment the
downgrade lands — coordinate any rollback with the matching code revert.
"""

import sqlalchemy as sa
from alembic import op

revision = "w5x6y7z8a9b0"
down_revision = "v4w5x6y7z8a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cli_session_projects",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index(
        "ix_cli_session_projects_user_id",
        "cli_session_projects",
        ["user_id"],
    )

    op.add_column(
        "cli_session_tasks",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index(
        "ix_cli_session_tasks_user_id",
        "cli_session_tasks",
        ["user_id"],
    )

    op.add_column(
        "cli_conversation_summaries",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.drop_constraint(
        "cli_conversation_summaries_pkey",
        "cli_conversation_summaries",
        type_="primary",
    )
    op.create_primary_key(
        "cli_conversation_summaries_pkey",
        "cli_conversation_summaries",
        ["user_id", "conversation_id"],
    )

    op.add_column(
        "owu_conversation_summaries",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.drop_constraint(
        "owu_conversation_summaries_pkey",
        "owu_conversation_summaries",
        type_="primary",
    )
    op.create_primary_key(
        "owu_conversation_summaries_pkey",
        "owu_conversation_summaries",
        ["user_id", "conversation_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "owu_conversation_summaries_pkey",
        "owu_conversation_summaries",
        type_="primary",
    )
    op.create_primary_key(
        "owu_conversation_summaries_pkey",
        "owu_conversation_summaries",
        ["conversation_id"],
    )
    op.drop_column("owu_conversation_summaries", "user_id")

    op.drop_constraint(
        "cli_conversation_summaries_pkey",
        "cli_conversation_summaries",
        type_="primary",
    )
    op.create_primary_key(
        "cli_conversation_summaries_pkey",
        "cli_conversation_summaries",
        ["conversation_id"],
    )
    op.drop_column("cli_conversation_summaries", "user_id")

    op.drop_index(
        "ix_cli_session_tasks_user_id",
        table_name="cli_session_tasks",
    )
    op.drop_column("cli_session_tasks", "user_id")

    op.drop_index(
        "ix_cli_session_projects_user_id",
        table_name="cli_session_projects",
    )
    op.drop_column("cli_session_projects", "user_id")
