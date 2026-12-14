"""drop legacy conversation_summaries table

The ``conversation_summaries`` table was supposed to be removed by the
``t2u3v4w5x6y7_split_summaries_drop_mcp`` migration (which split it
into ``cli_conversation_summaries`` and ``owu_conversation_summaries``).
On at least one production database the table survived: the
companion ``cli_/owu_`` tables had already been created out-of-band, so
``db_migrate.sh``'s DuplicateTable recovery branch stamped the split
revision without ever executing the ``drop_table`` call. The result is
a vestigial table that no repository, ORM mapper, or live code path
reads or writes — confirmed against the ``cli_conversation_summary_repository``
and ``owu_conversation_summary_repository`` sources.

Keeping it on disk has the same risks the original split tried to
remove:

  * Confuses new operators digging through ``\\dt`` (three summary
    tables, two of them empty by design, one a ghost).
  * Masks test failures — the OWU functional gate
    (``tests/functional_owu/test_db_invariants.py``) has an
    ``unexpected_tables`` check the operator periodically reviews;
    every passing run with the ghost still present erodes the value
    of the signal.
  * Tempts a future bug-fixer to repoint the wrong repository at it.

Revision ID: u3v4w5x6y7z8
Revises:     t2u3v4w5x6y7

Operational notes:
  * Uses ``DROP TABLE IF EXISTS`` so the migration is a no-op on a
    fresh DB where ``t2u3v4w5x6y7`` did execute its drop step.
  * ``CASCADE`` is intentional: the production audit found no active
    foreign keys referencing the table; ``CASCADE``
    future-proofs against a stray index or view someone added
    out-of-band.
  * Data preservation: at audit time the table contained ``0`` rows
    (drained by the ``t2u3v4w5x6y7`` upgrade body before its drop
    step short-circuited). If your DB still has rows here, run the
    same ``INSERT INTO cli_/owu_ … SELECT … FROM conversation_summaries``
    statements from ``t2u3v4w5x6y7`` BEFORE applying this migration —
    otherwise the rows are lost.

Downgrade:
  Intentionally a no-op — mirrors the ``s1t2u3v4w5x6_drop_legacy_docs``
  precedent. Recreating an empty legacy table on downgrade re-introduces
  exactly the vestigial-state footgun this migration removes. Restore
  from a ``pg_dump`` snapshot if you need the historical schema back.
"""

from alembic import op

revision = "u3v4w5x6y7z8"
down_revision = "t2u3v4w5x6y7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the legacy conversation_summaries table if it still exists."""
    op.execute("DROP TABLE IF EXISTS conversation_summaries CASCADE")


def downgrade() -> None:
    """Intentionally no-op — see module docstring."""
    pass
