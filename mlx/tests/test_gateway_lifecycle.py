# =============================================================================
# mlx/tests/test_gateway_lifecycle.py
#
# Cancellation, queue bounds and cleanup tests for the one-slot gateway.
# =============================================================================

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from install_helper import attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.config import Config, EngineConfig, Model, ModelLoadPolicy
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.models import InferenceRequest
from mlx_gateway.services.inference_slot_service import InferenceSlotService
from mlx_gateway.utils.engine_attestation import build_engine_manifest, write_engine_manifest

MODEL_ALIAS = "Qwen_3_8"
BACKEND_ID = "org/Qwen_3_8"


def make_config(tmp_path: Path) -> Config:
    model_path = tmp_path / MODEL_ALIAS
    model_path.mkdir()
    (model_path / "config.json").write_text("{}")
    attest_model_dir(model_path, BACKEND_ID, "a" * 40)

    return Config(
        host="127.0.0.1",
        port=1235,
        backend_host="127.0.0.1",
        backend_port=11234,
        backend_binary=tmp_path / "mlx-serve",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=1,
        queue_timeout_s=2,
        load_timeout_s=2,
        request_timeout_s=2,
        max_body_bytes=1024 * 1024,
        models={
            MODEL_ALIAS: Model(
                alias=MODEL_ALIAS,
                backend_id=BACKEND_ID,
                path=model_path,
                hf_id=BACKEND_ID,
                revision="a" * 40,
                context=262144,
            )
        },
    )


@pytest.mark.asyncio
async def test_queue_rejects_excess_and_removes_disconnected_waiter() -> None:
    slots = InferenceSlotService(max_waiting=1, queue_timeout_s=2)
    first = await slots.acquire(asyncio.Event())
    disconnected = asyncio.Event()
    waiting = asyncio.create_task(slots.acquire(disconnected))

    await _wait_until(lambda: slots.waiting == 1)

    with pytest.raises(GatewayError, match="All model request slots are busy") as exc:
        await slots.acquire(asyncio.Event())

    assert exc.value.code == "QUEUE_FULL"
    disconnected.set()

    with pytest.raises(GatewayError, match="disconnected") as exc:
        await waiting

    assert exc.value.status == 499
    assert slots.waiting == 0
    assert slots.active is True

    await first.close()
    assert slots.active is False


@pytest.mark.asyncio
async def test_queue_timeout_does_not_leak_the_slot() -> None:
    slots = InferenceSlotService(max_waiting=1, queue_timeout_s=0.01)
    first = await slots.acquire(asyncio.Event())

    with pytest.raises(GatewayError, match="timed out") as exc:
        await slots.acquire(asyncio.Event())

    assert exc.value.code == "QUEUE_TIMEOUT"
    assert slots.waiting == 0
    assert slots.active is True

    await first.close()
    assert slots.active is False


