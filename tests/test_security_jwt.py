"""K13 — JWT decode compatibility matrix (python-jose → PyJWT swap).

Pins the contract of :func:`decode_token` across the library change:
explicit HS256 allowlist, ``type`` claim check, 401 on every failure
mode (never 500), ``aud``/``nbf`` compatibility. Token issuance is gone
from FastAPI; these tokens are forged in-test the way OWU-era tokens
were built (HS256 + SECRET_KEY).
"""

from __future__ import annotations

import time

import jwt
import pytest
from fastapi import HTTPException

from src.core.config import settings
from src.core.security import decode_token


def _make(payload: dict, *, alg: str | None = None, key: str | None = None) -> str:
    return jwt.encode(
        payload,
        key or settings.secret_key,
        algorithm=alg or settings.algorithm,
    )


def _base_payload(**overrides: object) -> dict:
    now = int(time.time())
    payload: dict = {
        "sub": "user-1",
        "type": "access",
        "exp": now + 3600,
        "iat": now,
    }
    payload.update(overrides)
    return payload


def test_valid_hs256_access_token() -> None:
    assert decode_token(_make(_base_payload())) == "user-1"


def test_expired_token_is_401() -> None:
    token = _make(_base_payload(exp=int(time.time()) - 10))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_bad_signature_is_401() -> None:
    token = _make(_base_payload(), key="not-the-secret-0123456789012345678901234567890123456789")
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_alg_none_is_401() -> None:
    token = jwt.encode(_base_payload(), key="", algorithm="none")
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_wrong_algorithm_is_401() -> None:
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(_base_payload(), private, algorithm="RS256")
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_wrong_type_claim_is_401() -> None:
    token = _make(_base_payload(type="refresh"))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_expected_type_refresh_matches_refresh() -> None:
    token = _make(_base_payload(type="refresh"))
    assert decode_token(token, expected_type="refresh") == "user-1"


def test_missing_sub_is_401_not_500() -> None:
    payload = _base_payload()
    del payload["sub"]
    with pytest.raises(HTTPException) as excinfo:
        decode_token(_make(payload))
    assert excinfo.value.status_code == 401


def test_non_string_sub_is_401() -> None:
    with pytest.raises(HTTPException) as excinfo:
        decode_token(_make(_base_payload(sub=12345)))
    assert excinfo.value.status_code == 401


def test_aud_absent_accepted() -> None:
    assert decode_token(_make(_base_payload())) == "user-1"


def test_aud_expected_string_accepted() -> None:
    token = _make(_base_payload(aud="alka"))
    assert decode_token(token) == "user-1"


def test_aud_list_containing_expected_accepted() -> None:
    token = _make(_base_payload(aud=["other-service", "alka"]))
    assert decode_token(token) == "user-1"


def test_foreign_aud_is_401() -> None:
    """Approved K13 policy (b): `aud` present must name this API. jose
    3.5.0 rejected every `aud`; verify_aud=False accepted every `aud`;
    this accepts only EXPECTED_AUDIENCE."""
    token = _make(_base_payload(aud="some-other-service"))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_malformed_aud_type_is_401() -> None:
    token = _make(_base_payload(aud=123))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_null_aud_is_401() -> None:
    token = _make(_base_payload(aud=None))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_future_nbf_is_401() -> None:
    token = _make(_base_payload(nbf=int(time.time()) + 3600))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


def test_garbage_token_is_401() -> None:
    with pytest.raises(HTTPException) as excinfo:
        decode_token("definitely-not-a-jwt")
    assert excinfo.value.status_code == 401


@pytest.mark.parametrize("claim", ["exp", "nbf", "iat"])
def test_wrong_type_numeric_claim_is_401(claim: str) -> None:
    token = _make(_base_payload(**{claim: []}))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401


@pytest.mark.parametrize("claim", ["exp", "nbf", "iat"])
def test_infinite_numeric_claim_is_401(claim: str) -> None:
    token = _make(_base_payload(**{claim: float("inf")}))
    with pytest.raises(HTTPException) as excinfo:
        decode_token(token)
    assert excinfo.value.status_code == 401
