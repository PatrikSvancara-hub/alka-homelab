from __future__ import annotations

import pytest

from .conftest import requires_owu


@requires_owu
async def test_list_knowledge_collections_matches_db(owu_client, db_conn, owu_logs):
    """GET /api/v1/knowledge/ must return every row that exists in the
    `knowledge` table (admin sees all). Mismatch = API filtering or pagination
    broken."""
    response = await owu_client.get("/api/v1/knowledge/")
    assert response.status_code == 200, (
        f"List failed: HTTP {response.status_code} — body: {response.text[:500]}"
    )
    body = response.json()

    if isinstance(body, dict):
        items = body["items"]
    else:
        items = body

    api_ids = sorted(item["id"] for item in items)

    rows = await db_conn.fetch("SELECT id, name FROM knowledge ORDER BY id")
    db_ids = sorted(r["id"] for r in rows)

    assert api_ids == db_ids, (
        f"\nAPI returned {len(api_ids)} KB(s): {api_ids}\n"
        f"DB has {len(db_ids)} KB(s): {db_ids}\n"
        f"DB names: {[(r['id'], r['name']) for r in rows]}"
    )


@requires_owu
async def test_get_knowledge_detail_matches_db(owu_client, db_conn, owu_logs):
    """GET /api/v1/knowledge/{id} returns metadata + list of files.
    Validates response shape against the DB row."""
    kb_row = await db_conn.fetchrow(
        "SELECT id, name, description FROM knowledge ORDER BY created_at LIMIT 1"
    )
    if kb_row is None:
        pytest.skip("DB has no knowledge rows — create at least one KB first.")

    response = await owu_client.get(f"/api/v1/knowledge/{kb_row['id']}")
    assert response.status_code == 200, (
        f"Detail failed: HTTP {response.status_code} — body: {response.text[:500]}"
    )
    body = response.json()

    assert body["id"] == kb_row["id"]
    assert body["name"] == kb_row["name"]
    assert (body.get("description") or "") == (kb_row["description"] or "")
    assert "files" in body, f"Response missing 'files' key: {body.keys()}"


@requires_owu
async def test_no_orphan_knowledge_collections(owu_client, db_conn, owu_logs):
    """Every KB returned by the list endpoint must be fetchable individually.
    Detects auth/permission leaks where the list shows IDs the detail call
    cannot return."""
    response = await owu_client.get("/api/v1/knowledge/")
    body = response.json()
    items = body["items"] if isinstance(body, dict) else body

    orphans: list[str] = []
    for item in items:
        detail = await owu_client.get(f"/api/v1/knowledge/{item['id']}")
        if detail.status_code != 200:
            orphans.append(f"{item['id']} ({item['name']}): HTTP {detail.status_code}")

    assert not orphans, "Listed KBs not retrievable by ID:\n" + "\n".join(orphans)
