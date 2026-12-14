# =============================================================================
# mlx/tests/test_phase1_acceptance.py
#
# Consolidated Phase 1 acceptance suite. Every Phase 1 acceptance bullet maps to
# a named test (table below); most live in the existing files and are re-asserted
# here only by reference through the completeness meta-test. This file adds the
# two acceptance cases that had no dedicated test (loopback binding invariant and
# the "never load the real 128 GB checkpoint" guard) and proves the mapping has
# not rotted.
#
# ACCEPTANCE BULLET -> TEST
#   changed binary byte -> child not started
#       test_backend_process_service.test_backend_refuses_to_start_when_binary_hash_changed
#   unattested library -> fail-closed
#       test_backend_process_service.test_backend_refuses_to_start_when_library_unattested
#   missing engine attestation -> fail-closed
#       test_backend_process_service.test_backend_refuses_to_start_without_engine_attestation
#   capability not attested -> fail-closed, no partial enable
#       test_backend_process_service.test_backend_refuses_to_start_when_capability_not_attested
#       test_gateway_lifecycle.test_model_requiring_unattested_capability_fails_closed_without_load
#   simulated SIGSEGV -> returncode=-11 signal_name=SIGSEGV
#       test_backend_process_service.test_observe_state_records_sigsegv_returncode
#   SIGKILL -> suspected_oom, never confirmed_oom
#       test_backend_process_service.test_observe_state_labels_sigkill_as_suspected_oom
#   graceful stop -> expected_exit=true (not a crash)
#       test_backend_process_service.test_graceful_stop_records_expected_exit
#   exit record idempotent (recorded once)
#       test_backend_process_service.test_exit_record_is_idempotent
#   3 restarts in 600s -> exact BACKEND_CRASH_LOOP
#       test_backend_process_service.test_crash_loop_alarm_uses_exact_backend_crash_loop_code
#   exactly one child + one resident model
#       test_backend_process_service.test_owned_backend_starts_with_exact_argv_and_is_reaped
#       test_backend_process_service.test_health_clears_loaded_model_after_owned_child_exit
#       test_config.test_runtime_config_requires_one_concurrent_and_one_resident_model
#   explicit child env, no secret leak
#       test_config.test_build_backend_env_never_leaks_parent_vars
#       test_backend_process_service.test_child_receives_only_whitelisted_env
#       test_backend_process_service.test_child_env_does_not_inherit_unrelated_parent_vars
#   argv byte-identical golden (no Phase 2 flags)
#       test_config.test_runtime_config_v2_loads_and_generates_exact_backend_argv
#       test_config.test_schema_v3_argv_is_byte_identical_to_v2
#   no Caddy surface change -> loopback-only bind (added here)
#       test_config_rejects_non_loopback_host
#       test_config_rejects_non_loopback_backend_host
#   never loads the real 128 GB checkpoint (added here)
#       test_full_gateway_cycle_never_opens_checkpoint_tensors
# =============================================================================

from __future__ import annotations

import builtins
import importlib
import io
import json
import os
import pathlib
import sys
from pathlib import Path

import httpx
import pytest
from install_helper import attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.config import Config, Model, load_config
from test_config import base_config_json, write_config

# Captured at import, before any test patches open(): used only to CREATE
# synthetic tensor fixtures. Reading tensor data still trips the guard.
_PRISTINE_OPEN = builtins.open

MODEL_ALIAS = "Qwen_3_8"
BACKEND_ID = "org/Qwen_3_8"


def _make_tensor(path: Path, size: int) -> None:
    with _PRISTINE_OPEN(path, "wb") as handle:
        handle.write(b"\x00" * size)


_PHASE1_ACCEPTANCE_TESTS: dict[str, list[str]] = {
    "test_backend_process_service": [
        "test_backend_refuses_to_start_when_binary_hash_changed",
        "test_backend_refuses_to_start_when_library_unattested",
        "test_backend_refuses_to_start_without_engine_attestation",
        "test_backend_refuses_to_start_when_capability_not_attested",
        "test_observe_state_records_sigsegv_returncode",
        "test_observe_state_labels_sigkill_as_suspected_oom",
        "test_graceful_stop_records_expected_exit",
        "test_exit_record_is_idempotent",
        "test_crash_loop_alarm_uses_exact_backend_crash_loop_code",
        "test_owned_backend_starts_with_exact_argv_and_is_reaped",
        "test_health_clears_loaded_model_after_owned_child_exit",
        "test_exactly_one_child_and_one_resident_model",
        "test_one_resident_model_across_alias_switch",
        "test_child_receives_only_whitelisted_env",
        "test_child_env_does_not_inherit_unrelated_parent_vars",
    ],
    "test_gateway_lifecycle": [
        "test_model_requiring_unattested_capability_fails_closed_without_load",
    ],
    "test_config": [
        "test_runtime_config_requires_one_concurrent_and_one_resident_model",
        "test_build_backend_env_never_leaks_parent_vars",
        "test_runtime_config_v2_loads_and_generates_exact_backend_argv",
        "test_schema_v3_argv_is_byte_identical_to_v2",
    ],
}


