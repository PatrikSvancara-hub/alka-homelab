"""Service contract for the MCP HTTP endpoint."""

from __future__ import annotations

from abc import ABC, abstractmethod

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.api.mcp import (
    McpJsonRpcFailure,
    McpJsonRpcRequest,
    McpJsonRpcSuccess,
)


class IMcpService(ABC):
    """Abstract contract — the only type the controller depends on.

    Concrete services keep the JSON-RPC vocabulary and Postgres
    persistence behind this interface so we can swap them out (e.g.
    add an in-memory variant for unit tests) without rewriting the
    route.
    """

    @abstractmethod
    async def dispatch(
        self,
        request: McpJsonRpcRequest,
        session: AsyncSession,
        http_request: Request | None = None,
    ) -> McpJsonRpcSuccess | McpJsonRpcFailure | None:
        """Route ``request`` to the right handler.

        ``http_request`` carries the inbound FastAPI Request so the
        service can extract the ``X-Session-Id`` header for
        session-scoped tools (project / task CRUD). It is optional so
        unit tests and alternate transports (stdio, WebSocket) can
        omit it; the production HTTP controller always supplies it.

        Returns:
            * :class:`McpJsonRpcSuccess` for any method that produced
              a regular response (including application-level error
              results inside ``tools/call``).
            * :class:`McpJsonRpcFailure` when the protocol layer
              rejects the envelope (unknown method, bad params).
            * ``None`` for JSON-RPC notifications — the controller
              translates that into HTTP 202.
        """
        ...
