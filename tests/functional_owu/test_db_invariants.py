from __future__ import annotations

import re

import pytest

from .conftest import requires_owu

_VANILLA_REV_RX = re.compile(r"^[0-9a-f]{12}$")


@requires_owu
async def test_alembic_version_is_vanilla_owu_revision(db_conn, owu_logs):
    """`alembic_version` must point at a real revision that ships in the
    open-webui image, otherwise `alembic upgrade head` raises
    ResolutionError on every container restart and migrations never run.

    Current state: r0s1t2u3v4w5 (custom/fork id, not in image) — failing
    this test is the smoking gun for both reported issues.
    """
    version = await db_conn.fetchval("SELECT version_num FROM alembic_version")
    assert version is not None, "alembic_version table is empty"
    assert _VANILLA_REV_RX.match(version), (
        f"alembic_version='{version}' is not a vanilla OWU revision id.\n"
        f"The image cannot resolve this revision and `alembic upgrade head` aborts.\n"
        f"Remediation: stamp to a legitimate ancestor + rerun `alembic upgrade head`.\n"
        f"See plan_owu_alembic_fix.md."
    )


@requires_owu
async def test_knowledge_file_has_directory_id_column(db_conn, owu_logs):
    """Migration 3c9b0ca343fd_add_knowledge_directory_table introduces
    `knowledge_file.directory_id`. Without it, every SELECT against the
    knowledge_file model raises UndefinedColumn and the UI shows no files."""
    cols = {
        r["column_name"]
        for r in await db_conn.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'knowledge_file'"
        )
    }
    assert "directory_id" in cols, (
        f"`knowledge_file.directory_id` column missing. Columns present: {sorted(cols)}.\n"
        f"Migration 3c9b0ca343fd has not been applied."
    )


@requires_owu
async def test_knowledge_directory_table_exists(db_conn, owu_logs):
    """Migration 3c9b0ca343fd creates the `knowledge_directory` table.
    Absence means folder-organisation features in the KB UI cannot work."""
    exists = await db_conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name='knowledge_directory')"
    )
    assert exists, "Table `knowledge_directory` is missing — migration 3c9b0ca343fd did not run."


@requires_owu
async def test_every_knowledge_file_link_points_to_existing_file(db_conn, owu_logs):
    """No dangling knowledge_file rows. A FK violation would have been
    prevented by the constraint, but a manual deletion of a `file` row
    while skipping CASCADE can still leak — this catches that."""
    rows = await db_conn.fetch("""
        SELECT kf.id AS link_id, kf.knowledge_id, kf.file_id
        FROM knowledge_file kf
        LEFT JOIN file f ON f.id = kf.file_id
        WHERE f.id IS NULL
    """)
    assert not rows, "Dangling knowledge_file rows (file row deleted out of band):\n" + "\n".join(
        f"  link={r['link_id']} kb={r['knowledge_id']} file={r['file_id']}" for r in rows
    )


@requires_owu
async def test_files_with_hash_have_path(db_conn, owu_logs):
    """An OWU upload that completes successfully writes both `hash` and
    `path`. A file with hash but no path means the upload pipeline
    completed text-extraction but failed to persist the file on disk —
    the next read will 404."""
    rows = await db_conn.fetch(
        "SELECT id, filename FROM file WHERE hash IS NOT NULL AND (path IS NULL OR path = '')"
    )
    assert not rows, "Files with hash but no path on disk:\n" + "\n".join(
        f"  {r['id']}: {r['filename']}" for r in rows
    )


@requires_owu
async def test_retired_documents_table_dropped(db_conn, owu_logs):
    """The retired local PGVector documents table must be absent.

    Replaces the pre-PR-3 ``test_pgvector_has_embeddings_for_at_least_one_kb_file``
    which mislabelled the symptom — the table was never populated because
    it had no ingest path, not because the embedding pipeline was broken.

    PR-3 (alembic revision ``s1t2u3v4w5x6``) drops the table entirely;
    RAG now flows through OWU's ``/api/v1/retrieval/query/collection``
    where the same vectors are stored in OWU's own ``document_chunk``.
    If this assertion fails on a deploy, somebody re-created the table
    out-of-band — investigate before the table fills up with orphan
    rows nobody reads.
    """
    exists = await db_conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name='alka_\x76iolet_docs')"
    )
    assert not exists, (
        "The retired PGVector table still exists. Migration `s1t2u3v4w5x6` "
        "should have dropped it; check for a manual CREATE TABLE that "
        "snuck back in, or a stalled alembic chain."
    )


@requires_owu
async def test_owu_document_chunk_holds_kb_embeddings(db_conn, owu_logs):
    """Confirm OWU's own ``document_chunk`` table holds the embeddings —
    the canonical store CLI and MCP read through the
    OwuRetrievalService.

    Replaces the old local-index assertion with one that hits
    the *real* vector store. Skipped when the user has not uploaded any
    KB files yet."""
    kb_file_count = await db_conn.fetchval(
        "SELECT COUNT(*) FROM knowledge_file",
    )
    if kb_file_count == 0:
        pytest.skip("No KB files linked — nothing to embed.")

    chunk_count = await db_conn.fetchval(
        "SELECT COUNT(*) FROM document_chunk WHERE collection_name IN (SELECT id FROM knowledge)"
    )
    assert chunk_count > 0, (
        f"document_chunk has 0 rows for any of the {kb_file_count} files "
        f"linked to knowledge bases — OWU's embedding pipeline is silent. "
        f"Check OWU /v1/embeddings and embedding model availability."
    )


@requires_owu
async def test_no_duplicate_files_in_same_kb(db_conn, owu_logs):
    """uq_knowledge_file_knowledge_file should prevent duplicates, but the
    *displayed* filename can still duplicate (e.g. 13 README.md rows seen
    in current state). Warn-level test: a duplicate filename with different
    content is fine, but more than 5 copies of an identical filename in
    one KB usually means re-upload loops."""
    rows = await db_conn.fetch("""
        SELECT kf.knowledge_id, f.filename, COUNT(*) AS cnt
        FROM knowledge_file kf
        JOIN file f ON f.id = kf.file_id
        GROUP BY kf.knowledge_id, f.filename
        HAVING COUNT(*) > 5
        ORDER BY cnt DESC
    """)
    assert not rows, "Suspiciously many duplicate filenames in a single KB (>5):\n" + "\n".join(
        f"  kb={r['knowledge_id']} filename={r['filename']} count={r['cnt']}" for r in rows
    )
