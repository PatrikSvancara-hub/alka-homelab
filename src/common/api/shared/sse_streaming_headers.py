"""
SSE streaming response headers — single source of truth.

Every ``StreamingResponse(media_type=MediaType.TEXT_EVENT_STREAM, ...)``
in the codebase needs the same two anti-buffering headers
(``Cache-Control: no-cache`` and ``X-Accel-Buffering: no``); the Open
WebUI / OpenCode SSE paths also need ``Connection: keep-alive`` so
intermediate proxies do not close the long-lived stream.

Centralising the dict here closes three classes of bug at once:

1. **Drift** — a callsite forgetting one of the two anti-buffering
   headers silently breaks token-level streaming behind Caddy / nginx
   without raising at startup.
2. **Typo** — a misspelt header name ("Cache-control" vs
   "Cache-Control") is allowed by the HTTP spec but breaks grep / log
   filters and any downstream tooling that compares exact names.
3. **Inconsistency** — adding a header to the 3-header variant but
   forgetting the 2-header one (or vice versa) introduces silent
   per-route divergence that only surfaces under load.

Usage::

    return StreamingResponse(
        token_source,
        media_type=MediaType.TEXT_EVENT_STREAM,
        headers=sse_streaming_headers(),                  # FastAPI direct-model
    )

    return StreamingResponse(
        token_source,
        media_type=MediaType.TEXT_EVENT_STREAM,
        headers=sse_streaming_headers(keep_alive=True),   # OWU / OpenCode adapters
    )

``keep_alive=True`` is the right default for any path served through
the Caddy reverse-proxy / Open WebUI front-end; ``keep_alive=False``
matches the historic FastAPI direct-model surface that relies on
client-driven reconnect.
"""

from __future__ import annotations

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue


def sse_streaming_headers(*, keep_alive: bool = False) -> dict[str, str]:
    """Return the canonical SSE response-header dict.

    Args:
        keep_alive: When True, includes ``Connection: keep-alive`` so
            intermediate proxies hold the stream open. Required for the
            Open WebUI / OpenCode adapter paths that traverse Caddy /
            reverse proxies; safe to omit on the FastAPI direct-model
            surface where uvicorn handles the connection lifecycle
            directly.

    Returns:
        Fresh ``dict[str, str]`` — never share a reference between
        callsites; FastAPI is free to mutate response headers in
        place after the dict reaches Starlette.
    """
    headers: dict[str, str] = {
        HeaderType.CACHE_CONTROL: HeaderValue.NO_CACHE,
        HeaderType.X_ACCEL_BUFFERING: HeaderValue.NO,
    }
    if keep_alive:
        headers[HeaderType.CONNECTION] = HeaderValue.KEEP_ALIVE
    return headers
