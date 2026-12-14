# =============================================================================
# mlx/mlx_gateway/utils/http_protocol.py
#
# Stateless OpenAI HTTP helpers: bounded JSON body reads (the configured byte
# limit is reported verbatim in BODY_TOO_LARGE) and safe proxy header filtering.
# =============================================================================

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Collection, Mapping

from fastapi import Request
from starlette.requests import ClientDisconnect

from ..exceptions import GatewayError
from ..models import InferenceRequest

INFERENCE_PATHS = frozenset(
    {
        "/v1/chat/completions",
        "/v1/completions",
        "/v1/embeddings",
        "/v1/responses",
        "/v1/images/generations",
        "/v1/video/generations",
    }
)
HOP_HEADERS = frozenset(
    {
        "authorization",
        "connection",
        "content-length",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "x-alka-mlx",
    }
)
RESPONSE_HEADERS = frozenset({"content-type", "cache-control", "x-request-id"})

# Canonical shapes of generated per-user credential header names: the current
# unbranded ``X-K-<8hex>`` and the legacy ``X-Alka-K-<8hex>`` (records issued
# before the rebrand keep their stored names). Stripped at the backend
# boundary unconditionally — even when the API-key gate is disabled — so a
# generated credential can never be forwarded or logged by the backend
# regardless of authentication state.
GENERATED_NAME_PATTERN = re.compile(r"^x-(?:alka-)?k-[0-9a-f]{8}$")


async def parse_inference_request(
    request: Request,
    *,
    max_body_bytes: int,
    body_timeout_s: float,
) -> InferenceRequest:
    """Read one bounded JSON body and retain only safe upstream headers."""

    if request.url.path not in INFERENCE_PATHS:
        raise GatewayError(404, "PATH_UNKNOWN", "Unsupported inference endpoint")

    body = bytearray()

    try:
        async with asyncio.timeout(body_timeout_s):
            async for chunk in request.stream():
                if len(body) + len(chunk) > max_body_bytes:
                    raise GatewayError(
                        413,
                        "BODY_TOO_LARGE",
                        f"Request exceeds {max_body_bytes} bytes",
                    )

                body.extend(chunk)
    except TimeoutError as exc:
        raise GatewayError(
            408,
            "REQUEST_BODY_TIMEOUT",
            "Request body upload timed out",
        ) from exc
    except ClientDisconnect as exc:
        raise GatewayError(
            499,
            "CLIENT_DISCONNECTED",
            "Client disconnected during upload",
        ) from exc

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise GatewayError(400, "BAD_JSON", "Request body must be JSON") from exc

    if not isinstance(payload, dict):
        raise GatewayError(400, "BAD_JSON", "Request body must be a JSON object")

    return InferenceRequest(
        path=request.url.path,
        payload=payload,
        headers=filter_request_headers(
            request.headers,
            extra_strip=getattr(request.state, "auth_strip_header_names", ()),
        ),
    )


def filter_request_headers(
    headers: Mapping[str, str],
    *,
    extra_strip: Collection[str] = (),
) -> dict[str, str]:
    """Remove credentials, proxy metadata and hop-by-hop headers.

    ``extra_strip`` carries the request-local names that held the admission
    credential (generated ``X-K-*``/legacy ``X-Alka-K-*`` headers are not
    known statically), so the authenticating identity never crosses the
    backend boundary.
    """

    blocked = {name.lower() for name in extra_strip} | HOP_HEADERS
    filtered = {
        key: value
        for key, value in headers.items()
        if key.lower() not in blocked
        and GENERATED_NAME_PATTERN.fullmatch(key.lower()) is None
        and key.lower() != "accept-encoding"
        and not key.lower().startswith("cf-")
    }
    filtered["content-type"] = "application/json"
    filtered["accept-encoding"] = "identity"

    return filtered


def filter_response_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Forward only response metadata needed by OpenAI-compatible clients."""

    return {key: value for key, value in headers.items() if key.lower() in RESPONSE_HEADERS}


async def monitor_disconnect(request: Request, disconnected: asyncio.Event) -> None:
    """Wait for the ASGI disconnect event without periodic polling."""

    while not disconnected.is_set():
        message = await request.receive()

        if message["type"] == "http.disconnect":
            disconnected.set()
            return
