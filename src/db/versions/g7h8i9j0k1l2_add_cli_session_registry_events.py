"""add cli session versions and append-only registry events

Revision ID: g7h8i9j0k1l2
Revises: f6g7h8i9j0k1
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "g7h8i9j0k1l2"
down_revision = "f6g7h8i9j0k1"
branch_labels = None
depends_on = None

_EVENT_TYPES = (
    "'project.created', 'task.created', 'task.completed', 'task.cancelled', "
    "'project.closed', 'project.auto_closed', 'decision', 'evidence', "
    "'test_result', 'review', 'handoff'"
)


def upgrade() -> None:
    for table in ("cli_session_projects", "cli_session_tasks"):
        op.add_column(
            table,
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        )
        op.create_check_constraint(f"ck_{table}_version_positive", table, "version > 0")

    op.create_table(
        "cli_session_registry_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("aggregate_type", sa.Text(), nullable=False),
        sa.Column("aggregate_id", sa.Integer(), nullable=False),
        sa.Column("aggregate_version", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("payload_schema_version", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column(
            "payload", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
        ),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("length(trim(user_id)) > 0", name="ck_cli_registry_events_user_id"),
        sa.CheckConstraint(
            "aggregate_type IN ('project', 'task')", name="ck_cli_registry_events_type"
        ),
        sa.CheckConstraint("aggregate_id > 0", name="ck_cli_registry_events_aggregate_id"),
        sa.CheckConstraint(
            "aggregate_version > 0", name="ck_cli_registry_events_aggregate_version"
        ),
        sa.CheckConstraint(
            f"event_type IN ({_EVENT_TYPES})", name="ck_cli_registry_events_event_type"
        ),
        sa.CheckConstraint(
            "payload_schema_version = 1", name="ck_cli_registry_events_payload_version"
        ),
        sa.UniqueConstraint(
            "aggregate_type",
            "aggregate_id",
            "aggregate_version",
            name="uq_cli_registry_events_aggregate_version",
        ),
    )
    op.create_index(
        "ix_cli_registry_events_owner_time",
        "cli_session_registry_events",
        ["user_id", "occurred_at", "id"],
    )
    op.create_index(
        "ix_cli_registry_events_owner_project_time",
        "cli_session_registry_events",
        ["user_id", "project_id", "occurred_at", "id"],
    )
    op.create_index(
        "ix_cli_registry_events_owner_task_time",
        "cli_session_registry_events",
        ["user_id", "task_id", "occurred_at", "id"],
    )
    op.create_index(
        "ix_cli_registry_events_owner_type_time",
        "cli_session_registry_events",
        ["user_id", "event_type", "occurred_at", "id"],
    )


def downgrade() -> None:
    for name in (
        "ix_cli_registry_events_owner_type_time",
        "ix_cli_registry_events_owner_task_time",
        "ix_cli_registry_events_owner_project_time",
        "ix_cli_registry_events_owner_time",
    ):
        op.drop_index(name, table_name="cli_session_registry_events")
    op.drop_table("cli_session_registry_events")
    for table in ("cli_session_tasks", "cli_session_projects"):
        op.drop_constraint(f"ck_{table}_version_positive", table, type_="check")
        op.drop_column(table, "version")
