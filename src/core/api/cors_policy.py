"""Method and header allowlists for the FastAPI CORS middleware.

Origins are configured separately in ``settings.cors_origins``.
Extend these lists only for methods or headers that callers need.
"""

from __future__ import annotations

ALLOWED_METHODS: list[str] = ["GET", "POST", "OPTIONS"]

ALLOWED_HEADERS: list[str] = [
    "Authorization",
    "Content-Type",
    "Accept",
    "Accept-Language",
    "X-OpenWebUI-User-Id",
    "X-OpenWebUI-User-Email",
    "X-OpenWebUI-User-Name",
    "X-OpenWebUI-User-Role",
    "X-Session-Id",
]
