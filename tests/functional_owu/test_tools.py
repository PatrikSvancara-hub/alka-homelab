from __future__ import annotations

import time

from .conftest import requires_owu

MINIMAL_TOOL_CONTENT = '''"""
title: Functional Test Tool
description: No-op tool used by the functional test suite to verify save works.
requirements:
"""


class Tools:
    def __init__(self) -> None:
        pass

    def echo(self, message: str) -> str:
        """Echo a message back. Used to verify spec extraction works."""
        return message
'''


@requires_owu
async def test_list_tools_matches_db(owu_client, db_conn, owu_logs):
    """GET /api/v1/tools/ must return as many entries as the `tool` table holds.
    A 500 here indicates the tool model fails to (de)serialize — usually a
    schema delta from a skipped migration."""
    response = await owu_client.get("/api/v1/tools/")
    assert response.status_code == 200, (
        f"Tools list failed: HTTP {response.status_code} — {response.text[:300]}"
    )
    api_items = response.json()
    db_count = await db_conn.fetchval("SELECT COUNT(*) FROM tool")
    assert len(api_items) == db_count, f"API returned {len(api_items)} tools, DB has {db_count}."


@requires_owu
async def test_create_minimal_tool_persists(owu_client, db_conn, owu_logs):
    """POST /api/v1/tools/create with a syntactically-valid noop tool must
    return 200 and create a row in `tool`. If this fails the response body
    will surface the real exception (BadRequest detail = wrapped Python /
    SQL error).
    """
    tool_id = f"functional_test_tool_{int(time.time())}"
    payload = {
        "id": tool_id,
        "name": "Functional Test Tool",
        "content": MINIMAL_TOOL_CONTENT,
        "meta": {"description": "Functional-test tool", "manifest": {}},
        "access_grants": [],
    }

    try:
        response = await owu_client.post("/api/v1/tools/create", json=payload)
        assert response.status_code == 200, (
            f"Tool save failed (this is the user-reported error):\n"
            f"  HTTP {response.status_code}\n"
            f"  body: {response.text}"
        )
        body = response.json()
        assert body["id"] == tool_id, body
        assert body["name"] == "Functional Test Tool"

        db_row = await db_conn.fetchrow(
            "SELECT id, name, length(content) AS content_len, "
            "length(specs) AS specs_len FROM tool WHERE id = $1",
            tool_id,
        )
        assert db_row is not None, "Tool not persisted in DB after 200 response."
        assert db_row["content_len"] > 0
        assert db_row["specs_len"] > 0, (
            "`tool.specs` is empty — get_tool_specs() failed to introspect the Tools class."
        )
    finally:
        try:
            await owu_client.delete(f"/api/v1/tools/id/{tool_id}/delete")
        except Exception:
            pass
        await db_conn.execute("DELETE FROM tool WHERE id = $1", tool_id)


@requires_owu
async def test_create_tool_with_invalid_python_surfaces_real_error(owu_client, owu_logs):
    """A tool with a syntax error must NOT come back as a generic 'Error
    creating tools' — the response must contain the actual SyntaxError
    line/col. Catches the regression where the handler swallows exceptions."""
    tool_id = f"functional_test_broken_{int(time.time())}"
    broken_content = (
        '"""title: Broken\ndescription: intentionally invalid\nrequirements: \n"""\n\n'
        "class Tools  # missing colon\n"
        "    def foo(self): pass\n"
    )
    payload = {
        "id": tool_id,
        "name": "Broken",
        "content": broken_content,
        "meta": {"description": "broken", "manifest": {}},
        "access_grants": [],
    }
    response = await owu_client.post("/api/v1/tools/create", json=payload)
    assert response.status_code == 400, (
        f"Expected 400 for invalid Python; got {response.status_code} — {response.text[:300]}"
    )
    detail = (response.json().get("detail") or "").strip()
    assert detail, f"Empty error detail — diagnostic information lost: {response.text}"
    assert detail.lower() != "error creating tools", (
        f"Error detail is the generic placeholder — the real exception was swallowed: {detail!r}"
    )
