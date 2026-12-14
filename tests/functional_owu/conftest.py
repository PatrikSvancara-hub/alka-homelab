from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import asyncpg
import httpx
import pytest

OWU_BASE_URL: str = os.environ.get("OWU_BASE_URL", "http://localhost:3000")
OWU_ADMIN_TOKEN: str = os.environ.get("OWU_ADMIN_TOKEN", "")
OWU_DB_URL: str = os.environ.get(
    "OWU_DB_URL",
    "postgresql://user:password@localhost:5432/homelab",
)
OWU_CONTAINER: str = os.environ.get("OWU_CONTAINER", "open-webui")
OWU_LIMA_VM: str = os.environ.get(
    "OWU_LIMA_VM", os.environ.get("ALKA_LIMA_INSTANCE", "alka-homelab")
)


requires_owu = pytest.mark.skipif(
    not OWU_ADMIN_TOKEN,
    reason="Set OWU_ADMIN_TOKEN to an Open WebUI administrator's API key to enable.",
)


@pytest.fixture
async def owu_client() -> AsyncIterator[httpx.AsyncClient]:
    """HTTP client pre-configured with the admin Bearer token.

    Verifies OWU is reachable on the configured base URL before yielding —
    fails fast instead of producing N misleading 'connection refused' errors.
    """
    async with httpx.AsyncClient(
        base_url=OWU_BASE_URL,
        headers={"Authorization": f"Bearer {OWU_ADMIN_TOKEN}"},
        timeout=httpx.Timeout(30.0, connect=5.0),
    ) as client:
        try:
            health = await client.get("/health")
        except httpx.RequestError as exc:
            pytest.fail(
                f"OWU not reachable at {OWU_BASE_URL}: {exc!r}. "
                "Check that the stack is running and OWU_BASE_URL is correct."
            )
        assert health.status_code == 200, (
            f"OWU /health returned {health.status_code}: {health.text[:200]}"
        )
        yield client


@pytest.fixture
async def db_conn() -> AsyncIterator[asyncpg.Connection]:
    """Direct asyncpg connection to the shared Postgres.

    Used both for invariant checks (test_db_invariants.py) and for verifying
    that API responses match what the DB actually holds.
    """
    try:
        conn = await asyncpg.connect(OWU_DB_URL, timeout=5.0)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.fail(
            f"Cannot connect to Postgres at {OWU_DB_URL}: {exc!r}. "
            "Check the port mapping in docker-compose.yml and that the database is running."
        )
    try:
        yield conn
    finally:
        await conn.close()


def _docker_logs(since: str) -> str:
    """Pull OWU container logs from the lima VM. Returns '' if unavailable."""
    if not shutil.which("limactl"):
        return "[owu_logs] limactl not on PATH — log capture skipped\n"
    try:
        result = subprocess.run(
            [
                "limactl",
                "shell",
                OWU_LIMA_VM,
                "--",
                "docker",
                "logs",
                "--since",
                since,
                OWU_CONTAINER,
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return "[owu_logs] docker logs timed out after 20s\n"
    except Exception as exc:
        return f"[owu_logs] failed to fetch logs: {exc!r}\n"

    parts = []
    if result.stdout:
        parts.append(result.stdout)
    if result.stderr:
        parts.append(f"--- stderr ---\n{result.stderr}")
    return "".join(parts) or "[owu_logs] no log lines emitted during the test\n"


@pytest.fixture(autouse=True)
async def _reset_owu_retrieval_client():
    """Drop the module-level :class:`HttpApiClient`'s internal
    ``httpx.AsyncClient`` between tests.

    Why: the client lazy-creates its ``httpx.AsyncClient`` on first use,
    which binds it to the *active* asyncio loop. pytest-asyncio's
    function-scoped runner closes that loop at test teardown. The next
    test would then call into a client whose underlying socket
    belongs to a closed loop, raising ``RuntimeError: Event loop is
    closed`` from the depths of httpx's connection-cleanup path.

    Setting ``_client = None`` is the documented escape valve — the
    next request re-creates the inner client against the new loop.
    Same intent as ``reset_registry_for_tests`` but per-test scoped.
    """
    yield
    from src.services.owu import owu_retrieval_service

    client = owu_retrieval_service._owu_retrieval_client
    if client._client is not None:
        try:
            await client._client.aclose()
        except Exception:
            pass
        client._client = None


@pytest.fixture(autouse=True)
def _override_settings_openwebui_url(monkeypatch: pytest.MonkeyPatch):
    """Point :data:`settings.openwebui_url` at the host-side port mapping
    so live tests can reach OWU from the pytest process running on the
    Mac. The production default ``http://open-webui:8080`` resolves only
    inside the docker-compose network; from the host, OWU is published
    as ``localhost:3000`` (see ``ports: 3000:8080`` in docker-compose).

    Autouse so every test in this directory picks it up without
    boilerplate. monkeypatch reverts automatically at test teardown,
    keeping the override invisible to other test modules.
    """
    from src.core import config

    monkeypatch.setattr(config.settings, "openwebui_url", OWU_BASE_URL)


@pytest.fixture
def owu_admin_token_resolver() -> AsyncMock:
    """Stub :class:`IOwuApiKeyResolver` that returns OWU_ADMIN_TOKEN.

    Why a stub: the parent ``tests/conftest.py`` rewires ``DATABASE_URL``
    to in-memory SQLite for unit tests, so the production
    :class:`OwuApiKeyResolver` (which reads from Postgres ``api_key``)
    raises ``OperationalError: no such table`` in this test environment.
    Injecting a stub keeps the OWU functional suite hitting the *real*
    OWU REST API while leaving the parent SQLite override intact for
    every other test module.

    Tests that exercise auth failure paths build their own stub locally
    (see ``test_retrieval.py::test_live_invalid_bearer_raises…``).
    """
    if not OWU_ADMIN_TOKEN:
        pytest.skip("OWU_ADMIN_TOKEN not set")
    stub = AsyncMock()
    stub.get = AsyncMock(return_value=OWU_ADMIN_TOKEN)
    return stub


@pytest.fixture
def owu_retrieval_service(owu_admin_token_resolver):
    """Pre-built :class:`OwuRetrievalService` for tests that hit OWU's
    retrieval API. Re-creates per test so the module-level
    ``_owu_retrieval_client`` connection pool can be observed in
    isolation if a future test needs it."""
    from src.services.owu.owu_retrieval_service import OwuRetrievalService

    return OwuRetrievalService(api_key_resolver=owu_admin_token_resolver)


@pytest.fixture
def owu_logs(request: pytest.FixtureRequest, capsys: pytest.CaptureFixture[str]):
    """Capture container logs emitted while the test ran and dump them
    on failure (or with ``pytest -s``) so the root cause is visible without
    needing a second `docker logs` invocation.

    Implementation note: ``docker logs --since=<RFC3339-or-relative>`` is
    inclusive of the start time, so we record the timestamp immediately
    before yielding to the test.
    """
    started_at = time.gmtime()
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", started_at)
    yield since

    logs = _docker_logs(since)
    header = f"\n========== OWU container logs (since {since}) ==========\n"
    footer = "========== end OWU container logs ==========\n"
    print(f"{header}{logs}{footer}")
