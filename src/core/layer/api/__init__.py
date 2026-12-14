"""Concrete HTTP request/response value objects.

Frozen-dataclass implementations of the contracts declared in
:mod:`src.interfaces.api`. Callers programme against the interfaces;
these concretes are the default implementation the transport
(:class:`src.core.api.http_api_client.HttpApiClient`) builds and yields.
"""

from src.core.layer.api.core_http_request import CoreHttpRequest
from src.core.layer.api.core_http_response import CoreHttpResponse

__all__ = ["CoreHttpRequest", "CoreHttpResponse"]
