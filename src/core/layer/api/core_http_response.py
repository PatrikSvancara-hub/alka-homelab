"""Default :class:`ICoreHttpResponse` implementation.

Frozen dataclass — captured at the moment the transport assembled the
response. See :mod:`src.core.layer.api.i_core_http_response` for the
interface that callers programme against.
"""

from __future__ import annotations

import json as json_lib
from dataclasses import dataclass, field
from typing import Any, TypeVar, overload

from src.interfaces.api.i_core_http_response import ICoreHttpResponse
from src.utils.serialization.serializer_provider import AppBaseModel

T = TypeVar("T", bound=AppBaseModel)


@dataclass(frozen=True)
class CoreHttpResponse(ICoreHttpResponse):
    """Immutable HTTP response — what came back from the upstream.

    The dataclass fields satisfy the ABC's abstract properties (Python
    treats a class attribute that shadows an abstract method as a
    concrete implementation), so no manual property forwarding is
    needed for ``status_code`` / ``headers`` / ``body`` / ``final_url``.
    """

    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    final_url: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    @overload
    def json(self) -> Any: ...
    @overload
    def json(self, response_type: type[T]) -> T: ...
    def json(self, response_type: type[T] | None = None) -> T | Any:
        raw = json_lib.loads(self.body) if self.body else None
        if response_type is None:
            return raw
        return response_type.model_validate(raw)
