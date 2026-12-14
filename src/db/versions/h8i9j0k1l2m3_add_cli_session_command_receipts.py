"""add idempotent session command receipts

Revision ID: h8i9j0k1l2m3
Revises: g7h8i9j0k1l2
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "h8i9j0k1l2m3"
down_revision = "g7h8i9j0k1l2"
branch_labels = None
depends_on = None

_OPERATIONS = "'create_project', 'create_task', 'mark_task_done', 'close_project'"


def upgrade() -> None:
    op.create_table(
        "cli_session_command_receipts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_fingerprint", sa.Text(), nullable=False),
        sa.Column("response_text", sa.Text(), nullable=True),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column(
            "event_ids", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("length(trim(user_id)) > 0", name="ck_cli_command_receipts_user_id"),
        sa.CheckConstraint(
            f"operation IN ({_OPERATIONS})", name="ck_cli_command_receipts_operation"
        ),
        sa.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_cli_command_receipts_key_length",
        ),
        sa.CheckConstraint(
            "length(request_fingerprint) = 64",
            name="ck_cli_command_receipts_fingerprint_length",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR response_text IS NOT NULL",
            name="ck_cli_command_receipts_completed_response",
        ),
        sa.UniqueConstraint(
            "user_id", "operation", "idempotency_key", name="uq_cli_command_receipts_key"
        ),
    )
    op.create_index(
        "ix_cli_command_receipts_owner_created",
        "cli_session_command_receipts",
        ["user_id", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cli_command_receipts_owner_created", table_name="cli_session_command_receipts"
    )
    op.drop_table("cli_session_command_receipts")
