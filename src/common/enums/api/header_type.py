"""
Shared HTTP header names used across both FastAPI apps.

Centralises the literal strings the platform passes as keys when:

- Reading inbound request metadata
  (``request.headers.get(HeaderType.X_SESSION_ID)``)
- Writing outbound response metadata
  (``StreamingResponse(headers={HeaderType.CACHE_CONTROL: "no-cache"})``)
- Building outbound HTTP requests from services
  (httpx clients calling the MLX gateway, SearXNG, Open WebUI, Forge)

``StrEnum`` keeps the value side identical to the literal string so the
enum is a drop-in replacement anywhere a header *name* appears today.
Header **values** (``"Bearer ..."``, ``"no-cache"``, ``"keep-alive"``)
deliberately stay outside this enum — they belong to per-call semantics,
not to the header registry.

The canonical capitalisation here matches the form already used in the
codebase (``Authorization``, ``Cache-Control``, ``X-Session-Id``). HTTP
header names are case-insensitive on the wire, so the canonical form is
about readability and grep-ability, not protocol correctness.
"""

from __future__ import annotations

from enum import StrEnum


class HeaderType(StrEnum):
    """Canonical HTTP header names used as dict / lookup keys.

    Members are grouped by family in source order so the file reads
    as a small inventory: standard request/response headers first,
    then SSE-streaming control headers shared by every streaming
    completion path, then the platform's custom ``X-*`` headers
    (forwarding metadata, session anchoring, language-pipeline opt-out,
    user identification for adapter auth).
    """

    ACCEPT = "Accept"
    AUTHORIZATION = "Authorization"
    CONTENT_TYPE = "Content-Type"
    WWW_AUTHENTICATE = "WWW-Authenticate"
    USER_AGENT = "User-Agent"

    CACHE_CONTROL = "Cache-Control"
    CONNECTION = "Connection"
    X_ACCEL_BUFFERING = "X-Accel-Buffering"

    X_FORWARDED_FOR = "X-Forwarded-For"
    X_FORWARDED_USER = "X-Forwarded-User"
    X_USER_ID = "X-User-Id"
    X_SESSION_ID = "X-Session-Id"
    X_SKIP_CORRECTION = "X-Skip-Correction"
