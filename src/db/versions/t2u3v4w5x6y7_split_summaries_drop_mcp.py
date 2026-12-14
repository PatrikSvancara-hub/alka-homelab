"""split conversation_summaries → cli_/owu_ + drop mcp_summaries

Splits the rolling-summary surface into per-world tables so OpenCode
CLI and OWU UI lifecycles remain architecturally independent. The
legacy ``conversation_summaries`` table relied on prefixes in
``conversation_id`` to distinguish sources, which produced two latent risks:

  1. The legacy dispatcher wrote OWU rows under the ``cli-`` prefix,
     so a CLI ``project_id`` colliding with an OWU ``project_id``
     could silently overwrite the wrong row.
  2. A CLI-side bug touching the shared repository module could
     regress OWU summary writes (and vice versa) because the two
     paths shared a single code surface.

Per-world tables solve both: ``cli_conversation_summaries`` is touched
only by the CLI orchestrator path, ``owu_conversation_summaries`` only
by the Open WebUI path.

The companion ``mcp_summaries`` table (explicit named snapshots written
by the ``alka_save_summary`` MCP tool) is dropped in the same
migration. Operator decided to remove the entire on-demand snapshot
surface — see PR description for rationale. The four MCP tools
(``alka_save_summary``/``load``/``list``/``delete``) and their entity,
repository, service handlers, and tests are removed in companion code
changes within the same commit.

Data migration:
  * ``conversation_id LIKE 'cli-%'``  → ``cli_conversation_summaries``
  * All other conversation IDs → ``owu_conversation_summaries``

The catch-all into ``owu_`` is intentional: the production audit found no
rows with foreign prefixes, but the broad
``WHERE NOT LIKE 'cli-%'`` keeps the migration loss-less.

``mcp_summaries`` rows are dropped without preservation. Restore from
the ``pg_dump`` snapshot taken before this migration if needed.

Revision ID: t2u3v4w5x6y7
Revises:     s1t2u3v4w5x6
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "t2u3v4w5x6y7"
down_revision = "s1t2u3v4w5x6"
branch_labels = None
depends_on = None


def _create_summary_table(name: str) -> None:
    """Create one per-world rolling-summary table.

    Schema mirrors the legacy ``conversation_summaries`` table 1:1 so
    the repository SQL is symmetric across CLI and OWU paths.
    """
    op.create_table(
        name,
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "message_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=True,
        ),
        sa.Column(
            "reset_recommended_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("conversation_id"),
    )
    op.create_index(
        f"idx_{name}_updated_at",
        name,
        ["updated_at"],
        postgresql_ops={"updated_at": "DESC"},
    )


def upgrade() -> None:
    """Split + drop in one atomic migration."""
    _create_summary_table("cli_conversation_summaries")
    _create_summary_table("owu_conversation_summaries")

    op.execute(
        """
        INSERT INTO cli_conversation_summaries
            (conversation_id, summary, message_count, model,
             updated_at, reset_recommended_at)
        SELECT conversation_id, summary, message_count, model,
               updated_at, reset_recommended_at
        FROM conversation_summaries
        WHERE conversation_id LIKE 'cli-%'
        """
    )
    op.execute(
        """
        INSERT INTO owu_conversation_summaries
            (conversation_id, summary, message_count, model,
             updated_at, reset_recommended_at)
        SELECT conversation_id, summary, message_count, model,
               updated_at, reset_recommended_at
        FROM conversation_summaries
        WHERE conversation_id NOT LIKE 'cli-%'
        """
    )

    op.drop_index(
        "idx_conv_summaries_updated_at",
        table_name="conversation_summaries",
    )
    op.drop_table("conversation_summaries")

    op.drop_index("ix_mcp_summaries_updated_at", table_name="mcp_summaries")
    op.drop_index("ix_mcp_summaries_session_id", table_name="mcp_summaries")
    op.drop_table("mcp_summaries")


def downgrade() -> None:
    """Re-create legacy tables and migrate rolling rows back.

    ``mcp_summaries`` is restored as schema-only — its rows were
    dropped intentionally and cannot be reconstructed from the
    per-world tables. Restore from a ``pg_dump`` snapshot if needed.
    """
    op.create_table(
        "conversation_summaries",
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "message_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=True,
        ),
        sa.Column(
            "reset_recommended_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("conversation_id"),
    )
    op.create_index(
        "idx_conv_summaries_updated_at",
        "conversation_summaries",
        ["updated_at"],
        postgresql_ops={"updated_at": "DESC"},
    )

    op.execute("INSERT INTO conversation_summaries SELECT * FROM cli_conversation_summaries")
    op.execute("INSERT INTO conversation_summaries SELECT * FROM owu_conversation_summaries")

    op.drop_index(
        "idx_owu_conversation_summaries_updated_at",
        table_name="owu_conversation_summaries",
    )
    op.drop_table("owu_conversation_summaries")
    op.drop_index(
        "idx_cli_conversation_summaries_updated_at",
        table_name="cli_conversation_summaries",
    )
    op.drop_table("cli_conversation_summaries")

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