@pytest.mark.asyncio
async def test_disconnect_before_headers_cancels_upstream_before_releasing_slot(
    tmp_path: Path,
) -> None:
    config = make_config(tmp_path)
    inference_started = asyncio.Event()
    inference_cancelled = asyncio.Event()
    block_inference = True

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal block_inference
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )

        if request.url.path == "/v1/chat/completions" and block_inference:
            inference_started.set()

            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                inference_cancelled.set()
                raise

        return httpx.Response(200, json={"choices": []})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway
    disconnected = asyncio.Event()
    request = InferenceRequest(
        path="/v1/chat/completions",
        payload={"model": MODEL_ALIAS, "messages": [], "stream": False},
        headers={"content-type": "application/json"},
    )
    inference = asyncio.create_task(
        gateway.infer(request, disconnected, gateway.reserve_inference())
    )

    try:
        await asyncio.wait_for(inference_started.wait(), 1)
        disconnected.set()

        with pytest.raises(GatewayError, match="Client disconnected") as exc:
            await inference

        assert exc.value.status == 499
        assert inference_cancelled.is_set()
        assert gateway.health().active_request is False

        block_inference = False
        result = await gateway.infer(request, asyncio.Event(), gateway.reserve_inference())
        assert result.status_code == 200
        assert result.body is not None
        assert gateway.health().active_request is False
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_http_adapter_rejects_large_and_non_object_json(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    config = replace(config, max_body_bytes=64)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(500)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            oversized = await client.post(
                "/v1/chat/completions",
                content=b"x" * 65,
                headers={"content-type": "application/json"},
            )
            array_body = await client.post(
                "/v1/chat/completions",
                json=[],
            )

        assert oversized.status_code == 413
        assert oversized.json()["error"]["code"] == "BODY_TOO_LARGE"
        assert array_body.status_code == 400
        assert array_body.json()["error"]["code"] == "BAD_JSON"
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_stream_transport_error_invalidates_residency_and_reloads(
    tmp_path: Path,
) -> None:
    config = make_config(tmp_path)
    loads: list[str] = []

    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            raise httpx.ReadError("backend stream broke")

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            loads.append(str(body["model"]))
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            if body.get("stream") is True:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=BrokenStream(),
                )
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            with pytest.raises(httpx.HTTPError):
                await client.post(
                    "/v1/chat/completions",
                    json={"model": MODEL_ALIAS, "messages": [], "stream": True},
                )
            assert loads == [BACKEND_ID]

            recovered = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert recovered.status_code == 200
            assert loads == [BACKEND_ID, BACKEND_ID]
            assert app.state.gateway.health().active_request is False
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_client_disconnect_mid_stream_keeps_model_loaded(
    tmp_path: Path,
) -> None:
    config = make_config(tmp_path)
    loads: list[str] = []

    class OneChunkThenHang(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            await asyncio.Event().wait()

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            loads.append(str(body["model"]))
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            if body.get("stream") is True:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=OneChunkThenHang(),
                )
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway
    streaming = InferenceRequest(
        path="/v1/chat/completions",
        payload={"model": MODEL_ALIAS, "messages": [], "stream": True},
        headers={"content-type": "application/json"},
    )

    try:
        first = await gateway.infer(streaming, asyncio.Event(), gateway.reserve_inference())
        assert first.chunks is not None

        await anext(first.chunks)
        # The client abandons the stream mid-generation (GeneratorExit).
        await first.chunks.aclose()

        assert loads == [BACKEND_ID]
        assert gateway.health().loaded_model == MODEL_ALIAS

        buffered = InferenceRequest(
            path="/v1/chat/completions",
            payload={"model": MODEL_ALIAS, "messages": [], "stream": False},
            headers={"content-type": "application/json"},
        )
        recovered = await gateway.infer(buffered, asyncio.Event(), gateway.reserve_inference())
        assert recovered.status_code == 200
        assert loads == [BACKEND_ID]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_stream_absolute_deadline_releases_slot(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), request_timeout_s=0.3)
    state = {"stream_forever": True, "loads": 0}

    class EndlessStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            await asyncio.Event().wait()

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            state["loads"] += 1
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            if body.get("stream") is True and state["stream_forever"]:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=EndlessStream(),
                )
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            started = time.monotonic()
            with pytest.raises((TimeoutError, httpx.HTTPError)):
                await client.post(
                    "/v1/chat/completions",
                    json={"model": MODEL_ALIAS, "messages": [], "stream": True},
                )
            assert time.monotonic() - started < 2
            assert app.state.gateway.health().active_request is False

            state["stream_forever"] = False
            recovered = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert recovered.status_code == 200
            assert state["loads"] == 2
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_non_streaming_headers_and_body_share_one_deadline(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), request_timeout_s=0.3)

    class HangingBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.Event().wait()
            yield b""

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(200, stream=HangingBody())
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            started = time.monotonic()
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            elapsed = time.monotonic() - started

            assert response.status_code == 504
            assert response.json()["error"]["code"] == "BACKEND_TIMEOUT"
            assert elapsed < 0.5
            assert app.state.gateway.health().active_request is False
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_stream_cleanup_finishes_before_next_lease(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    events: list[str] = []
    break_a = asyncio.Event()

    class BreaksAfterFirst(httpx.AsyncByteStream):
        async def __aiter__(self):
            try:
                yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                await break_a.wait()
                raise httpx.ReadError("backend stream broke")
            finally:
                events.append("a_closed")

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            events.append("load")
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            if body.get("stream") is True:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=BreaksAfterFirst(),
                )
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=5,
        ) as client:

            async def run_first() -> None:
                try:
                    async with client.stream(
                        "POST",
                        "/v1/chat/completions",
                        json={"model": MODEL_ALIAS, "messages": [], "stream": True},
                    ) as response:
                        async for _ in response.aiter_lines():
                            pass
                except httpx.HTTPError:
                    pass

            first = asyncio.create_task(run_first())
            await _wait_until(lambda: events == ["load"])

            second = asyncio.create_task(
                client.post(
                    "/v1/chat/completions",
                    json={"model": MODEL_ALIAS, "messages": [], "stream": False},
                )
            )
            await _wait_until(lambda: gateway.health().waiting_requests == 1)
            break_a.set()

            await first
            second_response = await second
            assert second_response.status_code == 200
            assert events == ["load", "a_closed", "load"]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_streaming_response_bytes_remain_exact(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    raw = (
        'data: {"choices":[{"delta":{"content":"ěščřžýáíé 日本語"}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1"}]}}]}\n\n'
        "data: [DONE]\n\n"
    ).encode()

    class ExactStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for start in range(0, len(raw), 7):
                yield raw[start : start + 7]

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ExactStream(),
        )

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=5,
        ) as client:
            received = bytearray()

            async with client.stream(
                "POST",
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": True},
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"] == "text/event-stream"

                async for chunk in response.aiter_raw():
                    received.extend(chunk)

        assert bytes(received) == raw
    finally:
        await gateway.close()
        await backend_client.aclose()


def _management_backend(events: list[str], *, unload_status: int = 200):
    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        path = request.url.path

        if path == "/v1/load-model":
            events.append("load")
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if path == "/v1/unload-model":
            events.append("unload")

            if unload_status != 200:
                return httpx.Response(unload_status, json={"error": "unload failed"})

            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": False}},
            )
        if path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    return backend


