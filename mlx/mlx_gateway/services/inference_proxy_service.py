# =============================================================================
# mlx/mlx_gateway/services/inference_proxy_service.py
#
# Transparent HTTP and SSE transfer to the native mlx-serve backend.
# =============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx

from ..config import Config, Model
from ..exceptions import GatewayError
from ..interfaces.i_inference_proxy_service import IInferenceProxyService
from ..interfaces.i_inference_slot_service import IInferenceLease
from ..models import InferenceRequest, InferenceResult
from ..utils.async_control import wait_for_operation
from ..utils.http_protocol import filter_response_headers

log = logging.getLogger("mlx.gateway.proxy")


class InferenceProxyService(IInferenceProxyService):
    """
    Forward one request and own its upstream response until cleanup.

    Requests are semantically transparent: the whole JSON body is preserved
    except that the top-level ``model`` is rewritten from the public alias to
    the backend model id, serialized compactly as UTF-8 with ``ensure_ascii``
    disabled. Unknown members and nested values are never dropped or reordered
    into a schema. Streaming responses are byte-transparent — SSE chunks are
    forwarded exactly, never parsed or mutated. The service never retries an
    inference POST. One absolute deadline bounds headers, buffered body reads
    and every streamed iteration including downstream backpressure. A lease
    moves into the returned streaming result only after headers arrive
    successfully. A client disconnect or shutdown never recycles the backend —
    the resident model stays loaded; only a genuine backend transport failure
    (stall deadline or read error) marks residency uncertain for the next call.
    """

    def __init__(self, config: Config, client: httpx.AsyncClient) -> None:
        self._config = config
        self._client = client

    async def infer(
        self,
        request: InferenceRequest,
        target: Model,
        lease: IInferenceLease,
        disconnected: asyncio.Event,
        *,
        request_id: str,
        started: float,
        queue_wait_s: float,
        deadline: float,
        on_transport_uncertain: Callable[[], None],
        on_inference_complete: Callable[[], Awaitable[None]],
    ) -> InferenceResult:
        response: httpx.Response | None = None
        ownership_transferred = False

        try:
            # Shallow top-level copy so rewriting the public alias to the backend
            # id never mutates the payload that still carries the alias used for
            # logging and residency coordination. Unknown members and every
            # nested value are forwarded untouched.
            payload = dict(request.payload)
            payload["model"] = target.backend_id
            body = json.dumps(
                payload,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
            upstream_request = self._client.build_request(
                "POST",
                request.path,
                content=body,
                headers=request.headers,
            )
            response = await wait_for_operation(
                self._client.send(upstream_request, stream=True),
                disconnected,
                timeout_s=self._remaining_before(deadline),
            )

            if disconnected.is_set():
                raise GatewayError(
                    499,
                    "CLIENT_DISCONNECTED",
                    "Client disconnected",
                )

            log.info(
                "inference_headers request_id=%s alias=%s status=%d "
                "queue_wait_s=%.3f time_to_headers_s=%.2f",
                request_id,
                request.alias,
                response.status_code,
                queue_wait_s,
                time.monotonic() - started,
            )
            result = await self._create_result(
                response,
                lease,
                streams=request.streams,
                disconnected=disconnected,
                request_id=request_id,
                alias=request.alias,
                started=started,
                deadline=deadline,
                on_transport_uncertain=on_transport_uncertain,
                on_inference_complete=on_inference_complete,
            )
            ownership_transferred = True
            response = None

            return result
        finally:
            if response is not None:
                await response.aclose()

            if not ownership_transferred:
                await lease.close()

    async def _create_result(
        self,
        response: httpx.Response,
        lease: IInferenceLease,
        *,
        streams: bool,
        disconnected: asyncio.Event,
        request_id: str,
        alias: str,
        started: float,
        deadline: float,
        on_transport_uncertain: Callable[[], None],
        on_inference_complete: Callable[[], Awaitable[None]],
    ) -> InferenceResult:
        headers = filter_response_headers(response.headers)

        async def close() -> None:
            try:
                await response.aclose()
            finally:
                await lease.close()
                log.info(
                    "inference_complete request_id=%s alias=%s status=%d elapsed_s=%.2f",
                    request_id,
                    alias,
                    response.status_code,
                    time.monotonic() - started,
                )

        if not response.is_success or not streams:
            body = await self._read_bounded(response, disconnected, deadline)
            await close()
            await on_inference_complete()

            return InferenceResult(
                status_code=response.status_code,
                headers=headers,
                body=body,
                chunks=None,
                close_callback=_no_op,
                _closed=True,
            )

        async def chunks() -> AsyncIterator[bytes]:
            clean = False

            try:
                async with asyncio.timeout_at(deadline):
                    async for value in response.aiter_raw():
                        if value:
                            yield value

                clean = True
            except (asyncio.CancelledError, GeneratorExit) as exc:
                # The client left or the server is shutting down. The upstream
                # transport is not in doubt, so the resident model must survive
                # and stay loaded for the next request; never recycle the backend
                # on account of client behaviour.
                log.info(
                    "stream_interrupted request_id=%s alias=%s error=%s "
                    "recycle=false elapsed_s=%.2f",
                    request_id,
                    alias,
                    type(exc).__name__,
                    time.monotonic() - started,
                )
                raise
            except (TimeoutError, httpx.HTTPError) as exc:
                # A genuine backend transport failure (stall deadline or read
                # error): the backend state is uncertain, so recycle it next.
                on_transport_uncertain()
                log.info(
                    "stream_interrupted request_id=%s alias=%s error=%s "
                    "recycle=true elapsed_s=%.2f",
                    request_id,
                    alias,
                    type(exc).__name__,
                    time.monotonic() - started,
                )
                raise
            finally:
                await close()

                if clean:
                    await on_inference_complete()

        return InferenceResult(
            status_code=response.status_code,
            headers=headers,
            body=None,
            chunks=chunks(),
            close_callback=close,
        )

    async def _read_bounded(
        self,
        response: httpx.Response,
        disconnected: asyncio.Event,
        deadline: float,
    ) -> bytes:
        limit = self._config.max_response_bytes

        if response.is_stream_consumed:
            body = await response.aread()

            if len(body) > limit:
                raise GatewayError(
                    502,
                    "BACKEND_RESPONSE_TOO_LARGE",
                    f"Backend response exceeds {limit} bytes",
                )

            return body

        accumulated = bytearray()

        async def accumulate() -> None:
            async for chunk in response.aiter_raw():
                accumulated.extend(chunk)

                if len(accumulated) > limit:
                    raise GatewayError(
                        502,
                        "BACKEND_RESPONSE_TOO_LARGE",
                        f"Backend response exceeds {limit} bytes",
                    )

        await wait_for_operation(
            accumulate(),
            disconnected,
            timeout_s=self._remaining_before(deadline),
        )
        return bytes(accumulated)

    @staticmethod
    def _remaining_before(deadline: float) -> float:
        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise GatewayError(
                504,
                "BACKEND_TIMEOUT",
                "Backend did not respond in time",
            )

        return remaining


async def _no_op() -> None:
    """Provide an idempotent cleanup callback for buffered responses."""
