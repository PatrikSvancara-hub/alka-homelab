"""add cli_session_projects + cli_session_tasks tables

Phase 2 of docs/plans/plan_session_continuity.md — explicit task / project
tracking for long-running CLI sessions (OpenCode, n8n) via MCP tools.

Two tables, both session-scoped:

  - ``cli_session_projects`` — multi-step goals. Project rows are never
    deleted on completion; they transition through the ``status`` column
    (open -> done | cancelled) so the audit trail survives.
  - ``cli_session_tasks``    — one row per actionable step. May be
    standalone (``project_id IS NULL``) or attached to a project. Same
    open / done / cancelled lifecycle. ``seq`` preserves the order the
    user (or template) dictated.

Indexes cover the access patterns the MCP tools and the build_context
task-aware injection block run:

  - ``ix_cli_session_projects_session_id``      — list projects for a session
  - ``ix_cli_session_projects_status``          — find open / closed projects
  - ``ix_cli_session_tasks_session_id``         — list tasks for a session
  - ``ix_cli_session_tasks_project_id``         — list tasks of a project
  - ``ix_cli_session_tasks_session_status_seq`` — open-task lookup ordered
    by sequence (the hot path for the context_builder injection block)

CHECK constraints enforce the lifecycle vocabulary at the DB level so
application bugs cannot smuggle in unknown states.

Revision ID: p8q9r0s1t2u3
Revises:     o7p8q9r0s1t2
"""

import sqlalchemy as sa
from alembic import op

revision = "p8q9r0s1t2u3"
down_revision = "o7p8q9r0s1t2"
branch_labels = None
depends_on = None


_STATUS_VOCAB = "('open', 'done', 'cancelled')"


def upgrade() -> None:
    """Create cli_session_projects + cli_session_tasks tables."""
    op.create_table(
        "cli_session_projects",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default="open",
        ),
        sa.Column("template_ref", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"status IN {_STATUS_VOCAB}",
            name="ck_cli_session_projects_status",
        ),
    )
    op.create_index(
        "ix_cli_session_projects_session_id",
        "cli_session_projects",
        ["session_id"],
    )
    op.create_index(
        "ix_cli_session_projects_status",
        "cli_session_projects",
        ["status"],
    )

    op.create_table(
        "cli_session_tasks",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey(
                "cli_session_projects.id",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "seq",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default="open",
        ),
        sa.Column("result_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "completed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
        sa.CheckConstraint(
            f"status IN {_STATUS_VOCAB}",
            name="ck_cli_session_tasks_status",
        ),
    )
    op.create_index(
        "ix_cli_session_tasks_session_id",
        "cli_session_tasks",
        ["session_id"],
    )
    op.create_index(
        "ix_cli_session_tasks_project_id",
        "cli_session_tasks",
        ["project_id"],
    )
    op.create_index(
        "ix_cli_session_tasks_session_status_seq",
        "cli_session_tasks",
        ["session_id", "status", "seq"],
    )


def downgrade() -> None:
    """Drop cli_session_tasks + cli_session_projects tables."""
    op.drop_index(
        "ix_cli_session_tasks_session_status_seq",
        table_name="cli_session_tasks",
    )
    op.drop_index(
        "ix_cli_session_tasks_project_id",
        table_name="cli_session_tasks",
    )
    op.drop_index(
        "ix_cli_session_tasks_session_id",
        table_name="cli_session_tasks",
    )
    op.drop_table("cli_session_tasks")
    op.drop_index(
        "ix_cli_session_projects_status",
        table_name="cli_session_projects",
    )
    op.drop_index(
        "ix_cli_session_projects_session_id",
        table_name="cli_session_projects",
    )
    op.drop_table("cli_session_projects")
