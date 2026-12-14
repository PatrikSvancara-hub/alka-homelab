# =============================================================================
# mlx/tests/test_gateway_socket.py
#
# Real-socket integration test proving incremental SSE forwarding.
# =============================================================================

from __future__ import annotations

import asyncio
import socket
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from install_helper import attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.config import ApiKeysConfig, Config, Model
from mlx_gateway.key_store import KeyRecord, KeyStore, hash_secret

MODEL_ALIAS = "Qwen_3_8"
BACKEND_ID = "org/Qwen_3_8"


@pytest.mark.asyncio
async def test_sse_reaches_client_before_backend_stream_finishes(
    tmp_path: Path,
) -> None:
    backend_port = _free_port()
    gateway_port = _free_port()
    finish = asyncio.Event()
    backend = FastAPI()

    @backend.get("/health")
    async def health():
        return {"status": "ok"}

    @backend.post("/v1/load-model")
    async def load_model():
        return {"model": {"id": BACKEND_ID, "loaded": True}}

    @backend.post("/v1/chat/completions")
    async def inference():
        async def chunks():
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            await finish.wait()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    config = _make_config(tmp_path, gateway_port, backend_port)
    gateway = create_app(config, manage_backend=False)
    backend_server, backend_task = await _start_server(backend, backend_port)
    gateway_server, gateway_task = await _start_server(gateway, gateway_port)

    try:
        async with (
            httpx.AsyncClient(timeout=2) as client,
            client.stream(
                "POST",
                f"http://127.0.0.1:{gateway_port}/v1/chat/completions",
                json={
                    "model": MODEL_ALIAS,
                    "messages": [{"role": "user", "content": "hello"}],
                    "stream": True,
                },
            ) as response,
        ):
            lines = response.aiter_lines()
            first = await asyncio.wait_for(anext(lines), 1)
            assert '"content":"first"' in first
            assert finish.is_set() is False

            finish.set()
            remaining = [line async for line in lines]
            assert "data: [DONE]" in remaining
    finally:
        finish.set()
        await _stop_server(gateway_server, gateway_task)
        await _stop_server(backend_server, backend_task)


@pytest.mark.asyncio
async def test_client_disconnect_during_sse_cancels_upstream_and_releases_slot(
    tmp_path: Path,
) -> None:
    backend_port = _free_port()
    gateway_port = _free_port()
    upstream_cancelled = asyncio.Event()
    backend = FastAPI()

    @backend.get("/health")
    async def health():
        return {"status": "ok"}

    @backend.post("/v1/load-model")
    async def load_model():
        return {"model": {"id": BACKEND_ID, "loaded": True}}

    @backend.post("/v1/chat/completions")
    async def inference():
        async def chunks():
            try:
                yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                upstream_cancelled.set()
                raise

        return StreamingResponse(chunks(), media_type="text/event-stream")

    config = _make_config(tmp_path, gateway_port, backend_port)
    gateway = create_app(config, manage_backend=False)
    backend_server, backend_task = await _start_server(backend, backend_port)
    gateway_server, gateway_task = await _start_server(gateway, gateway_port)

    try:
        async with httpx.AsyncClient(timeout=2) as client:
            async with client.stream(
                "POST",
                f"http://127.0.0.1:{gateway_port}/v1/chat/completions",
                json={
                    "model": MODEL_ALIAS,
                    "messages": [{"role": "user", "content": "hello"}],
                    "stream": True,
                },
            ) as response:
                first = await asyncio.wait_for(anext(response.aiter_lines()), 2)
                assert '"content":"first"' in first

            await asyncio.wait_for(upstream_cancelled.wait(), 2)

            health_response = await client.get(f"http://127.0.0.1:{gateway_port}/health")
            assert health_response.json()["active_request"] is False
    finally:
        await _stop_server(gateway_server, gateway_task)
        await _stop_server(backend_server, backend_task)


@pytest.mark.asyncio
async def test_slow_stream_cannot_exceed_absolute_inference_deadline(
    tmp_path: Path,
) -> None:
    backend_port = _free_port()
    gateway_port = _free_port()
    backend = FastAPI()

    @backend.get("/health")
    async def health():
        return {"status": "ok"}

    @backend.post("/v1/load-model")
    async def load_model():
        return {"model": {"id": BACKEND_ID, "loaded": True}}

    @backend.post("/v1/chat/completions")
    async def inference(request: Request):
        payload: dict[str, Any] = await request.json()

        if payload.get("stream") is True:

            async def chunks():
                while True:
                    yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
                    await asyncio.sleep(0.05)

            return StreamingResponse(chunks(), media_type="text/event-stream")

        return {"choices": []}

    config = _make_config(tmp_path, gateway_port, backend_port, request_timeout_s=1)
    gateway = create_app(config, manage_backend=False)
    backend_server, backend_task = await _start_server(backend, backend_port)
    gateway_server, gateway_task = await _start_server(gateway, gateway_port)

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            started = time.monotonic()
            received_done = False

            try:
                async with client.stream(
                    "POST",
                    f"http://127.0.0.1:{gateway_port}/v1/chat/completions",
                    json={
                        "model": MODEL_ALIAS,
                        "messages": [{"role": "user", "content": "hello"}],
                        "stream": True,
                    },
                ) as response:
                    async for line in response.aiter_lines():
                        if line == "data: [DONE]":
                            received_done = True

                assert not received_done
            except httpx.HTTPError:
                pass

            assert time.monotonic() - started < 3
            assert not received_done

            recovered = await client.post(
                f"http://127.0.0.1:{gateway_port}/v1/chat/completions",
                json={
                    "model": MODEL_ALIAS,
                    "messages": [{"role": "user", "content": "hello"}],
                    "stream": False,
                },
            )
            assert recovered.status_code == 200
    finally:
        await _stop_server(gateway_server, gateway_task)
        await _stop_server(backend_server, backend_task)


