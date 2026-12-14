# =============================================================================
# mlx/tests/install_helper.py
#
# Shared helper: attest a synthetic model directory with an install manifest so
# gateway tests exercise the fail-closed residency path with valid fixtures.
# =============================================================================

from __future__ import annotations

from pathlib import Path

from mlx_gateway.utils.engine_attestation import (
    build_engine_manifest,
    write_engine_manifest,
)
from mlx_gateway.utils.model_installation import build_manifest, write_manifest


def attest_model_dir(path: Path, hf_id: str, revision: str) -> None:
    write_manifest(path, build_manifest(path, hf_id, revision))


def attest_engine(binary: Path, manifest_path: Path, capabilities: list[str] | None = None) -> Path:
    """Write a valid engine manifest for ``binary`` at ``manifest_path``."""

    return write_engine_manifest(
        manifest_path, build_engine_manifest(binary, capabilities=capabilities)
    )
