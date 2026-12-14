"""Streamable-HTTP / SSE transport helpers — shared by every MCP server.

Tool-agnostic: both ``mcp.alka`` (:mod:`src.api.controllers.mcp_controller`)
and ``mcp.alka-search`` (:mod:`src.api.controllers.mcp_web_search_controller`)
wrap their JSON-RPC envelopes with these same two functions. Split out
so a future third MCP server never has to duplicate SSE framing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator

from fastapi.responses import Response, StreamingResponse

from src.common.api.mcp import McpJsonRpcFailure, McpJsonRpcSuccess
from src.common.api.shared.sse_streaming_headers import sse_streaming_headers
from src.common.enums.api.media_type import MediaType
from src.services.api.mcp.session import _MCP_SESSION_HEADER
from src.utils.serialization.serializer_provider import SerializerProvider

_MCP_STREAM_HEARTBEAT_SECONDS: int = 30


def open_listen_stream() -> Response:
    """Open a long-lived SSE stream for server→client MCP notifications.

    Implements the Streamable HTTP listen stream for server messages.
    The MCP transport specification allows the server to return 405
    Method Not Allowed on the GET endpoint when it has no notifications
    to push, **but OpenCode 1.17.x treats 405 as a fatal SSE error**
    instead of falling back to POST-only. So we always answer 200 with
    ``text/event-stream`` and a held-open stream that emits only comment
    heartbeats.

    Body shape: one initial comment (``: mcp-stream-open\\n\\n``) so
    OpenCode's SSE parser sees a well-formed first event immediately,
    then a comment heartbeat every
    :data:`_MCP_STREAM_HEARTBEAT_SECONDS` seconds. No real events are
    emitted today — Alka-Homelab has no server-initiated state changes
    that need to push to the client. The stream stays open until the
    client disconnects; the ``finally`` block makes the generator
    cancellable cleanly.
    """

    async def event_stream() -> AsyncGenerator[bytes]:
        yield b": mcp-stream-open\n\n"
        try:
            while True:
                await asyncio.sleep(_MCP_STREAM_HEARTBEAT_SECONDS)
                yield b": heartbeat\n\n"
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        event_stream(),
        media_type=MediaType.TEXT_EVENT_STREAM,
        headers=sse_streaming_headers(keep_alive=True),
    )


def build_sse_response(
    envelope: McpJsonRpcSuccess | McpJsonRpcFailure,
    mcp_session_id: str | None = None,
) -> Response:
    """Wrap a JSON-RPC envelope as a single Streamable-HTTP SSE event.

    The MCP transport specification allows the server to answer
    a POST request with either ``application/json`` or
    ``text/event-stream``. OpenCode 1.17.x rejects the JSON form with
    ``"Invalid content type, expected text/event-stream"``, so the
    service always emits SSE.

    Implementation note: we MUST use :class:`StreamingResponse` (chunked
    transfer-encoding) rather than :class:`Response` with a fixed
    ``Content-Length``. The ``@modelcontextprotocol/sdk`` client used by
    OpenCode pipes the response body through ``EventSourceParserStream``
    which dispatches each event when the network stream closes. A
    Content-Length response can land in the parser in a way that
    swallows the trailing ``\\n\\n`` event-boundary marker before the
    parser flushes — surfaces in OpenCode as ``Failed to parse JSON``.
    A chunked response forces the parser to treat each chunk boundary
    as a flush point and the JSON-RPC reply arrives cleanly.

    ``mcp_session_id`` is attached as the ``Mcp-Session-Id`` HTTP header
    when present. Only the ``initialize`` response carries one (per
    spec §3.5); subsequent responses leave it unset because the client
    already holds the value and echoing it back would mislead any
    transport-level cache layer into treating different requests as
    the same.
    """
    payload = SerializerProvider.to_dict(envelope)
    body = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

    async def single_event() -> AsyncGenerator[bytes]:
        yield body

    headers = sse_streaming_headers(keep_alive=True)
    if mcp_session_id:
        headers[_MCP_SESSION_HEADER] = mcp_session_id

    return StreamingResponse(
        single_event(),
        media_type=MediaType.TEXT_EVENT_STREAM,
        headers=headers,
    )
