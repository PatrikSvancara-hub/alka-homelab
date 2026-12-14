"""drop cli_conversation_summaries table — OpenCode owns CLI compaction

The CLI-side rolling-summary feature was removed.
OpenCode (the agentic CLI client) already owns its own history
compaction; Alka summarising CLI conversations on top of that was
redundant work with no consumer — nothing ever read the stored
summary back into a CLI prompt except Alka's own emergency-only
trigger, which is also removed as part of this change (see
``src/utils/context_builder.py`` and ``cli_completion_orchestrator.py``).

The settings that gated this (``CLI_SUMMARY_ENABLED``,
``CLI_CONTEXT_HARD_THRESHOLD_RATIO``, ``CLI_CONTEXT_HARD_FAIL_ENABLED``)
and the ``cli_conversation_summary_repository`` module are removed in
the same change. ``cli_session_prefs``, ``cli_session_projects`` and
``cli_session_tasks`` are UNRELATED tables (session prefs / task
tracking) and are NOT touched here.

Revision ID: a1b2c3d4e5f6
Revises:     z8a9b0c1d2e3

Operational notes:
  * Uses ``DROP TABLE IF EXISTS`` so the migration is a no-op on a
    fresh DB or one where the table was already removed out-of-band.
  * ``CASCADE`` is intentional: no active FK references this table.
  * Data preservation: at authoring time the live table held 48 rows
    of historical CLI conversation summaries. Operator took a scoped
    ``pg_dump --data-only`` backup before this migration ran — see
    ``backups/cli_conversation_summaries_*.sql``. That data was never
    read back into any CLI prompt (write-only from OpenCode's point of
    view), so losing it has no behavioural effect on running sessions.

Downgrade:
  Intentionally a no-op — mirrors the ``u3v4w5x6y7z8_drop_legacy_
  conversation_summaries`` precedent. Recreating an empty table on
  downgrade re-introduces the same vestigial-state footgun this
  migration removes. Restore from the pg_dump backup above (data) or
  a full snapshot (schema + data) if you need it back.
"""

from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "z8a9b0c1d2e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the cli_conversation_summaries table if it still exists."""
    op.execute("DROP TABLE IF EXISTS cli_conversation_summaries CASCADE")


def downgrade() -> None:
    """Intentionally no-op — see module docstring."""
    pass
