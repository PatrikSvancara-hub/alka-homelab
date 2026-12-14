"""add cli_session_prefs table

F4 of docs/plans/plan_reasoning_effort_unified.md — session-scoped
key/value preferences for the CLI surface. Reasoning effort moved to
OpenCode model variants; the dormant table is kept for
future session-level preferences.

Generic (key, value) shape on purpose — future session-level toggles
(verbosity, language hints) land without another migration. Uniqueness
on (session_id, user_id, pref_key) makes writes a clean upsert.

Revision ID: y7z8a9b0c1d2
Revises:     x6y7z8a9b0c1
"""

import sqlalchemy as sa
from alembic import op

revision = "y7z8a9b0c1d2"
down_revision = "x6y7z8a9b0c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create cli_session_prefs."""
    op.create_table(
        "cli_session_prefs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("pref_key", sa.Text(), nullable=False),
        sa.Column("pref_value", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "session_id",
            "user_id",
            "pref_key",
            name="uq_cli_session_prefs_scope_key",
        ),
    )
    op.create_index(
        "ix_cli_session_prefs_session_id",
        "cli_session_prefs",
        ["session_id"],
    )


def downgrade() -> None:
    """Drop cli_session_prefs."""
    op.drop_index("ix_cli_session_prefs_session_id", table_name="cli_session_prefs")
    op.drop_table("cli_session_prefs")
