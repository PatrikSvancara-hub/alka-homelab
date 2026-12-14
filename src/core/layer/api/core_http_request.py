"""Default :class:`ICoreHttpRequest` implementation.

Frozen dataclass — built at the call site, passed to the transport,
never mutated. See :mod:`src.core.layer.api.i_core_http_request` for
the interface that callers programme against.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from src.interfaces.api.i_core_http_request import HeaderMap, ICoreHttpRequest
from src.utils.serialization.serializer_provider import AppBaseModel


@dataclass(frozen=True)
class CoreHttpRequest(ICoreHttpRequest):
    """Immutable description of an outbound HTTP request.

    Dataclass fields satisfy the ABC's abstract properties. The
    ``__post_init__`` check enforces the body-mutual-exclusion rule
    documented on the interface so the transport layer can trust the
    invariant without re-validating per call.
    """

    method: str
    path: str = ""
    base_url: str | None = None
    headers: HeaderMap | None = None
    query_params: dict[str, Any] | None = None
    json: AppBaseModel | Any = None
    form_data: dict[str, Any] | None = None
    files: dict[str, Any] | None = None
    content: bytes | str | None = None
    timeout: float | httpx.Timeout | None = None

    def __post_init__(self) -> None:
        body_fields = [
            ("json", self.json),
            ("form_data", self.form_data),
            ("files", self.files),
            ("content", self.content),
        ]
        set_fields = [name for name, value in body_fields if value is not None]
        if len(set_fields) > 1:
            raise ValueError(
                f"CoreHttpRequest: body fields are mutually exclusive — "
                f"got {set_fields}. Set only one."
            )

    @property
    def has_body(self) -> bool:
        return (
            self.json is not None
            or self.form_data is not None
            or self.files is not None
            or self.content is not None
        )
