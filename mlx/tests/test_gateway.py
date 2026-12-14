# =============================================================================
# mlx/tests/test_gateway.py
#
# Gateway contracts with a simulated backend; no model weights are loaded.
# =============================================================================

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from install_helper import attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.config import Config, Model, load_config


@pytest.fixture
def config(tmp_path: Path) -> Config:
    models = {}
    for alias in ("Qwen_3_8", "Qwen_3_8_Flash_Next"):
        path = tmp_path / alias
        path.mkdir()
        (path / "config.json").write_text("{}")
        attest_model_dir(path, f"org/{alias}", "a" * 40)
        models[alias] = Model(
            alias=alias,
            backend_id=f"org/{alias}",
            path=path,
            hf_id=f"org/{alias}",
            revision="a" * 40,
            context=262144,
        )
    return Config(
        host="127.0.0.1",
        port=1235,
        backend_host="127.0.0.1",
        backend_port=11234,
        backend_binary=tmp_path / "binary",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=8,
        queue_timeout_s=5,
        load_timeout_s=5,
        request_timeout_s=5,
        max_body_bytes=1024 * 1024,
        models=models,
    )


def test_config_accepts_additional_registered_model(tmp_path: Path) -> None:
    models = {}
    for alias in ("Qwen_3_8", "Qwen_3_8_Flash_Next", "general-moe"):
        model_path = tmp_path / alias
        model_path.mkdir()
        models[alias] = {
            "backend_id": f"org/{alias}",
            "path": str(model_path),
            "hf_id": f"org/{alias}",
            "revision": "a" * 40,
            "context": 131072 if alias == "general-moe" else 262144,
        }
    source = tmp_path / "mlx.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "host": "127.0.0.1",
                "port": 1235,
                "backend_host": "127.0.0.1",
                "backend_port": 11234,
                "backend_binary": str(tmp_path / "mlx-serve"),
                "model_dir": str(tmp_path),
                "backend_log": str(tmp_path / "backend.log"),
                "max_waiting": 8,
                "queue_timeout_s": 5,
                "load_timeout_s": 5,
                "request_timeout_s": 5,
                "max_body_bytes": 1024,
                "max_response_bytes": 1024 * 1024,
                "body_timeout_s": 120,
                "idle_evict_s": 28800,
                "gpu_wired_limit_mb": 118784,
                "backend_start_timeout_s": 60,
                "backend_stop_timeout_s": 15,
                "backend_kill_timeout_s": 5,
                "backend_health_timeout_s": 2,
                "backend_health_probe_interval_s": 30,
                "backend_restart_limit": 3,
                "backend_restart_window_s": 600,
                "graceful_shutdown_s": 90,
                "maintenance_stop_budget_s": 120,
                "backend_runtime": {
                    "context_size": 262144,
                    "max_concurrent": 1,
                    "max_resident_models": 1,
                    "max_resident_mem_gb": 115,
                    "kv_quant": "off",
                    "disable_decode_attn_quant": True,
                    "stall_timeout_s": 4,
                    "prefill_chunk_tokens": 4096,
                    "prefix_cache_mem_gb": 4,
                    "prefix_cache_disk_gb": 1400,
                    "log_level": "info",
                    "disable_backend_log_file": True,
                    "metrics": True,
                },
                "models": models,
            }
        )
    )

    loaded = load_config(source)

    assert set(loaded.models) == {
        "Qwen_3_8",
        "Qwen_3_8_Flash_Next",
        "general-moe",
    }
    assert loaded.models["general-moe"].context == 131072


