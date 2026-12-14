"""enable generic registry events without state versions

Revision ID: i9j0k1l2m3n4
Revises: h8i9j0k1l2m3
"""

import sqlalchemy as sa
from alembic import op

revision = "i9j0k1l2m3n4"
down_revision = "h8i9j0k1l2m3"
branch_labels = None
depends_on = None

_STATE = (
    "'project.created', 'task.created', 'task.completed', 'task.cancelled', "
    "'project.closed', 'project.auto_closed'"
)
_GENERIC = "'decision', 'evidence', 'test_result', 'review', 'handoff'"


def upgrade() -> None:
    op.alter_column("cli_session_registry_events", "aggregate_version", nullable=True)
    op.create_check_constraint(
        "ck_cli_registry_events_version_vs_type",
        "cli_session_registry_events",
        f"(event_type IN ({_STATE}) AND aggregate_version IS NOT NULL) OR "
        f"(event_type IN ({_GENERIC}) AND aggregate_version IS NULL)",
    )
    op.add_column(
        "cli_session_registry_events", sa.Column("artifact_uri", sa.Text(), nullable=True)
    )
    op.add_column(
        "cli_session_registry_events", sa.Column("artifact_sha256", sa.Text(), nullable=True)
    )
    op.create_check_constraint(
        "ck_cli_registry_events_artifact_uri_length",
        "cli_session_registry_events",
        "artifact_uri IS NULL OR length(artifact_uri) BETWEEN 1 AND 2048",
    )
    op.create_check_constraint(
        "ck_cli_registry_events_artifact_sha256_length",
        "cli_session_registry_events",
        "artifact_sha256 IS NULL OR length(artifact_sha256) = 64",
    )
    op.create_check_constraint(
        "ck_cli_registry_events_artifact_pair",
        "cli_session_registry_events",
        "artifact_sha256 IS NULL OR artifact_uri IS NOT NULL",
    )
    op.drop_constraint(
        "ck_cli_command_receipts_operation", "cli_session_command_receipts", type_="check"
    )
    op.create_check_constraint(
        "ck_cli_command_receipts_operation",
        "cli_session_command_receipts",
        "operation IN ('create_project', 'create_task', 'mark_task_done', "
        "'close_project', 'record_work_event')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_cli_command_receipts_operation", "cli_session_command_receipts", type_="check"
    )
    op.create_check_constraint(
        "ck_cli_command_receipts_operation",
        "cli_session_command_receipts",
        "operation IN ('create_project', 'create_task', 'mark_task_done', 'close_project')",
    )
    for name in (
        "ck_cli_registry_events_artifact_pair",
        "ck_cli_registry_events_artifact_sha256_length",
        "ck_cli_registry_events_artifact_uri_length",
        "ck_cli_registry_events_version_vs_type",
    ):
        op.drop_constraint(name, "cli_session_registry_events", type_="check")
    op.drop_column("cli_session_registry_events", "artifact_sha256")
    op.drop_column("cli_session_registry_events", "artifact_uri")
    op.alter_column("cli_session_registry_events", "aggregate_version", nullable=False)
