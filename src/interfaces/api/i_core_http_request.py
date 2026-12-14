"""Contract for an outbound HTTP request value object.

Describes WHAT to send — verb, URL parts, headers, body — without
binding to any specific transport. The transport layer
(:class:`src.core.api.http_api_client.HttpApiClient`) consumes an
:class:`ICoreHttpRequest` and produces an
:class:`src.interfaces.api.i_core_http_response.ICoreHttpResponse`.

The ``json`` field accepts a Pydantic
:class:`AppBaseModel` so callers can pass typed request bodies
directly — the transport is expected to serialise via
:class:`SerializerProvider` (``exclude_none``). Raw ``dict`` /
``list`` / scalar payloads are also accepted for endpoints without a
Pydantic schema.

Modelled as a :class:`typing.Protocol` (structural typing) — same
reasoning as :class:`ICoreHttpResponse`. See its module docstring.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import httpx

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.utils.serialization.serializer_provider import AppBaseModel

HeaderMap = dict[str | HeaderType, str | HeaderValue]


@runtime_checkable
class ICoreHttpRequest(Protocol):
    """Read-only contract for an outbound HTTP request.

    Implementations are expected to be immutable value objects so the
    same request can be safely retried or logged without aliasing
    bugs. Body fields (``json`` / ``form_data`` / ``files`` /
    ``content``) are mutually exclusive — implementations are
    expected to enforce that at construction time.
    """

    method: str
    """HTTP verb — ``"GET"``, ``"POST"``, ``"PUT"``, ``"PATCH"``,
    ``"DELETE"``, ``"HEAD"``."""

    path: str
    """Request path. Absolute URLs are allowed and take precedence
    over :attr:`base_url`."""

    base_url: str | None
    """Optional base URL prepended to :attr:`path`. ``None`` defers
    to the client-level base URL."""

    headers: HeaderMap | None
    """Per-request headers. Merged with the client's default headers;
    per-request wins on key clash."""

    query_params: dict[str, Any] | None
    """Query-string parameters (``?key=value``)."""

    json: AppBaseModel | Any
    """JSON request body. Accepts a Pydantic
    :class:`AppBaseModel` (serialised by the transport via
    :class:`SerializerProvider`) or any raw JSON-encodable value."""

    form_data: dict[str, Any] | None
    """URL-encoded form body
    (``application/x-www-form-urlencoded``)."""

    files: dict[str, Any] | None
    """Multipart-upload payload — dict mapping field name to a value
    the transport accepts (raw bytes, file handle, or
    ``(filename, bytes, content_type)`` tuple)."""

    content: bytes | str | None
    """Raw body bytes / string for endpoints that want neither JSON
    nor form encoding."""

    timeout: float | httpx.Timeout | None
    """Per-request timeout override. ``None`` keeps the client
    default."""

    @property
    def has_body(self) -> bool:
        """``True`` when any of ``json`` / ``form_data`` / ``files``
        / ``content`` is set."""
        ...
