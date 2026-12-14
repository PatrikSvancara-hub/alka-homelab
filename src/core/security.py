import bcrypt
import jwt
from fastapi import HTTPException, status

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.core.config import settings

CLAIM_TYPE = "type"
CLAIM_SUB = "sub"
CLAIM_AUD = "aud"
TOKEN_TYPE_ACCESS = "access"
EXPECTED_AUDIENCE = "alka"

CREDENTIALS_EXCEPTION = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
)


def hash_password(plain: str) -> str:
    """Return a bcrypt hash of *plain*."""
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def _audience_matches(aud: object) -> bool:
    """Accept only a well-formed audience naming this API (K13 policy b)."""
    if isinstance(aud, str):
        return aud == EXPECTED_AUDIENCE
    if isinstance(aud, list):
        return all(isinstance(entry, str) for entry in aud) and EXPECTED_AUDIENCE in aud
    return False


def decode_token(token: str, expected_type: str = TOKEN_TYPE_ACCESS) -> str:
    """Decode a JWT and return the `sub` claim. Raises 401 on any failure.

    K13 (F-T3-06): PyJWT replaces python-jose. The explicit algorithm
    allowlist is load-bearing — never widen it. Tokens WITHOUT `aud` are accepted
    (OWU-era default); tokens WITH `aud` must name this API
    (EXPECTED_AUDIENCE, str or list-of-str) — a foreign or malformed
    audience is a 401. This closes the cross-service replay hole that
    verify_aud=False left open, and unlike jose 3.5.0 (which rejected
    every `aud`) it will not break if OWU starts emitting `aud`.
    `exp`/`nbf` are validated when present. Every failure — malformed,
    expired, wrong signature/algorithm/type, missing or non-string `sub`
    — is a 401, never a 500.
    """
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            options={"verify_aud": False},
        )
    except (jwt.PyJWTError, TypeError, ValueError, OverflowError) as err:
        raise CREDENTIALS_EXCEPTION from err
    if CLAIM_AUD in payload and not _audience_matches(payload[CLAIM_AUD]):
        raise CREDENTIALS_EXCEPTION
    if payload.get(CLAIM_TYPE) != expected_type:
        raise CREDENTIALS_EXCEPTION
    sub = payload.get(CLAIM_SUB)
    if not isinstance(sub, str) or not sub:
        raise CREDENTIALS_EXCEPTION
    return sub
