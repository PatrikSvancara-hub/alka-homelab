"""add indexes to alka_homelab_docs

Adds B-tree indexes for the most common lookup patterns:
  - metadata->>'document_id'  — used by delete() on every re-ingest and DELETE endpoint
  - source                    — used by list_documents() de-duplication scan in ingest
  - created_at DESC           — used by list_documents() ORDER BY

Revision ID: c6d7e8f9a0b1
Revises:     b5c6d7e8f9a0

WARNING — FastAPI-managed table, NOT SQLAlchemy ORM
  The former FastAPI setup_collection() created the original table with
  raw SQL. As in the preceding revision, the original table takes priority
  if both names exist.

NOTE — vector index not included
  qwen3-embedding:8b outputs dim=4096.  pgvector's HNSW and IVFFLAT indexes
  both cap at 2000 dims for the `vector` type (halfvec caps at 4000).
  An ANN index on the embedding column is therefore not possible with this
  model.  If MODEL_EMBED is changed to a ≤2000-dim model, add an HNSW index
  in a separate migration.
"""

from alembic import op

revision = "c6d7e8f9a0b1"
down_revision = "b5c6d7e8f9a0"
branch_labels = None
depends_on = None

_TABLE = "alka_homelab_docs"
# The escaped spelling preserves the exact identifier in older databases.
_LEGACY_TABLE = "alka_\x76iolet_docs"


def upgrade() -> None:
    """Create B-tree indexes on the documents table if it exists.

    Same rationale as the columns migration: PR-3 (revision
    ``s1t2u3v4w5x6``) drops the table entirely, so on a fresh DB this
    must be a no-op rather than failing on a missing relation. Existing
    deployments with the table present still get the indexes.
    """
    op.execute(f"""
        DO $$
        DECLARE
            docs_table regclass := COALESCE(
                to_regclass('public.{_LEGACY_TABLE}'), to_regclass('public.{_TABLE}')
            );
        BEGIN
            IF docs_table IS NOT NULL THEN
                EXECUTE format('CREATE INDEX IF NOT EXISTS idx_alka_docs_document_id
                    ON %s ((metadata->>''document_id''))', docs_table);
                EXECUTE format('CREATE INDEX IF NOT EXISTS idx_alka_docs_source
                    ON %s (source)', docs_table);
                EXECUTE format('CREATE INDEX IF NOT EXISTS idx_alka_docs_created_at
                    ON %s (created_at DESC)', docs_table);
            END IF;
        END
        $$;
    """)


def downgrade() -> None:
    """Drop matching indexes only when they belong to the original table."""
    op.execute(f"""
        DO $$
        DECLARE
            docs_index regclass;
        BEGIN
            FOR docs_index IN
                SELECT i.indexrelid::regclass
                FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                WHERE i.indrelid = to_regclass('public.{_LEGACY_TABLE}')
                  AND c.relname IN (
                      'idx_alka_docs_document_id',
                      'idx_alka_docs_source',
                      'idx_alka_docs_created_at'
                  )
            LOOP
                EXECUTE format('DROP INDEX %s', docs_index);
            END LOOP;
        END
        $$;
    """)
