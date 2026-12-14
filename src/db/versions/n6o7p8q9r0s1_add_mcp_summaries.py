"""add mcp_summaries table

On-demand knowledge / session-summary store exposed to MCP clients
(OpenCode, n8n) via the ``/mcp`` HTTP endpoint.

Use case: an OpenCode session approaches the context limit, the user
asks the agent to ``"save current state as <name>"`` → the
``alka_save_summary`` MCP tool writes the summary text here. In a fresh
session the user asks ``"load <name> and continue"`` → the
``alka_load_summary`` tool returns it as context. The client (OpenCode)
keeps owning its own chat history; this table only holds the
intentionally-saved snapshots the user wants to survive across
sessions.

Columns:
  - ``name``        Caller-supplied stable handle. Used as primary key
                    so saving twice with the same name UPSERTs the
                    snapshot in place rather than spawning duplicates.
  - ``session_id``  Optional source-session reference (X-Session-Id of
                    the OpenCode session that produced the summary).
                    Empty for free-form snippets that are not tied to
                    a single session.
  - ``content``     The actual summary text (markdown / plain).
  - ``metadata``    JSONB blob — token counts, model id, tags. Caller
                    decides what to put in; the server treats it as
                    opaque.
  - ``created_at`` / ``updated_at`` — bookkeeping.

Revision ID: n6o7p8q9r0s1
Revises:     m5n6o7p8q9r0
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "n6o7p8q9r0s1"
down_revision = "m5n6o7p8q9r0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create mcp_summaries table."""
    op.create_table(
        "mcp_summaries",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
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
    )
    op.create_index(
        "ix_mcp_summaries_session_id",
        "mcp_summaries",
        ["session_id"],
    )
    op.create_index(
        "ix_mcp_summaries_updated_at",
        "mcp_summaries",
        ["updated_at"],
    )


def downgrade() -> None:
    """Drop mcp_summaries table."""
    op.drop_index("ix_mcp_summaries_updated_at", table_name="mcp_summaries")
    op.drop_index("ix_mcp_summaries_session_id", table_name="mcp_summaries")
    op.drop_table("mcp_summaries")