@pytest.mark.asyncio
async def test_idle_evict_unloads_confirmed_model_and_updates_health(
    tmp_path: Path,
) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=0.05)
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 200
            assert gateway.health().loaded_model == MODEL_ALIAS

            await _wait_until(
                lambda: gateway.health().loaded_model is None,
                timeout_s=2,
            )
            assert events == ["load", "unload"]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_idle_evict_disabled_keeps_model_loaded(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=None)
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 200
            assert gateway.health().loaded_model == MODEL_ALIAS

            await asyncio.sleep(0.2)
            assert gateway.health().loaded_model == MODEL_ALIAS
            assert events == ["load"]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_new_inference_cancels_pending_idle_evict(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=0.3)
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            for _ in range(2):
                response = await client.post(
                    "/v1/chat/completions",
                    json={"model": MODEL_ALIAS, "messages": [], "stream": False},
                )
                assert response.status_code == 200

            assert gateway.health().loaded_model == MODEL_ALIAS

            await _wait_until(
                lambda: gateway.health().loaded_model is None,
                timeout_s=2,
            )
            assert events == ["load", "unload"]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_idle_evict_waits_for_active_stream(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=0.05)
    events: list[str] = []
    unload_started = asyncio.Event()
    release_unload = asyncio.Event()

    async def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        path = request.url.path

        if path == "/v1/load-model":
            events.append("load")
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if path == "/v1/unload-model":
            events.append("unload")
            unload_started.set()
            await asyncio.wait_for(release_unload.wait(), 2)
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": False}},
            )
        if path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=5,
        ) as client:
            first = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert first.status_code == 200

            await asyncio.wait_for(unload_started.wait(), 2)

            second = asyncio.create_task(
                client.post(
                    "/v1/chat/completions",
                    json={"model": MODEL_ALIAS, "messages": [], "stream": False},
                )
            )
            await _wait_until(lambda: gateway.health().waiting_requests == 1)
            release_unload.set()

            second_response = await second
            assert second_response.status_code == 200
            assert events == ["load", "unload", "load"]
    finally:
        release_unload.set()
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_idle_unload_failure_marks_residency_unknown(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=0.05)
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events, unload_status=500)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            first = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert first.status_code == 200

            await _wait_until(
                lambda: gateway.health().loaded_model is None,
                timeout_s=2,
            )

            recovered = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert recovered.status_code == 200
            assert events == ["load", "unload", "load"]
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_admission_rejects_excess_request_before_body_is_read(
    tmp_path: Path,
) -> None:
    config = replace(make_config(tmp_path), max_waiting=1)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        first = gateway.reserve_inference()
        second = gateway.reserve_inference()

        with pytest.raises(GatewayError) as exc:
            gateway.reserve_inference()

        assert exc.value.code == "QUEUE_FULL"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            rejected = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert rejected.status_code == 503
            assert rejected.json()["error"]["code"] == "QUEUE_FULL"

        await first.close()
        await second.close()
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_body_parse_failure_releases_admission(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), max_waiting=1)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            failed = await client.post("/v1/chat/completions", json=[])
            assert failed.status_code == 400

        first = gateway.reserve_inference()
        second = gateway.reserve_inference()
        await first.close()
        await second.close()
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_body_timeout_releases_admission() -> None:
    from mlx_gateway.utils.http_protocol import parse_inference_request

    async def slow_receive() -> dict[str, object]:
        await asyncio.sleep(5)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    request = _asgi_request(slow_receive)

    with pytest.raises(GatewayError) as exc:
        await parse_inference_request(request, max_body_bytes=1024, body_timeout_s=0.1)

    assert exc.value.status == 408
    assert exc.value.code == "REQUEST_BODY_TIMEOUT"


