import os
import tempfile
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["CLI_API_KEY"] = "test-cli-key"
os.environ.setdefault("CORS_ORIGINS", "http://localhost:3000")
os.environ["TIKTOKEN_ENABLED"] = "false"

TEST_API_KEY = "test-cli-key"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_KEY}"}


@pytest.fixture(autouse=True)
def _clear_session_language_cache():
    """Process-lifetime cache in session_language_repository must not leak
    across tests — each test gets a fresh in-memory DB, so cached entries
    from previous tests would point at rows that no longer exist."""
    from src.db.repositories.session_language_repository import (
        _cache_clear_all,
    )

    _cache_clear_all()
    yield
    _cache_clear_all()


@pytest.fixture(autouse=True)
def _stub_owu_token_validator():
    """Replace :meth:`OwuTokenValidator.validate` with a deterministic stub.

    Production validate hits the OWU ``api_key`` Postgres table; in the
    test SQLite there is no such table, so without this fixture every
    auth gate that now flows through the validator (MCP and
    ``/v1/chat/completions``) would return 503. The stub accepts
    :data:`TEST_API_KEY` and rejects everything else with a 401, which
    matches what the real validator would do once a key existed.
    """
    from fastapi import HTTPException, status

    from src.services.owu.owu_token_validator import OwuTokenValidator

    async def _stub_validate(self, token: str) -> str:
        if token == TEST_API_KEY:
            return "test-user-id"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired API key",
        )

    with patch.object(OwuTokenValidator, "validate", _stub_validate):
        yield


@pytest.fixture(scope="function")
async def db_engine():
    """Fresh SQLite engine per test — uses a temp file so multiple connections
    (one per request via override_get_db) all see the same database."""
    from src.common.db.entity import Base

    tmp = tempfile.mktemp(suffix=".test.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()
    try:
        os.unlink(tmp)
    except OSError:
        pass


@pytest.fixture(scope="function")
async def db_session(db_engine):
    """Transactional AsyncSession backed by SQLite."""
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture(scope="function")
async def client(db_engine):
    """AsyncClient wired to the FastAPI app.

    Replaces:
      - get_db       → SQLite session factory
    """
    from src.db.session import get_db
    from src.interfaces.owu.i_owu_token_validator import IOwuTokenValidator
    from src.main import app
    from src.services.api.api_key_auth import get_owu_token_validator_dep

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    class _FixedTokenValidator(IOwuTokenValidator):
        """Stub used in every test client — accepts the well-known
        :data:`TEST_API_KEY` and rejects anything else with a 401, so
        the negative-auth assertions on the live route still fire.
        The real validator's reject paths are exercised in
        :mod:`tests.test_owu_token_validator`."""

        async def validate(self, token: str) -> str:
            if token == TEST_API_KEY:
                return "test-user-id"
            from fastapi import HTTPException, status

            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired API key",
            )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_owu_token_validator_dep] = lambda: _FixedTokenValidator()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()
