"""Shared MCP protocol constants.

Single source of truth for the wire-level values every MCP layer must
agree on. Bumping the protocol version or renaming the server requires
editing exactly one file; the service, controller, and tests all
import the constants from here.
"""

from __future__ import annotations

from typing import Final

MCP_PROTOCOL_VERSION: Final[str] = "2025-06-18"

SERVER_NAME: Final[str] = "alka-homelab-mcp"
SERVER_VERSION: Final[str] = "0.1.0"

JSONRPC_PARSE_ERROR: Final[int] = -32700
JSONRPC_INVALID_REQUEST: Final[int] = -32600
JSONRPC_METHOD_NOT_FOUND: Final[int] = -32601
JSONRPC_INVALID_PARAMS: Final[int] = -32602
JSONRPC_INTERNAL_ERROR: Final[int] = -32603
