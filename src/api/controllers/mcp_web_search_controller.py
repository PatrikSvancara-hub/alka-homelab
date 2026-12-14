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
from src.services.api.dependencies import get_mcp_web_search_service
from src.services.api.mcp.transport import (
    build_sse_response,
    open_listen_stream,
)

router = APIRouter()


@router.post(
    "/mcp/search",
    response_model=McpJsonRpcSuccess | McpJsonRpcFailure,
)
async def mcp_search_endpoint(
    request: McpJsonRpcRequest,
    http_request: Request,
    service: IMcpService = Depends(get_mcp_web_search_service),
    session: AsyncSession = Depends(get_db),
    identity: str = Depends(require_api_key),
) -> Response:
    """Dispatch one JSON-RPC envelope to the web-search-only service.

    Same envelope handling as ``mcp_controller.mcp_endpoint`` — see
    that docstring for the notification / SSE / session-id details,
    all of which are shared via :class:`McpProtocolServiceBase`.
    """
    http_request.state.mcp_identity = identity
    result = await service.dispatch(request, session, http_request)

    if result is None:
        return Response(status_code=status.HTTP_202_ACCEPTED)

    mcp_session_id = getattr(http_request.state, "mcp_session_id", None)
    return build_sse_response(result, mcp_session_id=mcp_session_id)


@router.get("/mcp/search")
async def mcp_search_listen(
    _token: str = Depends(require_api_key),
) -> Response:
    """Open the server→client SSE notification stream — MCP spec §3.2.

    Same behaviour as ``mcp_controller.mcp_listen`` — shared
    implementation in :func:`open_listen_stream`.
    """
    return open_listen_stream()
