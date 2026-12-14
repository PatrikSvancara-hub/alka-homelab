# =============================================================================
# mlx/tests/test_backend_process_service.py
#
# Real-subprocess lifecycle tests against the standard-library fake mlx-serve:
# exact argv, TERM/KILL escalation, cancellation-safe reaping, port conflict,
# restart limiting and startup timeout.
# =============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any, BinaryIO

import httpx
import pytest
from install_helper import attest_engine, attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.capabilities import CAP_EMBEDDED_PLE
from mlx_gateway.config import (
    Config,
    EngineConfig,
    Model,
    ModelLoadPolicy,
    build_backend_argv,
    build_backend_env,
)
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.models import BackendState
from mlx_gateway.services.backend_process_service import BackendProcessService

FAKE_BINARY = Path(__file__).resolve().parent / "fixtures" / "fake_mlx_serve.py"
MODEL_ALIAS = "Qwen_3_8"
BACKEND_ID = "org/Qwen_3_8"


def make_config(
    tmp_path: Path,
    backend_port: int,
    *,
    backend_start_timeout_s: float = 5,
    backend_stop_timeout_s: float = 5,
    backend_kill_timeout_s: float = 2,
    backend_restart_limit: int = 3,
    backend_restart_window_s: float = 600,
) -> Config:
    model_path = tmp_path / MODEL_ALIAS
    model_path.mkdir(exist_ok=True)
    (model_path / "config.json").write_text("{}")
    attest_model_dir(model_path, BACKEND_ID, "a" * 40)

    engine_manifest = tmp_path / ".mlx-gateway-engine.json"
    attest_engine(FAKE_BINARY, engine_manifest)

    return Config(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend_port,
        backend_binary=FAKE_BINARY,
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=1,
        queue_timeout_s=2,
        load_timeout_s=2,
        request_timeout_s=5,
        max_body_bytes=1024 * 1024,
        backend_start_timeout_s=backend_start_timeout_s,
        backend_stop_timeout_s=backend_stop_timeout_s,
        backend_kill_timeout_s=backend_kill_timeout_s,
        backend_restart_limit=backend_restart_limit,
        backend_restart_window_s=backend_restart_window_s,
        engine=EngineConfig(
            kind="ddalcu-mlx-serve",
            contract="legacy",
            binary=FAKE_BINARY,
            manifest=engine_manifest,
            required_capabilities=frozenset(),
            env_passthrough=frozenset({"FAKE_MLX_MODE", "FAKE_MLX_PID_FILE", "FAKE_MLX_ARGV_FILE"}),
        ),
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


def _set_fake_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
) -> tuple[Path, Path]:
    monkeypatch.setenv("FAKE_MLX_MODE", mode)
    pid_file = tmp_path / "fake.pid"
    argv_file = tmp_path / "fake.argv.json"
    monkeypatch.setenv("FAKE_MLX_PID_FILE", str(pid_file))
    monkeypatch.setenv("FAKE_MLX_ARGV_FILE", str(argv_file))
    return pid_file, argv_file


def _assert_reaped(pid: int) -> None:
    deadline = time.monotonic() + 3

    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return

        time.sleep(0.01)

    raise AssertionError(f"Backend pid {pid} was not reaped")


