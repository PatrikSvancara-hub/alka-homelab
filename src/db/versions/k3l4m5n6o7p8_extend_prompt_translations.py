"""extend prompt_translations for Language Expert pipeline

Adds three columns to ``prompt_translations`` so the audit log carries
the Phase 1 Language Expert classification and the Phase 4 target language:

  - ``mode``               CLEAN / REFORMULATE / CLARIFY / PASSTHROUGH
  - ``clarification_text`` populated only when mode = CLARIFY — the verbatim
                           message returned to the user before any downstream
                           model is invoked
  - ``target_lang``        ISO 639-1 code used by Phase 4 (translategemma
                           post-processor); ``""`` when post-processing was
                           skipped

Revision ID: k3l4m5n6o7p8
Revises:     j2k3l4m5n6o7
"""

import sqlalchemy as sa
from alembic import op

revision = "k3l4m5n6o7p8"
down_revision = "j2k3l4m5n6o7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add Language Expert audit columns."""
    op.add_column(
        "prompt_translations",
        sa.Column(
            "mode",
            sa.String(length=16),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "prompt_translations",
        sa.Column(
            "clarification_text",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "prompt_translations",
        sa.Column(
            "target_lang",
            sa.String(length=8),
            nullable=False,
            server_default="",
        ),
    )


def downgrade() -> None:
    """Drop the Language Expert audit columns."""
    op.drop_column("prompt_translations", "target_lang")
    op.drop_column("prompt_translations", "clarification_text")
    op.drop_column("prompt_translations", "mode")
