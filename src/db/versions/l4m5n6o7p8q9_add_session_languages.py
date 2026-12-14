"""add session_languages table

Per-session language lock for the Language Lock & Translation Scope spec.

Purpose:
  The 4-phase language pipeline detects and translates on every inbound
  message. Without a session-level lock, a single non-prose message (pure
  code, English technical terms) flips the response language for that turn
  and the next reply switches back. This table holds the *first detected*
  language for each session so every subsequent turn responds in the same
  language until the user explicitly switches.

Columns:
  - ``session_id``         Stable session identifier (PK). Matches the
                           ``session_id`` used by ``prompt_translations`` and
                           the legacy ``projects`` table.
  - ``locked_lang``        ISO 639-1 code (sk, en, cs, ...) — locked on the
                           first user message of the session.
  - ``translation_target`` ISO 639-1 code — set only while a one-shot
                           "translate the last response into X" directive
                           is active. Cleared on the next normal turn.
  - ``created_at``         When the lock was first written.
  - ``updated_at``         Last time any column on this row was touched.

The orchestrator branches on whether a row exists:
  - No row    → detect language, INSERT row with ``locked_lang`` = detected.
  - Row exists → reuse ``locked_lang`` as the Phase 4 target_lang.

Revision ID: l4m5n6o7p8q9
Revises:     k3l4m5n6o7p8
"""

import sqlalchemy as sa
from alembic import op

revision = "l4m5n6o7p8q9"
down_revision = "k3l4m5n6o7p8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create session_languages table."""
    op.create_table(
        "session_languages",
        sa.Column("session_id", sa.Text(), primary_key=True),
        sa.Column(
            "locked_lang",
            sa.String(length=8),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "translation_target",
            sa.String(length=8),
            nullable=False,
            server_default="",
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


def downgrade() -> None:
    """Drop session_languages table."""
    op.drop_table("session_languages")
