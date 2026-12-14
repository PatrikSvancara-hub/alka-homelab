"""Typed JSON-RPC 2.0 envelopes for the MCP transport.

The request shape mirrors the spec verbatim
(``{jsonrpc, id?, method, params?}``). Two response shapes cover both
sides of the success/error split in the MCP transport specification.

Why both envelopes are explicit DTOs (not generic dicts):

* FastAPI can declare ``response_model = McpJsonRpcSuccess |
  McpJsonRpcFailure`` and generate accurate OpenAPI docs.
* ``SerializerProvider.to_dict`` produces stable, ``None``-stripped
  output — important for the SSE wire format where every byte
  matters.
* Tests can assert on attribute access instead of fragile dict
  indexing.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from src.utils.serialization.serializer_provider import AppBaseModel


class McpJsonRpcRequest(AppBaseModel):
    """JSON-RPC 2.0 request received by the MCP endpoint."""

    jsonrpc: str = Field(
        default="2.0",
        description="Protocol literal; must be '2.0' per JSON-RPC spec.",
    )

    method: str = Field(
        ...,
        description=(
            "RPC method name — one of 'initialize', "
            "'notifications/initialized', 'tools/list', 'tools/call'."
        ),
    )

    params: dict[str, Any] = Field(
        default_factory=dict,
        description="Method-specific parameter object. Empty when omitted.",
    )

    id: int | str | None = Field(
        default=None,
        description=(
            "Request id echoed back in the response. Notifications "
            "omit this field; the server then replies with HTTP 202."
        ),
    )


class McpJsonRpcErrorBody(AppBaseModel):
    """The ``error`` block of a JSON-RPC 2.0 failure response."""

    code: int = Field(
        ...,
        description=(
            "JSON-RPC standard error code (-32700 parse, -32600 invalid "
            "request, -32601 method not found, -32602 invalid params, "
            "-32603 internal)."
        ),
    )

    message: str = Field(
        ...,
        description="Short human-readable explanation for the operator.",
    )


class McpJsonRpcSuccess(AppBaseModel):
    """JSON-RPC 2.0 success envelope."""

    jsonrpc: str = Field(default="2.0")
    id: int | str | None = Field(default=None)
    result: dict[str, Any] = Field(...)


class McpJsonRpcFailure(AppBaseModel):
    """JSON-RPC 2.0 failure envelope."""

    jsonrpc: str = Field(default="2.0")
    id: int | str | None = Field(default=None)
    error: McpJsonRpcErrorBody = Field(...)
