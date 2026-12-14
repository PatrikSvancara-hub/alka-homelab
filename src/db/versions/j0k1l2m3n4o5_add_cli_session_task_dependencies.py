"""add cli session task dependencies

Revision ID: j0k1l2m3n4o5
Revises: i9j0k1l2m3n4
"""

import sqlalchemy as sa
from alembic import op

revision = "j0k1l2m3n4o5"
down_revision = "i9j0k1l2m3n4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cli_session_task_dependencies",
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("depends_on_task_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("task_id", "depends_on_task_id"),
        sa.ForeignKeyConstraint(["task_id"], ["cli_session_tasks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["depends_on_task_id"], ["cli_session_tasks.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["cli_session_projects.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "task_id <> depends_on_task_id", name="ck_cli_task_dependencies_not_self"
        ),
        sa.CheckConstraint("length(trim(user_id)) > 0", name="ck_cli_task_dependencies_user_id"),
    )
    op.create_index(
        "ix_cli_task_dependencies_predecessor",
        "cli_session_task_dependencies",
        ["depends_on_task_id", "task_id"],
    )
    op.create_index(
        "ix_cli_task_dependencies_project_owner_task",
        "cli_session_task_dependencies",
        ["project_id", "user_id", "task_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cli_task_dependencies_project_owner_task", table_name="cli_session_task_dependencies"
    )
    op.drop_index(
        "ix_cli_task_dependencies_predecessor", table_name="cli_session_task_dependencies"
    )
    op.drop_table("cli_session_task_dependencies")
