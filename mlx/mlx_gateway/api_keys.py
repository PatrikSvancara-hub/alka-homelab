# =============================================================================
# mlx/mlx_gateway/api_keys.py
#
# Header-only admission authentication for the OpenAI-compatible surface.
# A record flagged require_both (the admin record and new user keys by
# default) requires both the Bearer token and its header pair. Only records
# relaxed with ``--either-channel`` accept either one alone.
# The outside error is always a uniform 401 KEY_INVALID — the reason
# (missing|unknown|expired|revoked|partial_pair|store) is logged internally
# as a fixed token and never reaches the client.
#
# Hardening rules: every stored record is compared on every request (no
# early-return timing oracle), digests are compared with
# ``hmac.compare_digest``, presented values are syntax-checked before being
# hashed, and an unavailable store fails closed.
# =============================================================================

from __future__ import annotations

import hmac
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .exceptions import GatewayError
from .key_store import KeyRecord, KeyStoreReader, StoreUnavailable, hash_secret
from .utils.http_protocol import GENERATED_NAME_PATTERN

log = logging.getLogger("mlx.gateway.auth")

KEY_INVALID_CODE = "KEY_INVALID"
KEY_INVALID_MESSAGE = "Invalid API key"

# Presented values are syntax-checked before hashing so unbounded or non-ASCII
# input never reaches the digest path. The legacy Caddy matcher accepted an
# arbitrary non-empty admin header verbatim, so preserve that compatibility.
_MIN_BEARER_LENGTH = 8
_MIN_HEADER_SECRET_LENGTH = 1
_MAX_SECRET_LENGTH = 512
_PRINTABLE_ASCII = re.compile(r"[\x21-\x7e]+")

_REASON_MISSING = "missing"
_REASON_UNKNOWN = "unknown"
_REASON_EXPIRED = "expired"
_REASON_REVOKED = "revoked"
_REASON_PARTIAL_PAIR = "partial_pair"
_REASON_STORE = "store"


@dataclass(frozen=True)
class AuthenticatedKey:
    """Successful admission: the matched record plus what to strip upstream."""

    record: KeyRecord
    strip_header_names: frozenset[str]


class ApiKeyAuthenticator:
    """Authenticates requests against the hash-only key store snapshot."""

    def __init__(self, store_path: str | Path) -> None:
        self._reader = KeyStoreReader(store_path)

    def authenticate(self, headers: Mapping[str, str]) -> AuthenticatedKey:
        provided = {name.lower(): value for name, value in headers.items()}
        bearer = self._bearer_token(provided)

        try:
            records = self._reader.load()
        except StoreUnavailable as exc:
            raise self._unavailable(_REASON_STORE, exc) from exc

        matched: KeyRecord | None = None
        bearer_digest = hash_secret(bearer) if bearer is not None else None
        saw_any_credential = "authorization" in provided
        partial_pair = False

        for record in records:
            header_value = provided.get(record.header_name.lower())
            saw_any_credential = saw_any_credential or record.header_name.lower() in provided

            header_digest = (
                hash_secret(header_value)
                if header_value is not None and self._usable_secret(header_value)
                else None
            )

            bearer_ok = bearer_digest is not None and hmac.compare_digest(
                bearer_digest, record.bearer_sha256
            )
            header_ok = header_digest is not None and hmac.compare_digest(
                header_digest, record.header_value_sha256
            )

            if record.require_both:
                if bearer_ok and header_ok:
                    matched = record
                elif bearer_ok or header_ok:
                    partial_pair = True
            elif bearer_ok or header_ok:
                matched = record

        if matched is not None:
            if matched.revoked:
                raise self._reject(_REASON_REVOKED)

            if self._is_expired(matched.expires_at):
                raise self._reject(_REASON_EXPIRED)

            return AuthenticatedKey(
                record=matched,
                strip_header_names=self._strip_names(matched, provided),
            )

        if partial_pair:
            raise self._reject(_REASON_PARTIAL_PAIR)

        raise self._reject(_REASON_MISSING if not saw_any_credential else _REASON_UNKNOWN)

    @staticmethod
    def _bearer_token(provided: Mapping[str, str]) -> str | None:
        value = provided.get("authorization")

        if value is None:
            return None

        scheme, separator, token = value.partition(" ")

        # Exact "Bearer" scheme (U1: byte-for-byte parity with the removed
        # Caddy matcher `header Authorization "Bearer {$MLX_API_KEY}"`).
        if separator != " " or scheme != "Bearer" or not token:
            return None

        if not _PRINTABLE_ASCII.fullmatch(token) or not (
            _MIN_BEARER_LENGTH <= len(token) <= _MAX_SECRET_LENGTH
        ):
            return None

        return token

    @staticmethod
    def _usable_secret(value: str) -> bool:
        return (
            _MIN_HEADER_SECRET_LENGTH <= len(value) <= _MAX_SECRET_LENGTH
            and _PRINTABLE_ASCII.fullmatch(value) is not None
        )

    @staticmethod
    def _strip_names(matched: KeyRecord, provided: Mapping[str, str]) -> frozenset[str]:
        names = {matched.header_name.lower()}

        for name in provided:
            if GENERATED_NAME_PATTERN.fullmatch(name):
                names.add(name)

        return frozenset(names)

    @staticmethod
    def _is_expired(expires_at: str | None) -> bool:
        if expires_at is None:
            return False

        try:
            moment = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return True

        if moment.tzinfo is None:
            return True

        return moment <= datetime.now(UTC)

    @staticmethod
    def _reject(reason: str) -> GatewayError:
        log.warning("api key admission rejected reason=%s", reason)
        return GatewayError(401, KEY_INVALID_CODE, KEY_INVALID_MESSAGE)

    @staticmethod
    def _unavailable(reason: str, exc: StoreUnavailable) -> GatewayError:
        log.warning("api key store unavailable reason=%s cause=%s", reason, exc.reason)
        return GatewayError(401, KEY_INVALID_CODE, KEY_INVALID_MESSAGE)