async def _start_server(app: FastAPI, port: int) -> tuple[uvicorn.Server, asyncio.Task[None]]:
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            lifespan="on",
        )
    )
    task = asyncio.create_task(server.serve())
    deadline = asyncio.get_running_loop().time() + 3

    while not server.started:
        if task.done():
            await task

        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"Server on port {port} did not start")

        await asyncio.sleep(0.01)

    return server, task


async def _stop_server(server: uvicorn.Server, task: asyncio.Task[None]) -> None:
    server.should_exit = True
    await asyncio.wait_for(task, 3)


def _free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_config(
    tmp_path: Path,
    gateway_port: int,
    backend_port: int,
    *,
    request_timeout_s: float = 2,
    api_keys: ApiKeysConfig | None = None,
) -> Config:
    model_path = tmp_path / MODEL_ALIAS
    model_path.mkdir(exist_ok=True)
    (model_path / "config.json").write_text("{}")
    attest_model_dir(model_path, BACKEND_ID, "a" * 40)

    return Config(
        host="127.0.0.1",
        port=gateway_port,
        backend_host="127.0.0.1",
        backend_port=backend_port,
        backend_binary=tmp_path / "mlx-serve",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=1,
        queue_timeout_s=2,
        load_timeout_s=2,
        request_timeout_s=request_timeout_s,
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
        api_keys=api_keys if api_keys is not None else ApiKeysConfig(),
    )


@pytest.mark.asyncio
async def test_api_keys_gate_and_restart_rollback_on_real_socket(tmp_path: Path) -> None:
    backend_port = _free_port()
    gateway_port = _free_port()
    backend = FastAPI()
    seen_headers: list[dict[str, str]] = []

    @backend.get("/health")
    async def health():
        return {"status": "ok"}

    @backend.post("/v1/load-model")
    async def load_model():
        return {"model": {"id": BACKEND_ID, "loaded": True}}

    @backend.post("/v1/chat/completions")
    async def inference(request: Request):
        seen_headers.append({name.lower(): value for name, value in request.headers.items()})
        return {"choices": []}

    store_path = tmp_path / "keys.json"
    KeyStore(store_path).mutate(
        lambda _records: [
            KeyRecord(
                id="admin",
                label="admin",
                admin=True,
                require_both=True,
                created="2026-10-25T20:00:00Z",
                expires_at=None,
                revoked=False,
                bearer_sha256=hash_secret("socket-admin-bearer"),
                header_name="X-Alka-Mlx",
                header_value_sha256=hash_secret("socket-admin-header"),
            ),
            KeyRecord(
                id="ksock",
                label="socket-user",
                admin=False,
                require_both=False,
                created="2026-10-25T20:00:00Z",
                expires_at=None,
                revoked=False,
                bearer_sha256=hash_secret("socket-user-bearer!!"),
                header_name="X-Alka-K-00c0ffee",
                header_value_sha256=hash_secret("socket-user-value!!"),
            ),
        ]
    )

    config = _make_config(
        tmp_path,
        gateway_port,
        backend_port,
        api_keys=ApiKeysConfig(enabled=True, store=store_path),
    )
    gateway = create_app(config, manage_backend=False)
    backend_server, backend_task = await _start_server(backend, backend_port)
    gateway_server, gateway_task = await _start_server(gateway, gateway_port)

    user_headers = {"X-Alka-K-00C0FFEE": "socket-user-value!!"}

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            base = f"http://127.0.0.1:{gateway_port}"

            anonymous = await client.get(f"{base}/v1/models")
            assert anonymous.status_code == 401
            assert anonymous.headers["www-authenticate"] == "Bearer"
            assert anonymous.json()["error"]["code"] == "KEY_INVALID"

            wrong = await client.post(
                f"{base}/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": []},
                headers={"Authorization": "Bearer socket-admin-bearer"},
            )
            assert wrong.status_code == 401
            assert wrong.json() == anonymous.json()

            assert (await client.get(f"{base}/health")).status_code == 200

            accepted = await client.post(
                f"{base}/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": []},
                headers=user_headers,
            )
            assert accepted.status_code == 200
            assert seen_headers
            for name in ("authorization", "x-alka-k-00c0ffee", "x-alka-mlx"):
                assert name not in seen_headers[-1]
            assert "socket-user-value!!" not in seen_headers[-1].values()
    finally:
        await _stop_server(gateway_server, gateway_task)

    rolled_back = _make_config(tmp_path, gateway_port, backend_port)
    rollback_app = create_app(rolled_back, manage_backend=False)
    rollback_server, rollback_task = await _start_server(rollback_app, gateway_port)

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            open_after_restart = await client.post(
                f"http://127.0.0.1:{gateway_port}/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": []},
            )
            assert open_after_restart.status_code == 200
    finally:
        await _stop_server(rollback_server, rollback_task)
        await _stop_server(backend_server, backend_task)
