"""Build versioned mount prefixes for Alka's FastAPI routers."""

from __future__ import annotations

from enum import StrEnum


class ApiVersion(StrEnum):
    """Supported public API version segments."""

    V1 = "v1"


class ApiRouting:
    """Build prefixes under ``/api/<version>``."""

    _CUSTOM_BASE = "/api"

    @classmethod
    def custom(cls, version: ApiVersion, *parts: str) -> str:
        """Build a custom-API prefix: ``/api/<version>[/<parts…>]``.

        Empty ``parts`` returns the bare ``/api/<version>`` — useful
        for routers that declare sub-paths internally (e.g. MCP)."""
        suffix = cls._join(*parts)
        return f"{cls._CUSTOM_BASE}/{version}{suffix}"

    @staticmethod
    def _join(*parts: str) -> str:
        """Join non-empty path parts with single slashes. Returns
        empty string when nothing is given so callers can use the
        prefix on its own."""
        clean = [p.strip("/") for p in parts if p and p.strip("/")]
        return "/" + "/".join(clean) if clean else ""