@pytest.mark.asyncio
async def test_alias_switch_and_stream_preserves_tool_deltas(config: Config) -> None:
    calls: list[tuple[str, str | None]] = []

    class ToolStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"tool_calls":[{"id":"call_1"}]}}]}\n\n'
            yield b"data: [DONE]\n\n"

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        calls.append((request.url.path, body.get("model")))
        if request.url.path == "/v1/chat/completions":
            assert request.headers.get("authorization") is None
            assert request.headers.get("x-alka-lms") is None
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ToolStream(),
            )
        if request.url.path in ("/v1/load-model", "/v1/unload-model"):
            return httpx.Response(
                200,
                json={
                    "model": {
                        "id": body["model"],
                        "loaded": request.url.path == "/v1/load-model",
                    }
                },
            )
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
            listing = await client.get("/v1/models")
            assert [m["id"] for m in listing.json()["data"]] == [
                "Qwen_3_8",
                "Qwen_3_8_Flash_Next",
            ]
            for alias in (
                "Qwen_3_8",
                "Qwen_3_8_Flash_Next",
                "Qwen_3_8_Flash_Next",
            ):
                result = await client.post(
                    "/v1/chat/completions",
                    json={
                        "model": alias,
                        "messages": [{"role": "user", "content": "hello"}],
                        "stream": True,
                    },
                    headers={"Authorization": "Bearer hidden", "X-Alka-Mlx": "hidden"},
                )
                assert result.status_code == 200
                assert b'"tool_calls"' in result.content
        assert calls == [
            ("/v1/load-model", "org/Qwen_3_8"),
            ("/v1/chat/completions", "org/Qwen_3_8"),
            ("/v1/unload-model", "org/Qwen_3_8"),
            ("/v1/load-model", "org/Qwen_3_8_Flash_Next"),
            ("/v1/chat/completions", "org/Qwen_3_8_Flash_Next"),
            ("/v1/chat/completions", "org/Qwen_3_8_Flash_Next"),
        ]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_failed_flash_load_never_falls_back(config: Config) -> None:
    calls: list[str] = []

    def backend(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        body = json.loads(request.content) if request.method == "POST" else {}
        if request.url.path == "/v1/load-model" and body["model"] == "org/Qwen_3_8_Flash_Next":
            return httpx.Response(503, json={"error": "oom"})
        if request.url.path in ("/v1/load-model", "/v1/unload-model"):
            return httpx.Response(
                200,
                json={
                    "model": {
                        "id": body["model"],
                        "loaded": request.url.path == "/v1/load-model",
                    }
                },
            )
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
            first = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert first.status_code == 200
            failed = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8_Flash_Next", "messages": [], "stream": False},
            )
            recovered = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert failed.status_code == 503
            assert failed.json()["error"]["code"] == "MODEL_SWITCH_FAILED"
            assert recovered.status_code == 200
            assert calls == [
                "/v1/load-model",
                "/v1/chat/completions",
                "/v1/unload-model",
                "/v1/load-model",
                "/v1/load-model",
                "/v1/chat/completions",
            ]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_proxy_rewrites_only_model_and_preserves_unknown_json_semantics(
    config: Config,
) -> None:
    captured: dict[str, object] = {}

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )

        captured["payload"] = body
        return httpx.Response(200, json={"choices": []})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    payload = {
        "model": "Qwen_3_8",
        "messages": [{"role": "user", "content": "hi", "extra": 1}],
        "stream": False,
        "unknown_top": {"deep": [1, 2, {"x": True}]},
        "vendor_param": "keep",
    }
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post("/v1/chat/completions", json=payload)
            assert response.status_code == 200

        sent = captured["payload"]
        assert isinstance(sent, dict)
        assert sent["model"] == "org/Qwen_3_8"
        assert sent["messages"] == payload["messages"]
        assert sent["unknown_top"] == payload["unknown_top"]
        assert sent["vendor_param"] == "keep"
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "generation_path",
    ["/v1/images/generations", "/v1/video/generations"],
)
async def test_generation_paths_rewrite_model_and_preserve_params(
    config: Config,
    generation_path: str,
) -> None:
    captured: dict[str, object] = {}

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )

        captured["path"] = request.url.path
        captured["payload"] = body
        return httpx.Response(200, json={"data": [{"b64_json": "AA=="}]})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    payload = {
        "model": "Qwen_3_8",
        "prompt": "a red fox in the snow",
        "size": "1024x1024",
        "num_frames": 97,
        "steps": 8,
        "seed": 42,
    }
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(generation_path, json=payload)
            assert response.status_code == 200
            assert response.json() == {"data": [{"b64_json": "AA=="}]}

        assert captured["path"] == generation_path
        sent = captured["payload"]
        assert isinstance(sent, dict)
        assert sent["model"] == "org/Qwen_3_8"
        assert sent["prompt"] == payload["prompt"]
        assert sent["num_frames"] == 97
        assert sent["seed"] == 42
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_unicode_and_nested_tool_payload_survive_semantically(
    config: Config,
) -> None:
    captured: dict[str, bytes] = {}

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )

        captured["raw"] = request.content
        return httpx.Response(200, json={"choices": []})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)
    text = "ěščřžýáíé ünïcödé 日本語"
    tools = [
        {
            "type": "function",
            "function": {
                "name": "hľadaj",
                "parameters": {"properties": {"q": {"type": "string"}}},
            },
        }
    ]
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "Qwen_3_8",
                    "messages": [{"role": "user", "content": text}],
                    "tools": tools,
                    "stream": False,
                },
            )
            assert response.status_code == 200

        raw = captured["raw"].decode("utf-8")
        sent = json.loads(captured["raw"])
        assert sent["messages"][0]["content"] == text
        assert sent["tools"] == tools
        assert text in raw
        assert "\\u011b" not in raw
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_body_limit_message_uses_configured_limit(config: Config) -> None:
    limited = replace(config, max_body_bytes=1024)
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        base_url=limited.backend_url,
    )
    app = create_app(limited, client=backend_client, manage_backend=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "Qwen_3_8",
                    "messages": [{"role": "user", "content": "x" * 4096}],
                },
            )
            assert response.status_code == 413
            error = response.json()["error"]
            assert error["code"] == "BODY_TOO_LARGE"
            assert error["message"] == "Request exceeds 1024 bytes"
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


