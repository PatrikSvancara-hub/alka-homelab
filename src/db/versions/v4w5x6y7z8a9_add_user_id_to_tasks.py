"""add user_id to tasks (A1-F1 per-user filtering)

The ``projects`` table already had a ``user_id text not null default ''``
column (added long ago but never wired through the service layer).
``tasks`` had no ownership column at all — they cascaded from ``projects``
through ``project_id`` but cross-user enumeration was still possible if
a caller knew a task UUID directly (``find_async(task_id)`` returned the
row irrespective of who asked).

A1-F1 wires user_id end-to-end at the application layer. This migration
adds the matching column on ``tasks`` so the service can write it on
create and the repository can filter it on read, without an extra join
through ``projects`` on every query.

Operational notes:
  * Defaults to '' so the migration is non-disruptive on a populated DB.
    The application layer treats '' as "legacy / pre-A1" and refuses
    access — operator policy on this codebase clean-slated existing
    rows at backfill time, so the default value path should not be hit
    in production.
  * Index on user_id keeps task-list queries flat under multi-user load
    (without it, every list becomes a sequential scan once the table
    grows past a few hundred rows).

Revision ID: v4w5x6y7z8a9
Revises:     u3v4w5x6y7z8

Downgrade drops the column AND its index — A1-F1 service-layer code
assumes both exist and will throw on missing column, so downgrade leaves
the application in a broken state until the matching code revert lands.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "v4w5x6y7z8a9"
down_revision = "u3v4w5x6y7z8"
branch_labels = None
depends_on = None


def _legacy_table_exists() -> bool:
    """Keep this compatibility revision a no-op when the legacy tasks table is absent.

    Offline SQL generation cannot inspect its eventual target, so it retains
    the original DDL for operators who generate a script for a known legacy
    schema. Online migration runs inspect the actual public schema instead.
    """
    if context.is_offline_mode():
        return True
    return sa.inspect(op.get_bind()).has_table("tasks", schema="public")


def upgrade() -> None:
    if not _legacy_table_exists():
        return
    op.add_column(
        "tasks",
        sa.Column("user_id", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_tasks_user_id", "tasks", ["user_id"])


def downgrade() -> None:
    if not _legacy_table_exists():
        return
    op.drop_index("ix_tasks_user_id", table_name="tasks")
    op.drop_column("tasks", "user_id")
