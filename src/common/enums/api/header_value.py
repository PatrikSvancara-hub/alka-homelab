"""
Shared HTTP header **values** used across both FastAPI apps.

Companion to :class:`src.common.enums.api.header_type.HeaderType`. While
``HeaderType`` enumerates header *names* (the dict keys), this module
enumerates the small set of constant *values* that the platform passes
on those headers — ``"no-cache"`` for ``Cache-Control``, ``"no"`` for
``X-Accel-Buffering``, ``"keep-alive"`` for ``Connection``, ``"Bearer"``
for the WWW-Authenticate scheme and the ``Authorization: Bearer …``
prefix.

Per-call dynamic values (the token after ``Bearer ``, request IDs, user
agents, etc.) are NOT enumerated — they are inputs, not registry
constants. Only literal strings that recur across multiple callsites
belong here.

``StrEnum`` keeps the value side identical to the literal so a value
can be passed directly anywhere a ``str`` is expected, without
``.value`` indirection, and existing equality comparisons against the
literal continue to work.
"""

from __future__ import annotations

from enum import StrEnum


class HeaderValue(StrEnum):
    """Canonical HTTP header values used as dict values / value prefixes.

    Grouped by family in source order: SSE-streaming control values
    first (the dominant repeated pattern in this codebase), then the
    auth scheme literal used by ``WWW-Authenticate`` and the
    ``Authorization`` prefix.
    """

    NO_CACHE = "no-cache"
    NO = "no"
    KEEP_ALIVE = "keep-alive"

    BEARER = "Bearer"