def _with_embedder(config: Config, tmp_path: Path) -> Config:
    embedder_path = tmp_path / "Qwembedder_3"
    embedder_path.mkdir(exist_ok=True)
    (embedder_path / "config.json").write_text("{}")
    attest_model_dir(embedder_path, "org/Qwembedder_3", "a" * 40)
    models = dict(config.models)
    models["Qwembedder_3"] = Model(
        alias="Qwembedder_3",
        backend_id="org/Qwembedder_3",
        path=embedder_path,
        hf_id="org/Qwembedder_3",
        revision="a" * 40,
        context=40960,
    )
    return replace(config, models=models)


@pytest.mark.asyncio
async def test_direct_embeddings_switches_to_embedder_and_preserves_response(
    config: Config,
    tmp_path: Path,
) -> None:
    config = _with_embedder(config, tmp_path)
    loads: list[str] = []
    canned = json.dumps(
        {
            "object": "list",
            "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
            "model": "org/Qwembedder_3",
        }
    ).encode()

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        path = request.url.path

        if path == "/v1/load-model":
            loads.append(str(body["model"]))
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if path == "/v1/unload-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": False}},
            )
        if path == "/v1/embeddings":
            return httpx.Response(
                200,
                content=canned,
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, json={"choices": []})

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
            chat = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert chat.status_code == 200

            embeddings = await client.post(
                "/v1/embeddings",
                json={"model": "Qwembedder_3", "input": "hi"},
            )
            assert embeddings.status_code == 200
            assert embeddings.content == canned

        assert loads == ["org/Qwen_3_8", "org/Qwembedder_3"]
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_embeddings_request_uses_public_alias_only_at_gateway_boundary(
    config: Config,
    tmp_path: Path,
) -> None:
    config = _with_embedder(config, tmp_path)
    captured: dict[str, str] = {}

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        if request.url.path == "/v1/embeddings":
            captured["sent_model"] = str(body["model"])
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"choices": []})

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
            response = await client.post(
                "/v1/embeddings",
                json={"model": "Qwembedder_3", "input": "hi"},
            )
            assert response.status_code == 200

        assert captured["sent_model"] == "org/Qwembedder_3"
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_model_listing_includes_supported_embedder(
    config: Config,
    tmp_path: Path,
) -> None:
    config = _with_embedder(config, tmp_path)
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
            response = await client.get("/v1/models")
            assert response.status_code == 200

        ids = {entry["id"] for entry in response.json()["data"]}
        assert "Qwembedder_3" in ids
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_upstream_accept_encoding_is_forced_to_identity(config: Config) -> None:
    seen: dict[str, str | None] = {}

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )

        seen["accept_encoding"] = request.headers.get("accept-encoding")
        return httpx.Response(200, json={"choices": []})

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
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
                headers={"Accept-Encoding": "gzip, br"},
            )
            assert response.status_code == 200
            assert seen["accept_encoding"] == "identity"
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_streaming_bytes_and_content_type_are_preserved(config: Config) -> None:
    raw = 'data: {"choices":[{"delta":{"content":"àäü"}}]}\n\ndata: [DONE]\n\n'.encode()

    class RawStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield raw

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
            stream=RawStream(),
        )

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
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": True},
            )
            assert response.status_code == 200
            assert response.headers["content-type"] == "text/event-stream"
            assert response.content == raw
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_non_streaming_response_at_limit_is_returned(config: Config) -> None:
    limited = replace(config, max_response_bytes=32)

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        return httpx.Response(200, content=b"x" * 32)

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=limited.backend_url,
    )
    app = create_app(limited, client=backend_client, manage_backend=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert response.status_code == 200
            assert response.content == b"x" * 32
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_non_streaming_response_over_limit_returns_502_and_releases_slot(
    config: Config,
) -> None:
    limited = replace(config, max_response_bytes=32)
    loads = 0
    chat_count = 0

    class OverStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 20
            yield b"x" * 13

    class OkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 10

    def backend(request: httpx.Request) -> httpx.Response:
        nonlocal loads, chat_count
        body = json.loads(request.content) if request.method == "POST" else {}
        if request.url.path == "/v1/load-model":
            loads += 1
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        chat_count += 1
        return httpx.Response(
            200,
            stream=OverStream() if chat_count == 1 else OkStream(),
        )

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=limited.backend_url,
    )
    app = create_app(limited, client=backend_client, manage_backend=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            oversized = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert oversized.status_code == 502
            assert oversized.json()["error"]["code"] == "BACKEND_RESPONSE_TOO_LARGE"
            assert app.state.gateway.health().active_request is False

            recovered = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": False},
            )
            assert recovered.status_code == 200
            assert loads == 1
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_stream_requested_backend_error_body_is_also_bounded(
    config: Config,
) -> None:
    limited = replace(config, max_response_bytes=32)

    class ErrStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"e" * 100

    def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        if request.url.path == "/v1/load-model":
            return httpx.Response(
                200,
                json={"model": {"id": body["model"], "loaded": True}},
            )
        return httpx.Response(500, stream=ErrStream())

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=limited.backend_url,
    )
    app = create_app(limited, client=backend_client, manage_backend=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": True},
            )
            assert response.status_code == 502
            assert response.json()["error"]["code"] == "BACKEND_RESPONSE_TOO_LARGE"
            assert app.state.gateway.health().active_request is False
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_queue_serializes_requests(config: Config) -> None:
    active = 0
    peak = 0

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        if request.url.path in ("/v1/load-model", "/v1/unload-model"):
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "model": {
                        "id": body["model"],
                        "loaded": request.url.path == "/v1/load-model",
                    }
                },
            )
        if request.url.path == "/v1/chat/completions":
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1
        return httpx.Response(200, json={"ok": True})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(replace(config, max_waiting=2), client=backend_client, manage_backend=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            results = await asyncio.gather(
                *[
                    client.post(
                        "/v1/chat/completions",
                        json={"model": "Qwen_3_8", "messages": [], "stream": False},
                    )
                    for _ in range(3)
                ]
            )
            assert all(result.status_code == 200 for result in results)
            assert peak == 1
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_model_switch_waits_for_entire_stream(config: Config) -> None:
    started = asyncio.Event()
    finish = asyncio.Event()
    calls: list[str] = []

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            await finish.wait()
            yield b"data: [DONE]\n\n"

    def backend(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
            )
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": {
                    "id": body["model"],
                    "loaded": request.url.path == "/v1/load-model",
                }
            },
        )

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
            first = asyncio.create_task(
                client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "Qwen_3_8",
                        "messages": [],
                        "stream": True,
                    },
                )
            )
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(
                client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "Qwen_3_8_Flash_Next",
                        "messages": [],
                        "stream": True,
                    },
                )
            )
            await asyncio.sleep(0.02)
            assert calls == ["/v1/load-model", "/v1/chat/completions"]
            finish.set()
            assert (await first).status_code == 200
            assert (await second).status_code == 200
            assert calls == [
                "/v1/load-model",
                "/v1/chat/completions",
                "/v1/unload-model",
                "/v1/load-model",
                "/v1/chat/completions",
            ]
    finally:
        finish.set()
        await app.state.gateway.close()
        await backend_client.aclose()