@pytest.fixture(autouse=True)
def _no_real_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Fail if any test opens checkpoint tensor data or imports safetensors.

    The gateway may only ever ``stat()`` large weight files and hash small
    metadata (config.json / model.safetensors.index.json); it must never open a
    ``.safetensors`` weight file. The guard is strict — ANY open of a path whose
    resolved suffix is ``.safetensors`` is refused, with no location exception,
    so neither a path-outside-``tmp_path`` nor a substring of it can bypass it.
    ``os.open`` is patched too, closing the low-level open bypass.
    """

    opened_tensors: list[str] = []
    real_open = builtins.open
    real_path_open = pathlib.Path.open
    real_os_open = os.open

    def _check(text: str) -> None:
        if Path(text).suffix.lower() == ".safetensors":
            opened_tensors.append(text)
            raise AssertionError(f"Refused to open checkpoint tensor data: {text}")

    def guarded_open(file: object, *args: object, **kwargs: object) -> object:
        if not isinstance(file, int):
            _check(os.fsdecode(os.fspath(file)))
        return real_open(file, *args, **kwargs)  # type: ignore[arg-type]

    def guarded_path_open(self: Path, *args: object, **kwargs: object) -> object:
        _check(str(self))
        return real_path_open(self, *args, **kwargs)

    def guarded_os_open(path: object, *args: object, **kwargs: object) -> object:
        if not isinstance(path, int):
            _check(os.fsdecode(os.fspath(path)))
        return real_os_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(pathlib.Path, "open", guarded_path_open)
    monkeypatch.setattr(os, "open", guarded_os_open)

    yield opened_tensors

    assert opened_tensors == []
    assert "safetensors" not in sys.modules


def _gateway_config(tmp_path: Path) -> Config:
    model_path = tmp_path / MODEL_ALIAS
    model_path.mkdir()
    (model_path / "config.json").write_text("{}")
    # A synthetic weight file: the gateway must only stat() it, never open it.
    _make_tensor(model_path / "model-00001-of-00001.safetensors", 4096)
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


def test_config_rejects_non_loopback_host(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["host"] = "0.0.0.0"

    with pytest.raises(ValueError, match="loopback"):
        load_config(write_config(tmp_path, data))


def test_config_rejects_non_loopback_backend_host(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["backend_host"] = "0.0.0.0"

    with pytest.raises(ValueError, match="loopback"):
        load_config(write_config(tmp_path, data))


def test_guard_trips_on_any_tensor_open(
    tmp_path: Path,
    _no_real_checkpoint: list[str],
) -> None:
    outside = tmp_path.parent / "model-00001-of-00025.safetensors"
    inside = tmp_path / "model-00002-of-00025.safetensors"
    _make_tensor(inside, 16)

    with pytest.raises(AssertionError, match="Refused to open checkpoint tensor data"):
        open(outside, "rb")

    with pytest.raises(AssertionError, match="Refused to open checkpoint tensor data"):
        outside.open("rb")

    with pytest.raises(AssertionError, match="Refused to open checkpoint tensor data"):
        os.open(str(inside), os.O_RDONLY)

    with pytest.raises(AssertionError, match="Refused to open checkpoint tensor data"):
        inside.open("rb")

    assert len(_no_real_checkpoint) == 4
    _no_real_checkpoint.clear()


@pytest.mark.asyncio
async def test_full_gateway_cycle_never_opens_checkpoint_tensors(tmp_path: Path) -> None:
    config = _gateway_config(tmp_path)

    async def backend(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}

        if request.url.path == "/v1/load-model":
            return httpx.Response(200, json={"model": {"id": body["model"], "loaded": True}})
        if request.url.path == "/v1/unload-model":
            return httpx.Response(200, json={"model": {"id": body["model"], "loaded": False}})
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
            loaded = await client.post(
                "/v1/chat/completions",
                json={"model": MODEL_ALIAS, "messages": [], "stream": False},
            )
            assert loaded.status_code == 200
            assert app.state.gateway.health().loaded_model == MODEL_ALIAS

            await app.state.gateway._residency.unload_current()
            assert app.state.gateway.health().loaded_model is None
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


def test_phase1_acceptance_mapping_is_complete() -> None:
    for module_name, test_names in _PHASE1_ACCEPTANCE_TESTS.items():
        module = importlib.import_module(module_name)

        for name in test_names:
            assert callable(getattr(module, name, None)), (
                f"Acceptance mapping references a missing test: {module_name}.{name}"
            )
