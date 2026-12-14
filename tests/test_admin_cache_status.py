"""
Admin /admin/cache-status endpoint tests.

Verifies that the snapshot returns the expected schema and the
``pressure_ratio`` stays in [0.0, 1.0] under both empty and populated
cache states.
"""

from __future__ import annotations

import pytest

from tests.conftest import AUTH_HEADERS


async def test_cache_status_requires_auth(client) -> None:
    """R3: admin endpoint must reject anonymous callers — it can no
    longer rely on Caddy's @public_ip block once the stack goes public."""
    resp = await client.get("/admin/cache-status")
    assert resp.status_code == 401


async def test_cache_status_returns_expected_schema(client) -> None:
    """All three caches and the pressure_ratio must be present in the JSON."""
    resp = await client.get("/admin/cache-status", headers=AUTH_HEADERS)
    assert resp.status_code == 200
    data = resp.json()

    assert set(data.keys()) == {
        "session_language",
        "file_read",
        "rag",
        "pressure_ratio",
    }

    assert {"entries", "max_entries"} <= data["session_language"].keys()
    assert {"entries", "max_entries", "bytes", "max_bytes"} <= data["file_read"].keys()
    assert {"entries", "max_entries"} <= data["rag"].keys()

    assert 0.0 <= data["pressure_ratio"] <= 1.0


async def test_cache_status_reports_populated_state(client) -> None:
    """Pressure ratio reflects file-read + RAG cache usage."""
    from src.common.models.context import RAGContextResponse
    from src.services.agent_tools import (
        _FILE_CACHE_MAX_BYTES,
        _file_cache_clear_all,
        _file_cache_put,
    )
    from src.utils.context_builder import (
        _rag_cache,
        _rag_cache_clear_all,
    )

    _file_cache_clear_all()
    _rag_cache_clear_all()

    _file_cache_put("p::/tmp/x", b"a" * (512 * 1024), mtime_ns=1)
    _rag_cache["k1"] = RAGContextResponse(context="a", chunk_count=1)
    _rag_cache["k2"] = RAGContextResponse(context="b", chunk_count=1)

    try:
        resp = await client.get("/admin/cache-status", headers=AUTH_HEADERS)
        assert resp.status_code == 200
        data = resp.json()

        assert data["file_read"]["entries"] == 1
        assert data["file_read"]["bytes"] == 512 * 1024
        assert data["file_read"]["max_bytes"] == _FILE_CACHE_MAX_BYTES
        assert data["rag"]["entries"] == 2
        assert data["pressure_ratio"] > 0.0
    finally:
        _file_cache_clear_all()
        _rag_cache_clear_all()


pytestmark = pytest.mark.asyncio
