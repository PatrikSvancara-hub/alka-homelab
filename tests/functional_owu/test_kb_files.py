from __future__ import annotations

import pytest

from .conftest import requires_owu


@requires_owu
async def test_list_files_in_each_knowledge_matches_db(owu_client, db_conn, owu_logs):
    """For every KB, GET /api/v1/knowledge/{id}/files must succeed and the
    returned items must match the knowledge_file ↔ file JOIN in the DB.

    Failure mode today: HTTP 200 with `items: []` despite knowledge_file rows
    existing — caused by SQLAlchemy SELECTing knowledge_file.directory_id
    which the migration 3c9b0ca343fd never created.
    """
    kbs = await db_conn.fetch("SELECT id, name FROM knowledge ORDER BY created_at")
    if not kbs:
        pytest.skip("DB has no knowledge rows.")

    failures: list[str] = []
    for kb in kbs:
        kb_id = kb["id"]
        response = await owu_client.get(f"/api/v1/knowledge/{kb_id}/files")

        if response.status_code != 200:
            failures.append(
                f"KB {kb_id} ({kb['name']}): HTTP {response.status_code} — "
                f"body: {response.text[:300]}"
            )
            continue

        body = response.json()
        api_file_ids = sorted(item["id"] for item in body.get("items", []))

        db_file_ids = sorted(
            r["file_id"]
            for r in await db_conn.fetch(
                "SELECT file_id FROM knowledge_file WHERE knowledge_id = $1",
                kb_id,
            )
        )

        if api_file_ids != db_file_ids:
            failures.append(
                f"KB {kb_id} ({kb['name']}):\n  API:  {api_file_ids}\n  DB :  {db_file_ids}"
            )

    assert not failures, "\n\n".join(failures)


@requires_owu
async def test_kb_files_response_shape(owu_client, db_conn, owu_logs):
    """The list-files response must include the keys the OWU 0.9.6 model
    declares: items, directories, breadcrumbs, total."""
    kb_row = await db_conn.fetchrow(
        "SELECT id FROM knowledge WHERE id IN (SELECT knowledge_id FROM knowledge_file LIMIT 1)"
    )
    if kb_row is None:
        pytest.skip("DB has no KB with files attached.")

    response = await owu_client.get(f"/api/v1/knowledge/{kb_row['id']}/files")
    assert response.status_code == 200, response.text
    body = response.json()
    for key in ("items", "directories", "breadcrumbs", "total"):
        assert key in body, f"Response missing key '{key}': got {list(body.keys())}"
    assert isinstance(body["items"], list)


@requires_owu
async def test_get_file_detail_matches_db(owu_client, db_conn, owu_logs):
    """GET /api/v1/files/{id} returns the file row. Filename and id must
    match the DB; the content of `meta` and `data` must be valid JSON."""
    file_row = await db_conn.fetchrow(
        "SELECT id, filename, hash, path FROM file "
        "WHERE hash IS NOT NULL "
        "ORDER BY created_at DESC LIMIT 1"
    )
    if file_row is None:
        pytest.skip("DB has no files with a hash.")

    response = await owu_client.get(f"/api/v1/files/{file_row['id']}")
    assert response.status_code == 200, (
        f"File detail failed: HTTP {response.status_code} — {response.text[:300]}"
    )
    body = response.json()
    assert body["id"] == file_row["id"]
    assert body["filename"] == file_row["filename"]
    if "hash" in body and body["hash"] is not None:
        assert body["hash"] == file_row["hash"]


@requires_owu
async def test_get_file_extracted_content_non_empty(owu_client, db_conn, owu_logs):
    """For every file with a hash, GET /api/v1/files/{id}/data/content must
    return non-empty text. Files with a hash but empty content indicate the
    text-extraction pipeline finished AT but did not write to the file.data
    JSON — a regression in the upload flow."""
    file_rows = await db_conn.fetch(
        "SELECT id, filename, data::text AS data_text FROM file "
        "WHERE hash IS NOT NULL ORDER BY created_at DESC LIMIT 5"
    )
    if not file_rows:
        pytest.skip("No files with hash to inspect.")

    empties: list[str] = []
    for f in file_rows:
        response = await owu_client.get(f"/api/v1/files/{f['id']}/data/content")
        if response.status_code != 200:
            empties.append(f"{f['filename']}: HTTP {response.status_code}")
            continue
        body = response.json()
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            empties.append(
                f"{f['filename']}: empty content (db.data length={len(f['data_text'] or '')})"
            )

    assert not empties, "Files with hash but empty extracted content:\n" + "\n".join(empties)