@pytest.mark.asyncio
async def test_body_disconnect_releases_admission() -> None:
    from mlx_gateway.utils.http_protocol import parse_inference_request

    async def disconnect_receive() -> dict[str, str]:
        return {"type": "http.disconnect"}

    request = _asgi_request(disconnect_receive)

    with pytest.raises(GatewayError) as exc:
        await parse_inference_request(request, max_body_bytes=1024, body_timeout_s=2)

    assert exc.value.status == 499
    assert exc.value.code == "CLIENT_DISCONNECTED"


def _asgi_request(receive):
    from fastapi import Request

    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "path": "/v1/chat/completions",
            "raw_path": b"/v1/chat/completions",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1234),
            "server": ("127.0.0.1", 1235),
            "scheme": "http",
        },
        receive=receive,
    )


@pytest.mark.asyncio
async def test_admission_capacity_is_active_plus_max_waiting(
    tmp_path: Path,
) -> None:
    config = replace(make_config(tmp_path), max_waiting=1)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    try:
        first = gateway.reserve_inference()
        second = gateway.reserve_inference()

        with pytest.raises(GatewayError):
            gateway.reserve_inference()

        await first.close()
        third = gateway.reserve_inference()

        await second.close()
        await third.close()

        reopened = gateway.reserve_inference()
        await reopened.close()
    finally:
        await gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_queue_is_fifo_after_body_admission(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), max_waiting=2)
    order: list[str] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/chat/completions":
            order.append(str(body["messages"][0]["content"]))
            await asyncio.sleep(0.05)
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=10,
        ) as client:
            results = await asyncio.gather(
                *[
                    client.post(
                        "/v1/chat/completions",
                        json={
                            "model": MODEL_ALIAS,
                            "messages": [{"role": "user", "content": str(index)}],
                            "stream": False,
                        },
                    )
                    for index in range(3)
                ]
            )
            assert all(result.status_code == 200 for result in results)

        assert order == ["0", "1", "2"]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_consume_admission_capacity() -> None:
    slots = InferenceSlotService(max_waiting=1, queue_timeout_s=2)
    held = await slots.acquire(asyncio.Event())
    admission = slots.reserve()
    disconnected = asyncio.Event()
    disconnected.set()

    with pytest.raises(GatewayError) as exc:
        await admission.acquire(disconnected)

    assert exc.value.code == "CLIENT_DISCONNECTED"

    replacement = slots.reserve()
    await replacement.close()
    await held.close()


