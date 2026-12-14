"""add reset_recommended_at to conversation_summaries

Layer 3 Tier 4 (cache pressure) writes a timestamp here when it has
compacted server-side state and wants the client to start a fresh
session. The response-emission path checks this column and, when set
recently, prepends a ``## Session notice`` block to the assistant
message.

Revision ID: m5n6o7p8q9r0
Revises:     l4m5n6o7p8q9
"""

from alembic import op

revision = "m5n6o7p8q9r0"
down_revision = "l4m5n6o7p8q9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE conversation_summaries "
        "ADD COLUMN IF NOT EXISTS reset_recommended_at TIMESTAMPTZ NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE conversation_summaries DROP COLUMN IF EXISTS reset_recommended_at")
