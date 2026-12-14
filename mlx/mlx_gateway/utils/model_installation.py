# =============================================================================
# mlx/mlx_gateway/utils/model_installation.py
#
# Immutable, operator-attested install manifests. Each model root carries a
# .mlx-gateway-install.json generated after download verification. Startup and
# every residency check hash only small metadata files and stat large weight
# files — full weight hashing never happens on the hot path.
# =============================================================================

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..config import Model
from ..exceptions import GatewayError

MANIFEST_NAME = ".mlx-gateway-install.json"
MANIFEST_SCHEMA_VERSION = 1

_HASHED_METADATA = ("config.json", "model.safetensors.index.json")
_CHUNK = 1024 * 1024


def sha256_file(path: Path) -> str:
    """Stream a file through SHA-256 without loading it into memory."""

    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(block)

    return digest.hexdigest()


def declared_files(root: Path) -> dict[str, int]:
    """Map every visible model file to its exact byte size."""

    files: dict[str, int] = {}

    for entry in root.iterdir():
        if entry.name.startswith(".") or not entry.is_file():
            continue

        files[entry.name] = entry.stat().st_size

    return files


def build_manifest(root: Path, hf_id: str, revision: str) -> dict[str, Any]:
    """Attest one verified model directory as a manifest payload."""

    resolved = root.resolve()
    config = resolved / "config.json"

    if not config.is_file():
        raise ValueError(f"Cannot attest {resolved}: config.json is missing")

    metadata_sha256: dict[str, str] = {}

    for name in _HASHED_METADATA:
        target = resolved / name

        if target.is_file():
            metadata_sha256[name] = sha256_file(target)

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "hf_id": hf_id,
        "revision": revision,
        "root": str(resolved),
        "metadata_sha256": metadata_sha256,
        "files": declared_files(resolved),
    }


def write_manifest(root: Path, manifest: dict[str, Any]) -> Path:
    """Write the manifest atomically so readers never see a partial file."""

    target = root / MANIFEST_NAME
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=str(root),
        prefix=".mlx-gateway-install.",
        suffix=".tmp",
        delete=False,
    )

    try:
        with handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(handle.name, target)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise

    return target


def read_manifest(root: Path) -> dict[str, Any] | None:
    """Return a parsed manifest, or None when absent or unreadable."""

    target = root / MANIFEST_NAME

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    if not isinstance(payload, dict):
        return None

    return payload


def _safe_name(name: object) -> bool:
    return isinstance(name, str) and name == Path(name).name and name not in ("", ".", "..")


def validate_model_installation(model: Model) -> None:
    """Fail closed unless the install manifest attests this exact checkpoint."""

    root = model.path
    manifest = read_manifest(root)

    if manifest is None:
        raise GatewayError(
            503,
            "MODEL_NOT_INSTALLED",
            f"Model {model.alias} has no install manifest",
        )

    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise GatewayError(
            503,
            "MODEL_NOT_INSTALLED",
            f"Model {model.alias} manifest schema is unsupported",
        )

    if manifest.get("hf_id") != model.hf_id or manifest.get("revision") != model.revision:
        raise GatewayError(
            503,
            "MODEL_REVISION_MISMATCH",
            f"Model {model.alias} manifest identity does not match config",
        )

    manifest_root = manifest.get("root")

    if not isinstance(manifest_root, str) or Path(manifest_root).resolve() != root.resolve():
        raise GatewayError(
            503,
            "MODEL_REVISION_MISMATCH",
            f"Model {model.alias} manifest root does not match resolved path",
        )

    metadata = manifest.get("metadata_sha256")
    files = manifest.get("files")

    if not isinstance(metadata, dict) or not isinstance(files, dict):
        raise GatewayError(
            503,
            "MODEL_NOT_INSTALLED",
            f"Model {model.alias} manifest is malformed",
        )

    for name, want in metadata.items():
        if not _safe_name(name) or not isinstance(want, str):
            raise GatewayError(
                503,
                "MODEL_NOT_INSTALLED",
                f"Model {model.alias} manifest metadata entry is invalid",
            )

        target = root / name

        if not target.is_file():
            raise GatewayError(
                503,
                "MODEL_NOT_INSTALLED",
                f"Model {model.alias} is missing metadata file {name}",
            )

        if sha256_file(target) != want:
            raise GatewayError(
                503,
                "MODEL_REVISION_MISMATCH",
                f"Model {model.alias} metadata {name} does not match manifest",
            )

    for name, want_size in files.items():
        if not _safe_name(name) or not isinstance(want_size, int):
            raise GatewayError(
                503,
                "MODEL_NOT_INSTALLED",
                f"Model {model.alias} manifest file entry is invalid",
            )

        target = root / name

        try:
            size = target.stat().st_size
        except OSError as exc:
            raise GatewayError(
                503,
                "MODEL_NOT_INSTALLED",
                f"Model {model.alias} is missing file {name}",
            ) from exc

        if size != want_size:
            raise GatewayError(
                503,
                "MODEL_REVISION_MISMATCH",
                f"Model {model.alias} file {name} size does not match manifest",
            )
