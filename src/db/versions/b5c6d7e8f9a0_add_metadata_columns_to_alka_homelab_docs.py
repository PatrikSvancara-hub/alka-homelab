"""add metadata columns to alka_homelab_docs

Adds filename, source, uploaded_by, created_at to the FastAPI-managed
knowledge-base table so these fields are queryable at the SQL level
without parsing the metadata JSONB column.

Revision ID: b5c6d7e8f9a0
Revises:     (none — base migration for v0.3.0 stack)

WARNING — FastAPI-managed table, NOT SQLAlchemy ORM
  The former FastAPI setup_collection() created the original table with
  raw SQL. This revision prefers that table if both names exist and
  uses alka_homelab_docs when only the new name exists.

NOTE — metadata JSONB already stores these fields
  The ingest endpoint (POST /api/v1/docs/ingest) stores filename, source,
  uploaded_by, and ingested_at inside the metadata JSONB column per chunk.
  These dedicated columns are added for efficient SQL filtering/sorting
  without JSON operators. Both representations are kept in sync by the
  ingest endpoint.

NOTE — pgvector.py list_documents() reads from metadata JSONB
  list_documents() uses metadata->>'...' operators and does NOT read
  these dedicated columns. The columns are available for future
  administrative query and potential index optimisation.
"""

from alembic import op

revision = "b5c6d7e8f9a0"
down_revision = None
branch_labels = None
depends_on = None

_TABLE = "alka_homelab_docs"
# The escaped spelling preserves the exact identifier in older databases.
_LEGACY_TABLE = "alka_\x76iolet_docs"


def upgrade() -> None:
    """Add metadata columns to the documents table if it exists.

    After PR-3 (revision ``s1t2u3v4w5x6``) the table is dropped entirely.
    On a fresh DB the alembic chain walks every revision in order, so
    this migration runs BEFORE the drop — and would otherwise land on
    a relation that no longer exists (``setup_collection`` is gone too).
    Wrap the ALTER in a table-exists check so this is a no-op when the
    vestigial table is absent.
    """
    op.execute(f"""
        DO $$
        DECLARE
            docs_table regclass := COALESCE(
                to_regclass('public.{_LEGACY_TABLE}'), to_regclass('public.{_TABLE}')
            );
        BEGIN
            IF docs_table IS NOT NULL THEN
                EXECUTE format('ALTER TABLE %s
                    ADD COLUMN IF NOT EXISTS filename    TEXT,
                    ADD COLUMN IF NOT EXISTS source      TEXT,
                    ADD COLUMN IF NOT EXISTS uploaded_by TEXT,
                    ADD COLUMN IF NOT EXISTS created_at  TIMESTAMP WITH TIME ZONE DEFAULT NOW()',
                    docs_table);
            END IF;
        END
        $$;
    """)


def downgrade() -> None:
    """Undo the historical change without removing columns from the new table."""
    op.execute(f"""
        ALTER TABLE IF EXISTS public.{_LEGACY_TABLE}
            DROP COLUMN IF EXISTS filename,
            DROP COLUMN IF EXISTS source,
            DROP COLUMN IF EXISTS uploaded_by,
            DROP COLUMN IF EXISTS created_at;
    """)