@pytest.mark.asyncio
async def test_owned_backend_starts_with_exact_argv_and_is_reaped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, argv_file = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        assert service.state is BackendState.READY

        pid = int(pid_file.read_text())
        os.kill(pid, 0)
        assert json.loads(argv_file.read_text()) == build_backend_argv(config)

        await service.close()
        assert service.state is BackendState.STOPPED
        _assert_reaped(pid)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_exactly_one_child_and_one_resident_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    assert config.backend_runtime.max_concurrent == 1
    assert config.backend_runtime.max_resident_models == 1
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        first_pid = int(pid_file.read_text())

        await service.ensure_ready()
        await service.ensure_ready()

        assert int(pid_file.read_text()) == first_pid
        assert service.state is BackendState.READY
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_one_resident_model_across_alias_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    base = make_config(tmp_path, backend_port)
    second_alias = "Qwen_3_8_B"
    second_path = tmp_path / second_alias
    second_path.mkdir()
    (second_path / "config.json").write_text("{}")
    attest_model_dir(second_path, f"org/{second_alias}", "a" * 40)
    config = replace(
        base,
        models={
            **base.models,
            second_alias: Model(
                alias=second_alias,
                backend_id=f"org/{second_alias}",
                path=second_path,
                hf_id=f"org/{second_alias}",
                revision="a" * 40,
                context=262144,
            ),
        },
    )
    app = create_app(config)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=10,
        ) as client:
            first = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert first.status_code == 200
            assert gateway.health().loaded_model == MODEL_ALIAS
            pid_after_first = int(pid_file.read_text())

            second = await client.post(
                "/v1/chat/completions",
                json={"model": second_alias, "messages": [], "stream": False},
            )
            assert second.status_code == 200
            assert gateway.health().loaded_model == second_alias

            assert int(pid_file.read_text()) == pid_after_first
            assert config.backend_runtime.max_resident_models == 1
    finally:
        await gateway.close()


@pytest.mark.asyncio
async def test_backend_ignoring_sigterm_is_killed_within_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "ignore-sigterm")
    config = make_config(tmp_path, backend_port, backend_stop_timeout_s=0.3)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        pid = int(pid_file.read_text())

        started = time.monotonic()
        await service.close()
        assert time.monotonic() - started < 2.5
        _assert_reaped(pid)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_cancellation_during_stop_still_reaps_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "ignore-sigterm")
    config = make_config(tmp_path, backend_port, backend_stop_timeout_s=0.5)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        pid = int(pid_file.read_text())

        stop_task = asyncio.create_task(service.close())
        await asyncio.sleep(0.1)
        stop_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await stop_task

        _assert_reaped(pid)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_foreign_listener_is_rejected_without_being_killed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", backend_port))
        listener.listen(1)

        try:
            with pytest.raises(GatewayError) as exc:
                await service.ensure_ready()

            assert exc.value.code == "PORT_CONFLICT"
            assert not pid_file.exists()

            listener.setblocking(False)

            try:
                foreign_conn, _ = listener.accept()
                foreign_conn.close()
            except BlockingIOError:
                pass
        finally:
            await service.close()
            await client.aclose()


