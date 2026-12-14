"""add engine column to prompt_translations

F2.3 of docs/plans/plan_libretranslate_integration.md — records which
translation engine produced ``translated_en`` for each audit row
(``libretranslate`` | ``translategemma`` | ``fallback:translategemma``).
Nullable — rows written before this migration and CLARIFY short-circuits
carry no engine.

Revision ID: z8a9b0c1d2e3
Revises:     y7z8a9b0c1d2
"""

import sqlalchemy as sa
from alembic import op

revision = "z8a9b0c1d2e3"
down_revision = "y7z8a9b0c1d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable engine column."""
    op.add_column(
        "prompt_translations",
        sa.Column("engine", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    """Drop engine column."""
    op.drop_column("prompt_translations", "engine")
