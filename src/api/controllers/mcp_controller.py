"""HTTP surface for the ``mcp.alka`` server — OWU bridge + session tasks.

Thin route under ``/api/v1/mcp`` that delegates every JSON-RPC method
to :class:`IMcpService`. Per the templates rule the controller carries
no business logic and no wire-format handling — its only branches are
the notification → HTTP 202 short-circuit and the call to the
shared :func:`build_sse_response`.

The MCP transport contract (auth gate, SSE envelope) lives in
:mod:`src.services.api.mcp.transport`; the JSON-RPC dispatch skeleton
lives in :mod:`src.services.api.mcp.protocol_base`; tool logic lives in
:mod:`src.services.api.mcp_service`. Swapping the HTTP route for
stdio / WebSocket transports later requires no churn here.

Web search (``web_search``) uses its own MCP server — see
:mod:`src.api.controllers.mcp_web_search_controller`, mounted at
``/api/v1/mcp/search``. This route serves the OWU bridge and
project/task tools. Both servers share the
same Bearer + ``X-Homelab`` gate — only the URL differs.

See ``documentations/MCP.md`` for the ``alka`` client configuration.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import status

from src.common.api.mcp import (
    McpJsonRpcFailure,
    McpJsonRpcRequest,
    McpJsonRpcSuccess,
)
from src.db.session import get_db
from src.interfaces.mcp.i_mcp_service import IMcpService
from src.services.api.api_key_auth import require_api_key
from src.services.api.dependencies import get_mcp_service
from src.services.api.mcp.transport import (
    build_sse_response,
    open_listen_stream,
)

router = APIRouter()


@router.post(
    "/mcp",
    response_model=McpJsonRpcSuccess | McpJsonRpcFailure,
)
async def mcp_endpoint(
    request: McpJsonRpcRequest,
    http_request: Request,
    service: IMcpService = Depends(get_mcp_service),
    session: AsyncSession = Depends(get_db),
    identity: str = Depends(require_api_key),
) -> Response:
    """Dispatch one JSON-RPC envelope to :class:`IMcpService`.

    * **Notification** (no ``id``) → HTTP 202 Accepted, no body.
    * **Regular request** → SSE response built by the service via
      :func:`build_sse_response`.

    The raw FastAPI ``Request`` is forwarded so the service can pull
    the per-session identifier the MCP client carries. Three sources,
    in priority order: the MCP-spec ``Mcp-Session-Id`` header
    (round-tripped from this server's ``initialize`` response per
    MCP §3.5), the legacy ``X-Session-Id`` custom header (curl / n8n
    / pre-spec scripts), and ``arguments['session_id']`` (functional
    tests bypassing the SDK). Tool input schemas no longer advertise
    ``session_id`` so the model cannot fabricate or omit one — see
    ``_tools_call`` in the service module.

    On ``initialize`` the service stashes a freshly minted
    ``Mcp-Session-Id`` on ``request.state``; we lift it back out here
    so ``build_sse_response`` can attach it as an HTTP header — that
    response header is exactly what the SDK echoes on subsequent
    requests, closing the round-trip.
    """
    http_request.state.mcp_identity = identity
    result = await service.dispatch(request, session, http_request)

    if result is None:
        return Response(status_code=status.HTTP_202_ACCEPTED)

    mcp_session_id = getattr(http_request.state, "mcp_session_id", None)
    return build_sse_response(result, mcp_session_id=mcp_session_id)


@router.get("/mcp")
async def mcp_listen(
    _token: str = Depends(require_api_key),
) -> Response:
    """Open the server→client SSE notification stream — MCP spec §3.2.

    OpenCode 1.17.x calls this route at session start to listen for
    server-initiated notifications. The actual stream behaviour
    (200 ``text/event-stream`` with heartbeat-only body) is owned by
    :func:`open_listen_stream` in the service module so the transport
    contract stays in one place.
    """
    return open_listen_stream()