@pytest.mark.asyncio
async def test_backend_restart_limit_is_enforced_within_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "exit-immediately")
    config = make_config(tmp_path, backend_port, backend_start_timeout_s=2)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=1)
    service = BackendProcessService(config, client)

    try:
        for _ in range(3):
            with pytest.raises(GatewayError) as exc:
                await service.ensure_ready()
            assert exc.value.code == "BACKEND_EXITED"

        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "BACKEND_CRASH_LOOP"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_crash_loop_alarm_uses_exact_backend_crash_loop_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "exit-immediately")
    config = make_config(
        tmp_path,
        backend_port,
        backend_start_timeout_s=2,
        backend_restart_limit=3,
        backend_restart_window_s=600,
    )
    assert config.backend_restart_limit == 3
    assert config.backend_restart_window_s == 600
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=1)
    service = BackendProcessService(config, client)

    codes: list[str] = []

    try:
        for _ in range(3):
            with pytest.raises(GatewayError) as exc:
                await service.ensure_ready()
            codes.append(exc.value.code)

        assert codes == ["BACKEND_EXITED"] * 3

        # The initial launch counts as the first attempt; the 4th start within the
        # window crosses backend_restart_limit (3) and raises the crash-loop code.
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()

        assert exc.value.code == "BACKEND_CRASH_LOOP"
        assert exc.value.code != "BackendRestartLimitReached"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_can_restart_after_window_expires(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "exit-immediately")
    config = make_config(
        tmp_path,
        backend_port,
        backend_start_timeout_s=2,
        backend_restart_window_s=0.3,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=1)
    service = BackendProcessService(config, client)

    try:
        for _ in range(3):
            with pytest.raises(GatewayError) as exc:
                await service.ensure_ready()
            assert exc.value.code == "BACKEND_EXITED"

        time.sleep(0.35)

        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "BACKEND_EXITED"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_start_timeout_stops_and_reaps_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "delay-health")
    config = make_config(
        tmp_path,
        backend_port,
        backend_start_timeout_s=0.5,
        backend_stop_timeout_s=2,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=0.3)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()

        assert exc.value.code == "BACKEND_START_TIMEOUT"
        _assert_reaped(int(pid_file.read_text()))
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_ready_rejects_foreign_healthy_listener(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    foreign = subprocess.Popen(
        [
            sys.executable,
            str(FAKE_BINARY),
            "--serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(backend_port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=1)
    service = BackendProcessService(config, client)

    try:
        deadline = time.monotonic() + 5

        while True:
            try:
                if (await client.get("/health")).is_success:
                    break
            except httpx.HTTPError:
                pass

            if time.monotonic() > deadline:
                raise TimeoutError("Foreign fake backend never became healthy")

            await asyncio.sleep(0.05)

        assert await service.probe_owned_ready() is False
    finally:
        await service.close()
        await client.aclose()
        foreign.terminate()
        foreign.wait(timeout=5)


@pytest.mark.asyncio
async def test_ready_does_not_start_lazy_backend(tmp_path: Path) -> None:
    backend_port = _free_port()
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=1)
    service = BackendProcessService(config, client)

    try:
        assert await service.probe_owned_ready() is False
        assert service.state is BackendState.STOPPED
        assert socket.socket().connect_ex(("127.0.0.1", backend_port)) != 0
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_ready_accepts_only_owned_healthy_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        assert await service.probe_owned_ready() is True
        assert service.state is BackendState.READY
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_health_clears_loaded_model_after_owned_child_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    app = create_app(config)
    gateway = app.state.gateway

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            timeout=10,
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert response.status_code == 200
            assert gateway.health().loaded_model == MODEL_ALIAS

            os.kill(int(pid_file.read_text()), signal.SIGKILL)
            await asyncio.sleep(0.1)

            health = gateway.health()
            assert health.loaded_model is None
            assert health.backend_state == "unhealthy"
    finally:
        await gateway.close()


class _CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner
        self.health_calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            self.health_calls += 1
        return await self._inner.handle_async_request(request)


@pytest.mark.asyncio
async def test_ready_backend_health_probe_is_reused_within_ttl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    transport = _CountingTransport(httpx.AsyncHTTPTransport())
    client = httpx.AsyncClient(
        base_url=config.backend_url,
        transport=transport,
        timeout=2,
    )
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        transport.health_calls = 0
        await service.ensure_ready()

        assert transport.health_calls == 0
        assert service.state is BackendState.READY
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_health_probe_runs_after_ttl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = replace(
        make_config(tmp_path, backend_port),
        backend_health_probe_interval_s=0.1,
    )
    transport = _CountingTransport(httpx.AsyncHTTPTransport())
    client = httpx.AsyncClient(
        base_url=config.backend_url,
        transport=transport,
        timeout=2,
    )
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        transport.health_calls = 0
        await service.ensure_ready()
        assert transport.health_calls == 0

        await asyncio.sleep(0.2)
        await service.ensure_ready()

        assert transport.health_calls >= 1
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_transport_invalidation_bypasses_health_probe_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    transport = _CountingTransport(httpx.AsyncHTTPTransport())
    client = httpx.AsyncClient(
        base_url=config.backend_url,
        transport=transport,
        timeout=2,
    )
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        service.invalidate()
        transport.health_calls = 0
        await service.ensure_ready()

        assert transport.health_calls >= 1
        assert service.state is BackendState.READY
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_ready_endpoint_always_forces_health_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    transport = _CountingTransport(httpx.AsyncHTTPTransport())
    client = httpx.AsyncClient(
        base_url=config.backend_url,
        transport=transport,
        timeout=2,
    )
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        transport.health_calls = 0

        assert await service.probe_owned_ready() is True
        assert transport.health_calls >= 1

        assert await service.probe_owned_ready() is True
        assert transport.health_calls >= 2
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_log_directory_failure_maps_to_backend_start_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    config = replace(config, backend_log=blocker / "logs" / "backend.log")
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()

        assert exc.value.code == "BACKEND_START_FAILED"
        assert service.state is BackendState.UNHEALTHY
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_log_open_failure_does_not_leak_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    opened: dict[str, BinaryIO] = {}

    def failing_popen(*_args: Any, **kwargs: Any) -> None:
        opened["log"] = kwargs["stdout"]
        raise OSError("cannot exec backend")

    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        failing_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()

        assert exc.value.code == "BACKEND_START_FAILED"
        assert service._log_file is None
        assert opened["log"].closed is True
    finally:
        await service.close()
        await client.aclose()


def _copy_engine_binary(tmp_path: Path, name: str = "mlx-serve-copy") -> Path:
    dest = tmp_path / name
    shutil.copy2(FAKE_BINARY, dest)
    return dest


def _boom_popen(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("Popen must not be called when engine attestation fails")


def _engine_for(binary: Path, manifest_path: Path) -> EngineConfig:
    return EngineConfig(
        kind="ddalcu-mlx-serve",
        contract="legacy",
        binary=binary,
        manifest=manifest_path,
        required_capabilities=frozenset(),
    )


@pytest.mark.asyncio
async def test_backend_refuses_to_start_when_binary_hash_changed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    binary = _copy_engine_binary(tmp_path)
    manifest_path = tmp_path / "attest.json"
    attest_engine(binary, manifest_path)

    flipped = bytearray(binary.read_bytes())
    flipped[0] ^= 0xFF
    binary.write_bytes(bytes(flipped))

    config = replace(
        make_config(tmp_path, backend_port),
        backend_binary=binary,
        engine=_engine_for(binary, manifest_path),
    )
    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        _boom_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "ENGINE_ATTESTATION_MISMATCH"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_refuses_to_start_when_library_unattested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    binary = _copy_engine_binary(tmp_path)
    manifest_path = tmp_path / "attest.json"
    attest_engine(binary, manifest_path)

    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    (lib_dir / "evil.dylib").write_bytes(b"unattested library")

    config = replace(
        make_config(tmp_path, backend_port),
        backend_binary=binary,
        engine=_engine_for(binary, manifest_path),
    )
    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        _boom_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "ENGINE_ATTESTATION_MISMATCH"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_refuses_to_start_without_engine_attestation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = replace(
        make_config(tmp_path, backend_port),
        engine=_engine_for(FAKE_BINARY, tmp_path / "absent-attest.json"),
    )
    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        _boom_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "ENGINE_ATTESTATION_MISSING"
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_refuses_to_start_when_capability_not_attested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    config = replace(
        config,
        engine=replace(
            config.engine,
            required_capabilities=frozenset({"embedded_safetensors_ple"}),
        ),
        models={
            MODEL_ALIAS: replace(
                config.models[MODEL_ALIAS],
                load_policy=ModelLoadPolicy(embedded_ple="required"),
            )
        },
    )
    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        _boom_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "ENGINE_CAPABILITY_UNSUPPORTED"
        # The manifest is verified before spawn and before restart accounting, so a
        # capability failure neither spawns a child nor consumes the restart budget.
        assert service.generation == 0
        assert service.state is BackendState.STOPPED
        assert not service._restart_times
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_backend_refuses_injected_embedded_model_without_operator_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    # The manifest attests the capability, but the operator did NOT declare it in
    # engine.required_capabilities while the model requires embedded PLE. An
    # injected Config bypasses _validate_config, so the runtime defense must stop
    # the serve-level flag from ever reaching the engine.
    attest_engine(
        FAKE_BINARY,
        tmp_path / ".mlx-gateway-engine.json",
        capabilities=[CAP_EMBEDDED_PLE],
    )
    config = replace(
        config,
        models={
            MODEL_ALIAS: replace(
                config.models[MODEL_ALIAS],
                load_policy=ModelLoadPolicy(embedded_ple="required"),
            )
        },
    )
    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        _boom_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        with pytest.raises(GatewayError) as exc:
            await service.ensure_ready()
        assert exc.value.code == "ENGINE_CAPABILITY_UNSUPPORTED"
        assert service.generation == 0
        assert not service._restart_times
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_owned_backend_starts_with_attested_embedded_ple_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _pid_file, argv_file = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    attest_engine(
        FAKE_BINARY,
        tmp_path / ".mlx-gateway-engine.json",
        capabilities=[CAP_EMBEDDED_PLE],
    )
    config = replace(
        config,
        engine=replace(
            config.engine,
            required_capabilities=frozenset({CAP_EMBEDDED_PLE}),
        ),
        models={
            MODEL_ALIAS: replace(
                config.models[MODEL_ALIAS],
                load_policy=ModelLoadPolicy(embedded_ple="required"),
            )
        },
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        assert service.state is BackendState.READY
        argv = json.loads(argv_file.read_text())
        assert argv == build_backend_argv(config)
        assert argv.count("--embedded-ple-required") == 1
        await service.close()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_child_receives_only_whitelisted_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    monkeypatch.setenv("SECRET_TOKEN", "do-not-forward")
    config = make_config(tmp_path, backend_port)

    captured: dict[str, Any] = {}
    real_popen = subprocess.Popen

    def spy_popen(*args: Any, **kwargs: Any) -> Any:
        captured["env"] = kwargs.get("env")
        captured["stdin"] = kwargs.get("stdin")
        captured["stderr"] = kwargs.get("stderr")
        captured["close_fds"] = kwargs.get("close_fds")
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        spy_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        env = captured["env"]
        assert isinstance(env, dict)
        assert env == build_backend_env(config)
        assert "SECRET_TOKEN" not in env
        assert "FAKE_MLX_MODE" in env
        assert captured["stdin"] == subprocess.DEVNULL
        assert captured["stderr"] == subprocess.STDOUT
        assert captured["close_fds"] is True
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_child_env_does_not_inherit_unrelated_parent_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    monkeypatch.setenv("SECRET_TOKEN", "s3cr3t")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "nope")
    monkeypatch.setenv("HF_TOKEN", "hf_nope")
    config = make_config(tmp_path, backend_port)

    captured: dict[str, Any] = {}
    real_popen = subprocess.Popen

    def spy_popen(*args: Any, **kwargs: Any) -> Any:
        captured["env"] = kwargs.get("env")
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(
        "mlx_gateway.services.backend_process_service.subprocess.Popen",
        spy_popen,
    )
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        env = captured["env"]
        assert "SECRET_TOKEN" not in env
        assert "AWS_SECRET_ACCESS_KEY" not in env
        assert "HF_TOKEN" not in env
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_observe_state_records_sigsegv_returncode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="mlx.gateway.backend")
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        caplog.clear()
        os.kill(int(pid_file.read_text()), signal.SIGSEGV)
        await asyncio.sleep(0.1)

        assert service.observe_state() is BackendState.UNHEALTHY
        assert "returncode=-11" in caplog.text
        assert "signal_name=SIGSEGV" in caplog.text
        assert "expected_exit=false" in caplog.text
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_observe_state_labels_sigkill_as_suspected_oom(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="mlx.gateway.backend")
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        caplog.clear()
        os.kill(int(pid_file.read_text()), signal.SIGKILL)
        await asyncio.sleep(0.1)

        assert service.observe_state() is BackendState.UNHEALTHY
        assert "signal_name=SIGKILL" in caplog.text
        assert "oom_status=suspected_oom" in caplog.text
        assert "confirmed_oom" not in caplog.text
    finally:
        await service.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_graceful_stop_records_expected_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="mlx.gateway.backend")
    backend_port = _free_port()
    _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        caplog.clear()
        await service.close()

        assert "expected_exit=true" in caplog.text
        assert "oom_status=suspected_oom" not in caplog.text
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_exit_record_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="mlx.gateway.backend")
    backend_port = _free_port()
    pid_file, _ = _set_fake_mode(monkeypatch, tmp_path, "normal")
    config = make_config(tmp_path, backend_port)
    client = httpx.AsyncClient(base_url=config.backend_url, timeout=2)
    service = BackendProcessService(config, client)

    try:
        await service.ensure_ready()
        caplog.clear()
        os.kill(int(pid_file.read_text()), signal.SIGKILL)
        await asyncio.sleep(0.1)

        service.observe_state()
        service.observe_state()

        assert caplog.text.count("backend_exit") == 1
    finally:
        await service.close()
        await client.aclose()


def _free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
