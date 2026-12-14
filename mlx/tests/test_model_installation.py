# =============================================================================
# mlx/tests/test_model_installation.py
#
# Immutable install-manifest attestation: metadata hashing, large-file size
# checks, fail-closed codes and atomic manifest writes.
# =============================================================================

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from mlx_gateway.config import Config, Model
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.interfaces.i_backend_process_service import IBackendProcessService
from mlx_gateway.models import BackendState
from mlx_gateway.services.model_residency_service import ModelResidencyService
from mlx_gateway.utils import capability_contract, model_installation
from mlx_gateway.utils.model_installation import (
    MANIFEST_NAME,
    build_manifest,
    read_manifest,
    sha256_file,
    validate_model_installation,
    write_manifest,
)

REVISION = "a" * 40


def make_model_root(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    root.mkdir(parents=True)
    (root / "config.json").write_bytes(b'{"model_type":"qwen3"}')
    (root / "model.safetensors.index.json").write_bytes(
        json.dumps(
            {
                "metadata": {"total_size": 200},
                "weight_map": {"w": "model-00001-of-00001.safetensors"},
            }
        ).encode()
    )
    (root / "model-00001-of-00001.safetensors").write_bytes(b"x" * 100)
    (root / "tokenizer.json").write_bytes(b"{}")
    return root


def attest(root: Path, hf_id: str = "org/model", revision: str = REVISION) -> None:
    write_manifest(root, build_manifest(root, hf_id, revision))


def model_for(root: Path, hf_id: str = "org/model", revision: str = REVISION) -> Model:
    return Model(
        alias="Qwen_3_8",
        backend_id=hf_id,
        path=root,
        hf_id=hf_id,
        revision=revision,
        context=4096,
    )


def test_matching_install_manifest_is_accepted(tmp_path: Path) -> None:
    root = make_model_root(tmp_path)
    attest(root)

    validate_model_installation(model_for(root))


def test_missing_install_manifest_is_rejected(tmp_path: Path) -> None:
    root = make_model_root(tmp_path)

    with pytest.raises(GatewayError) as exc:
        validate_model_installation(model_for(root))

    assert exc.value.code == "MODEL_NOT_INSTALLED"


def test_hf_id_or_revision_mismatch_is_rejected(tmp_path: Path) -> None:
    root = make_model_root(tmp_path)
    attest(root, hf_id="org/model")

    with pytest.raises(GatewayError) as hf_exc:
        validate_model_installation(model_for(root, hf_id="org/other"))

    assert hf_exc.value.code == "MODEL_REVISION_MISMATCH"

    with pytest.raises(GatewayError) as rev_exc:
        validate_model_installation(model_for(root, revision="b" * 40))

    assert rev_exc.value.code == "MODEL_REVISION_MISMATCH"


def test_metadata_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    root = make_model_root(tmp_path)
    attest(root)
    (root / "config.json").write_bytes(b'{"model_type":"tampered-value"}')

    with pytest.raises(GatewayError) as exc:
        validate_model_installation(model_for(root))

    assert exc.value.code == "MODEL_REVISION_MISMATCH"


def test_missing_or_wrong_sized_shard_is_rejected(tmp_path: Path) -> None:
    wrong = make_model_root(tmp_path / "wrong")
    attest(wrong)
    (wrong / "model-00001-of-00001.safetensors").write_bytes(b"x" * 50)

    with pytest.raises(GatewayError) as size_exc:
        validate_model_installation(model_for(wrong))

    assert size_exc.value.code == "MODEL_REVISION_MISMATCH"

    missing = make_model_root(tmp_path / "missing")
    attest(missing)
    (missing / "model-00001-of-00001.safetensors").unlink()

    with pytest.raises(GatewayError) as missing_exc:
        validate_model_installation(model_for(missing))

    assert missing_exc.value.code == "MODEL_NOT_INSTALLED"


def test_manifest_generator_writes_atomically(tmp_path: Path, monkeypatch) -> None:
    root = make_model_root(tmp_path)
    manifest = build_manifest(root, "org/model", REVISION)

    target = write_manifest(root, manifest)

    assert target.name == MANIFEST_NAME
    assert read_manifest(root) == manifest
    assert list(root.glob(".mlx-gateway-install.*.tmp")) == []

    def boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(model_installation.os, "replace", boom)

    with pytest.raises(OSError):
        write_manifest(root, manifest)

    assert list(root.glob(".mlx-gateway-install.*.tmp")) == []
    assert read_manifest(root) == manifest


def test_generator_hashes_metadata_and_stats_large_files(tmp_path: Path) -> None:
    root = make_model_root(tmp_path)
    manifest = build_manifest(root, "org/model", REVISION)

    assert manifest["metadata_sha256"]["config.json"] == sha256_file(root / "config.json")
    assert manifest["files"]["model-00001-of-00001.safetensors"] == 100
    assert MANIFEST_NAME not in manifest["files"]


class _FakeBackend(IBackendProcessService):
    def __init__(self) -> None:
        self._generation = 0

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def state(self) -> BackendState:
        return BackendState.READY

    async def ensure_ready(self) -> None:
        return None

    def observe_state(self) -> BackendState:
        return BackendState.READY

    async def probe_owned_ready(self) -> bool:
        return True

    def invalidate(self) -> None:
        self._generation += 1

    async def close(self) -> None:
        return None


def _config_for(model: Model, tmp_path: Path) -> Config:
    return Config(
        host="127.0.0.1",
        port=1235,
        backend_host="127.0.0.1",
        backend_port=11234,
        backend_binary=tmp_path / "bin",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=1,
        queue_timeout_s=2,
        load_timeout_s=2,
        request_timeout_s=2,
        max_body_bytes=1024 * 1024,
        models={model.alias: model},
    )


def _load_client(config: Config) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.method == "POST" else {}
        return httpx.Response(200, json={"model": {"id": body["model"], "loaded": True}})

    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=config.backend_url,
    )


