"""Request correlation context (K15 / F-T1-39).

A server-generated request id ties Mac Caddy entries to gateway log lines
without ever logging request headers. Unverified client-claimed IP
headers (``X-Forwarded-For``, ``Cf-Connecting-Ip`` as seen by the
gateway — the gateway sits behind Mac Caddy and cannot validate them
itself) are flagged as CLAIMED, never presented as identity.
"""

from __future__ import annotations

import contextvars
import re
import uuid

REQUEST_ID_HEADER = "X-Alka-Request-Id"
#: client-claimed IP headers — presence is flagged, values are NEVER logged
CLAIMED_IP_HEADERS: tuple[str, ...] = ("cf-connecting-ip", "x-forwarded-for")
PEER_UNKNOWN = "unknown"
CLAIMED_IP_MARKER = " claimed-ip-unverified"

_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("alka_request_id", default="")


def new_request_id() -> str:
    return uuid.uuid4().hex


def sanitize_inbound(value: str | None) -> str:
    """Reuse a well-formed upstream id; otherwise mint a fresh one."""
    if value and _VALID_ID.fullmatch(value):
        return value
    return new_request_id()


def set_request_id(rid: str) -> contextvars.Token[str]:
    return _request_id.set(rid)


def reset_request_id(token: contextvars.Token[str]) -> None:
    _request_id.reset(token)


def get_request_id() -> str:
    return _request_id.get()
