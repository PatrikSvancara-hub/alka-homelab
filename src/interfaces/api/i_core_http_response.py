"""Contract for an HTTP response value object.

Defines the read-side surface that every transport implementation has
to expose. Callers programme against :class:`ICoreHttpResponse` —
:class:`src.core.layer.api.core_http_response.CoreHttpResponse` is
the default implementation but a test double or a future non-httpx
transport can substitute its own concrete class as long as it
satisfies this contract.

Modelled as a :class:`typing.Protocol` (structural typing) rather
than an ABC. The contract here is "data shape + accessors", not
"behaviour to inherit", and a Protocol lets a frozen dataclass
satisfy the interface through its fields alone — no manual
``@property`` forwarding boilerplate. ``@runtime_checkable`` keeps
``isinstance(obj, ICoreHttpResponse)`` available for tests and
guards that need to verify conformance dynamically.

The interface deliberately exposes ``json(T)`` as a generic parser
so typed callers get the same ergonomic shape as TypeScript's
``response.json<T>()`` and Java's
``mapper.readValue(body, T.class)`` — no separate "typed vs raw"
method families.
"""

from __future__ import annotations

from typing import Any, Protocol, TypeVar, overload, runtime_checkable

from src.utils.serialization.serializer_provider import AppBaseModel

T = TypeVar("T", bound=AppBaseModel)


@runtime_checkable
class ICoreHttpResponse(Protocol):
    """Read-only contract for an HTTP response. Implementations are
    expected to be immutable — every accessor returns data captured at
    the moment the response was constructed."""

    status_code: int
    """HTTP status code returned by the upstream."""

    headers: dict[str, str]
    """Response headers. Keys are expected to be lower-cased by the
    transport so look-ups (``headers.get("content-type")``) are
    case-insensitive at the call site without extra glue."""

    body: bytes
    """Raw response body. Decoding is the caller's choice — use
    :attr:`text` for UTF-8 string, :meth:`json` for parsed JSON."""

    final_url: str
    """URL after any followed redirects. Empty string when the
    transport did not follow / track redirects."""

    @property
    def ok(self) -> bool:
        """``True`` for 2xx status codes, ``False`` otherwise."""
        ...

    @property
    def text(self) -> str:
        """Body decoded as UTF-8."""
        ...

    @overload
    def json(self) -> Any: ...
    @overload
    def json(self, response_type: type[T]) -> T: ...
    def json(self, response_type: type[T] | None = None) -> T | Any:
        """Parse the body as JSON.

        Without ``response_type`` returns the raw decoded structure
        (``dict``/``list``/scalar). With ``response_type`` validates
        the parsed structure against the given Pydantic
        :class:`AppBaseModel` subclass and returns an instance.
        """
        ...
