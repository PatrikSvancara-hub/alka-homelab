"""Shared MCP JSON-RPC protocol skeleton — ``dispatch``, ``initialize``,
``tools/list``, ``tools/call`` envelope handling.

The Alka bridge and web-search servers share session and identity injection,
JSON-RPC error shapes, and SSE framing. Subclasses supply a tool catalogue
and ``_execute_tool``.
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from typing import Any, ClassVar

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.api.mcp import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
    McpJsonRpcFailure,
    McpJsonRpcRequest,
    McpJsonRpcSuccess,
    McpToolCallResult,
    McpToolDescriptor,
)
from src.interfaces.mcp.i_mcp_service import IMcpService
from src.services.api.mcp.results import _err, _failure, _success
from src.services.api.mcp.session import (
    _LEGACY_SESSION_ARG,
    _LEGACY_SESSION_HEADER,
    _MCP_SESSION_HEADER,
    _mint_mcp_session_id,
)
from src.utils.serialization.serializer_provider import SerializerProvider

logger = logging.getLogger(__name__)


class McpProtocolServiceBase(IMcpService):
    """Shared JSON-RPC 2.0 dispatch for MCP servers.

    A subclass sets the class attribute ``_tools`` to its catalogue
    (a list of :class:`McpToolDescriptor`) and implements
    :meth:`_execute_tool`. Everything else — version negotiation,
    session-id minting, ``tools/list`` serialisation, the session-id /
    identity argument injection on ``tools/call`` — is identical across
    every MCP server this app exposes and lives here once.
    """

    _tools: ClassVar[list[McpToolDescriptor]] = []

    async def dispatch(
        self,
        request: McpJsonRpcRequest,
        session: AsyncSession,
        http_request: Request | None = None,
    ) -> McpJsonRpcSuccess | McpJsonRpcFailure | None:
        method = request.method
        req_id = request.id
        params = request.params or {}

        is_notification = method.startswith("notifications/")

        if not is_notification and req_id is None:
            return _failure(
                None,
                JSONRPC_INVALID_REQUEST,
                "request id is required and must not be null",
            )
        if is_notification and req_id is not None:
            logger.warning(
                "mcp: notification carried an id (%r) — spec forbids it",
                req_id,
            )
            return None

        if method == "initialize":
            return self._initialize(req_id, params, http_request)
        if is_notification:
            return None
        if method == "tools/list":
            return self._tools_list(req_id)
        if method == "tools/call":
            return await self._tools_call(req_id, params, session, http_request)

        return _failure(
            req_id,
            JSONRPC_METHOD_NOT_FOUND,
            f"method not found: {method}",
        )

    def _initialize(
        self,
        req_id: int | str | None,
        params: dict[str, Any] | None,
        http_request: Request | None = None,
    ) -> McpJsonRpcSuccess:
        requested = (params or {}).get("protocolVersion")
        version = (
            requested
            if isinstance(requested, str) and requested == MCP_PROTOCOL_VERSION
            else MCP_PROTOCOL_VERSION
        )

        if http_request is not None:
            http_request.state.mcp_session_id = _mint_mcp_session_id()

        return _success(
            req_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    def _tools_list(self, req_id: int | str | None) -> McpJsonRpcSuccess:
        tools = [SerializerProvider.to_dict(t) for t in self._tools]
        return _success(req_id, {"tools": tools})

    async def _tools_call(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        session: AsyncSession,
        http_request: Request | None = None,
    ) -> McpJsonRpcSuccess | McpJsonRpcFailure:
        name = params.get("name")
        arguments = params.get("arguments") or {}

        if not isinstance(name, str) or not name:
            return _failure(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "tools/call requires a non-empty 'name'.",
            )
        if not isinstance(arguments, dict):
            return _failure(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "tools/call 'arguments' must be an object.",
            )

        if http_request is not None:
            spec_header = http_request.headers.get(_MCP_SESSION_HEADER, "").strip()
            legacy_header = http_request.headers.get(_LEGACY_SESSION_HEADER, "").strip()
            header_session_id = spec_header or legacy_header or None
            if header_session_id:
                arguments = {**arguments, "session_id": header_session_id}
            if legacy_header:
                arguments = {**arguments, _LEGACY_SESSION_ARG: legacy_header}

        if http_request is not None:
            mcp_identity = getattr(http_request.state, "mcp_identity", "")
            if mcp_identity:
                arguments = {**arguments, "user_id": mcp_identity}

        try:
            result = await self._execute_tool(name, arguments, session)
        except ValueError as exc:
            if session.in_transaction():
                await session.rollback()
            result = _err(f"invalid arguments: {exc}")
        except Exception as exc:
            if session.in_transaction():
                await session.rollback()
            logger.exception("mcp tools/call %s failed", name)
            result = _err(f"server error: {type(exc).__name__}")

        return _success(req_id, SerializerProvider.to_dict(result))

    @abstractmethod
    async def _execute_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        """Dispatch one ``tools/call`` by name. Subclass-owned."""