@pytest.mark.asyncio
async def test_successful_model_install_validation_is_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_model_root(tmp_path)
    attest(root)
    model = model_for(root)
    config = _config_for(model, tmp_path)

    calls: list[str] = []
    real = model_installation.validate_model_installation

    def counting(target: Model) -> None:
        calls.append(target.alias)
        real(target)

    monkeypatch.setattr(
        "mlx_gateway.services.model_residency_service.validate_model_installation",
        counting,
    )

    client = _load_client(config)
    service = ModelResidencyService(config, client, _FakeBackend())

    try:
        await service.ensure_model(model.alias)
        (root / MANIFEST_NAME).unlink()
        await service.ensure_model(model.alias)

        assert calls == [model.alias]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_failed_model_install_validation_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_model_root(tmp_path)
    model = model_for(root)
    config = _config_for(model, tmp_path)

    calls: list[str] = []
    real = model_installation.validate_model_installation

    def counting(target: Model) -> None:
        calls.append(target.alias)
        real(target)

    monkeypatch.setattr(
        "mlx_gateway.services.model_residency_service.validate_model_installation",
        counting,
    )

    client = _load_client(config)
    service = ModelResidencyService(config, client, _FakeBackend())

    try:
        with pytest.raises(GatewayError):
            await service.ensure_model(model.alias)
        with pytest.raises(GatewayError):
            await service.ensure_model(model.alias)

        assert calls == [model.alias, model.alias]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_successful_capability_validation_is_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_model_root(tmp_path)
    attest(root)
    model = model_for(root)
    config = _config_for(model, tmp_path)

    calls: list[str] = []
    real = capability_contract.assert_model_capabilities_supported

    def counting(cfg: Config, target: Model) -> None:
        calls.append(target.alias)
        real(cfg, target)

    monkeypatch.setattr(
        "mlx_gateway.services.model_residency_service.assert_model_capabilities_supported",
        counting,
    )

    client = _load_client(config)
    service = ModelResidencyService(config, client, _FakeBackend())

    try:
        await service.ensure_model(model.alias)
        await service.ensure_model(model.alias)

        assert calls == [model.alias]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_failed_capability_validation_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = make_model_root(tmp_path)
    attest(root)
    model = model_for(root)
    config = _config_for(model, tmp_path)

    calls: list[str] = []

    def counting(cfg: Config, target: Model) -> None:
        calls.append(target.alias)
        raise GatewayError(
            503,
            "ENGINE_CAPABILITY_UNSUPPORTED",
            "attestation failed",
        )

    monkeypatch.setattr(
        "mlx_gateway.services.model_residency_service.assert_model_capabilities_supported",
        counting,
    )

    client = _load_client(config)
    service = ModelResidencyService(config, client, _FakeBackend())

    try:
        with pytest.raises(GatewayError):
            await service.ensure_model(model.alias)
        with pytest.raises(GatewayError):
            await service.ensure_model(model.alias)

        assert calls == [model.alias, model.alias]
    finally:
        await client.aclose()