@pytest.mark.asyncio
async def test_health_remains_http_200_when_backend_is_stopped(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            health = await client.get("/health")

            assert health.status_code == 200
            body = health.json()
            assert body["backend_state"] == "stopped"
            assert body["loaded_model"] is None
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_gateway_close_cancels_idle_task(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), idle_evict_s=60)
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    gateway = app.state.gateway

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://gateway",
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": MODEL_ALIAS, "messages": [], "stream": False},
        )
        assert response.status_code == 200

    started = time.monotonic()
    await gateway.close()
    assert time.monotonic() - started < 1
    assert events == ["load"]
    await backend_client.aclose()


@pytest.mark.asyncio
async def test_gateway_close_closes_owned_client_when_backend_close_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = make_config(tmp_path)
    app = create_app(config, manage_backend=False)
    gateway = app.state.gateway

    closed = {"client": False}
    real_aclose = gateway._client.aclose

    async def spy_aclose() -> None:
        closed["client"] = True
        await real_aclose()

    async def failing_backend_close() -> None:
        raise RuntimeError("backend close failed")

    monkeypatch.setattr(gateway._client, "aclose", spy_aclose)
    monkeypatch.setattr(gateway._backend, "close", failing_backend_close)

    with pytest.raises(RuntimeError, match="backend close failed"):
        await gateway.close()

    assert closed["client"] is True
    assert gateway._client.is_closed is True


@pytest.mark.asyncio
async def test_gateway_close_does_not_close_injected_client(
    tmp_path: Path,
) -> None:
    config = make_config(tmp_path)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    await app.state.gateway.close()

    assert backend_client.is_closed is False
    await backend_client.aclose()


@pytest.mark.asyncio
async def test_gateway_close_is_idempotent(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    app = create_app(config, manage_backend=False)
    gateway = app.state.gateway

    await gateway.close()
    await gateway.close()


def _write_engine_manifest(tmp_path: Path, capabilities: list[str]) -> Path:
    binary = tmp_path / "mlx-serve"

    if not binary.exists():
        binary.write_text("#!/bin/sh\n")

    return write_engine_manifest(
        tmp_path / ".mlx-gateway-engine.json",
        build_engine_manifest(binary, capabilities=capabilities),
    )


@pytest.mark.asyncio
async def test_model_requiring_unattested_capability_fails_closed_without_load(
    tmp_path: Path,
) -> None:
    manifest_path = _write_engine_manifest(tmp_path, [])
    base = make_config(tmp_path)
    model = replace(
        base.models[MODEL_ALIAS],
        load_policy=ModelLoadPolicy(embedded_ple="required"),
    )
    config = replace(
        base,
        engine=EngineConfig(manifest=manifest_path),
        models={MODEL_ALIAS: model},
    )
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "ENGINE_CAPABILITY_UNSUPPORTED"

        assert events == []
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_model_capability_attested_by_engine_allows_load(tmp_path: Path) -> None:
    manifest_path = _write_engine_manifest(tmp_path, ["embedded_safetensors_ple"])
    base = make_config(tmp_path)
    model = replace(
        base.models[MODEL_ALIAS],
        load_policy=ModelLoadPolicy(embedded_ple="required"),
    )
    config = replace(
        base,
        engine=EngineConfig(manifest=manifest_path),
        models={MODEL_ALIAS: model},
    )
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 200

        assert events == ["load"]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_legacy_engine_with_empty_capabilities_serves_default_model(
    tmp_path: Path,
) -> None:
    manifest_path = _write_engine_manifest(tmp_path, [])
    base = make_config(tmp_path)
    config = replace(base, engine=EngineConfig(manifest=manifest_path))
    events: list[str] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_management_backend(events)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 200

        assert events == ["load"]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


async def _wait_until(predicate, timeout_s: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s

    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError("Condition was not reached")

        await asyncio.sleep(0.005)
