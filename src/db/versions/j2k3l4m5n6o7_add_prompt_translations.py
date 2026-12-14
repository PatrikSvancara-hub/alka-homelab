"""add prompt_translations table

Stores every user prompt processed by the translator pre-processor.

Purpose:
  Every chat turn passes through translator.correct_and_detect (T1) and
  translator.translate_to_english (T2) before being routed to a target
  model. This table is the audit log for that pipeline — one row per
  inbound user message, recording:

    - the raw input the user actually typed (``original_text``)
    - the detected language + confidence
    - the grammar-corrected text (``corrected_text``)
    - the English working version sent downstream (``translated_en``)
    - which target model + pipeline received it (``target_model``,
      ``target_pipeline``) — for quality comparison across models
    - the exact string finally forwarded to the model (``sent_to_model_text``)

  Operators query this table to see what the user typed vs. what the
  model actually received — used for prompt-quality tuning and model
  comparison.

Revision ID: j2k3l4m5n6o7
Revises:     i1j2k3l4m5n6
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "j2k3l4m5n6o7"
down_revision = "i1j2k3l4m5n6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create prompt_translations table and lookup indexes."""
    op.create_table(
        "prompt_translations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            server_default=sa.text("gen_random_uuid()"),
            primary_key=True,
        ),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column("original_text", sa.Text(), nullable=False),
        sa.Column("detected_lang", sa.String(length=8), nullable=False, server_default=""),
        sa.Column("lang_confidence", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("corrected_text", sa.Text(), nullable=False),
        sa.Column("translated_en", sa.Text(), nullable=False),
        sa.Column("target_model", sa.Text(), nullable=False, server_default=""),
        sa.Column("target_pipeline", sa.Text(), nullable=False, server_default=""),
        sa.Column("sent_to_model_text", sa.Text(), nullable=False),
    )
    op.create_index(
        "idx_prompt_translations_session",
        "prompt_translations",
        ["session_id", "created_at"],
        postgresql_ops={"created_at": "DESC"},
    )
    op.create_index(
        "idx_prompt_translations_user",
        "prompt_translations",
        ["user_id", "created_at"],
        postgresql_ops={"created_at": "DESC"},
    )


def downgrade() -> None:
    """Drop prompt_translations table and its indexes."""
    op.drop_index("idx_prompt_translations_user", table_name="prompt_translations")
    op.drop_index("idx_prompt_translations_session", table_name="prompt_translations")
    op.drop_table("prompt_translations")
