"""Shared utilities used by the OpenWebUI adapter."""

from __future__ import annotations

from fastapi import Request

from src.common.enums.api.header_type import HeaderType


def get_user_id(request: Request) -> str:
    """
    Extract user identity from request headers.

    Falls back to 'anonymous' when no identity header is present.
    """
    return (
        request.headers.get(HeaderType.X_USER_ID)
        or request.headers.get(HeaderType.X_FORWARDED_USER)
        or "anonymous"
    )
