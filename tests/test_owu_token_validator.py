"""H1b — OwuTokenValidator negative-cache tests.

Covers the defense-in-depth negative cache that stops a repeated
invalid Bearer from hitting Postgres on every request, without
holding a freshly-created key stale (short TTL) and without letting a
distinct-token flood grow the cache unbounded (size cap).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from src.core.config import settings
from src.services.owu.owu_token_validator import OwuTokenValidator


@pytest.fixture(autouse=True)
def _stub_owu_token_validator():
    """Shadow conftest's same-named autouse stub — these tests exercise the
    REAL ``validate`` (negative cache), mocking only ``_lookup`` (the DB hop)."""
    yield


@pytest.fixture
def validator() -> OwuTokenValidator:
    return OwuTokenValidator(db_engine=object())


async def _expect_401(validator: OwuTokenValidator, token: str) -> None:
    with pytest.raises(HTTPException) as exc:
        await validator.validate(token)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_same_invalid_token_hits_db_once(validator, monkeypatch) -> None:
    """Repeated identical bad token → _lookup (DB) called exactly once."""
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(validator, "_lookup", lookup)
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 30.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 2048)

    for _ in range(5):
        await _expect_401(validator, "sk-bad")

    assert lookup.await_count == 1


@pytest.mark.asyncio
async def test_distinct_tokens_bounded_by_cap(validator, monkeypatch) -> None:
    """A flood of distinct bad tokens never grows the cache past the cap."""
    monkeypatch.setattr(validator, "_lookup", AsyncMock(return_value=None))
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 30.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 10)

    for i in range(50):
        await _expect_401(validator, f"sk-bad-{i}")

    assert len(validator._negative) <= 10


@pytest.mark.asyncio
async def test_valid_token_not_negative_cached(validator, monkeypatch) -> None:
    """A valid token returns its user_id and never lands in the negative cache."""
    monkeypatch.setattr(validator, "_lookup", AsyncMock(return_value="user-123"))
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 30.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 2048)

    assert await validator.validate("sk-good") == "user-123"
    assert "sk-good" not in validator._negative


@pytest.mark.asyncio
async def test_negative_entry_expires_then_key_works(validator, monkeypatch) -> None:
    """After the TTL lapses, a now-valid token is re-looked-up (no stale 401)."""
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 5.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 2048)

    monkeypatch.setattr(validator, "_lookup", AsyncMock(return_value=None))
    await _expect_401(validator, "sk-later-valid")

    validator._negative["sk-later-valid"] = 0.0
    monkeypatch.setattr(validator, "_lookup", AsyncMock(return_value="user-9"))

    assert await validator.validate("sk-later-valid") == "user-9"
    assert "sk-later-valid" not in validator._negative


@pytest.mark.asyncio
async def test_503_not_negative_cached(validator, monkeypatch) -> None:
    """A DB outage (503 from _lookup) must not be cached — next call retries."""
    lookup = AsyncMock(side_effect=HTTPException(status_code=503, detail="db down"))
    monkeypatch.setattr(validator, "_lookup", lookup)
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 30.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 2048)

    for _ in range(3):
        with pytest.raises(HTTPException) as exc:
            await validator.validate("sk-during-outage")
        assert exc.value.status_code == 503

    assert "sk-during-outage" not in validator._negative
    assert lookup.await_count == 3


@pytest.mark.asyncio
async def test_cache_disabled_when_max_zero(validator, monkeypatch) -> None:
    """max=0 disables the negative cache → every attempt re-hits the DB."""
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(validator, "_lookup", lookup)
    monkeypatch.setattr(settings, "owu_token_negative_cache_ttl_seconds", 30.0)
    monkeypatch.setattr(settings, "owu_token_negative_cache_max", 0)

    for _ in range(4):
        await _expect_401(validator, "sk-bad")

    assert lookup.await_count == 4
    assert validator._negative == {}
