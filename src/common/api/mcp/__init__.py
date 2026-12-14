"""MCP domain DTOs and protocol constants.

Every typed value the MCP layers exchange lives in this package:

* :mod:`.jsonrpc` — request / success / failure / error envelopes.
* :mod:`.tool`    — tool descriptors and tool-call content blocks.
* :mod:`.protocol`— wire constants (protocol version, JSON-RPC error codes).

Callers import the names they need directly from the package root::

    from src.common.api.mcp import (
        McpJsonRpcRequest,
        McpJsonRpcSuccess,
        McpToolDescriptor,
        MCP_PROTOCOL_VERSION,
    )

Internal modules retain their granular layout so a model-only test
fixture can stay focused on one file without dragging the whole
package in.
"""

from src.common.api.mcp.jsonrpc import (
    McpJsonRpcErrorBody,
    McpJsonRpcFailure,
    McpJsonRpcRequest,
    McpJsonRpcSuccess,
)
from src.common.api.mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MCP_PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
)
from src.common.api.mcp.tool import (
    McpInputSchema,
    McpTextContent,
    McpToolCallResult,
    McpToolDescriptor,
)

__all__ = [
    "JSONRPC_INTERNAL_ERROR",
    "JSONRPC_INVALID_PARAMS",
    "JSONRPC_INVALID_REQUEST",
    "JSONRPC_METHOD_NOT_FOUND",
    "JSONRPC_PARSE_ERROR",
    "MCP_PROTOCOL_VERSION",
    "McpInputSchema",
    "McpJsonRpcErrorBody",
    "McpJsonRpcFailure",
    "McpJsonRpcRequest",
    "McpJsonRpcSuccess",
    "McpTextContent",
    "McpToolCallResult",
    "McpToolDescriptor",
    "SERVER_NAME",
    "SERVER_VERSION",
]
