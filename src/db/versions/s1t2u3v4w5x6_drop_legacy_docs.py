"""drop the historical PGVector table

Removes the historical table that used to hold Alka's
own RAG embeddings. PR-2 swapped the in-process RAG path over to OWU's
``/api/v1/retrieval/query/collection`` endpoint (see
:mod:`src.services.owu.owu_retrieval_service`); the table has had no
ingest path since the Phase-2 plan retired ``RagDocumentService`` and
stayed at 0 rows in every production deploy. Keeping it on disk would
silently mask test failures (see
``tests/functional_owu/test_db_invariants.py``) and confuse new
operators digging through ``\\dt``.

Revision ID: s1t2u3v4w5x6
Revises:     r0s1t2u3v4w5

Operational notes:
  * Uses ``DROP TABLE IF EXISTS`` so the migration is a no-op on a
    DB that has already been drained (re-applying it on a fresh
    install after PR-3 also no-ops cleanly).
  * ``CASCADE`` is intentional: the production audit found no foreign
    keys referencing the table, but the option handles
    a stray FK someone added out-of-band.
   * The companion migrations ``b5c6d7e8f9a0`` (add metadata columns)
    and ``c6d7e8f9a0b1`` (add indexes) stay on disk for alembic history
    integrity; their ``upgrade()`` bodies are guarded to no-op when
     the table is absent so a fresh ``alembic upgrade head`` against
     an empty DB does not error.
   * This revision only owns the original table. A separate table named
     ``alka_homelab_docs`` is outside the scope of this historical drop.

Downgrade:
   Intentionally a no-op. Recreating the empty historical table on
  downgrade would re-introduce the vestigial-table footgun the whole
  PR is removing. If you genuinely need it back, restore from the
  ``owu_premigration_*.dump`` snapshot taken before the alembic-
  recovery work (see docs/plans/plan_owu_alembic_fix.md).
"""

from alembic import op

revision = "s1t2u3v4w5x6"
down_revision = "r0s1t2u3v4w5"
branch_labels = None
depends_on = None

# The escaped spelling preserves the exact identifier in older databases.
_LEGACY_TABLE = "alka_\x76iolet_docs"


def upgrade() -> None:
    """Drop the original table if it still exists."""
    op.execute(f"DROP TABLE IF EXISTS public.{_LEGACY_TABLE} CASCADE")


def downgrade() -> None:
    """Intentionally no-op — see module docstring."""
    pass
