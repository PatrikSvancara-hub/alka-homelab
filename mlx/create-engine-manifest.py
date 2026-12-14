#!/usr/bin/env python3
# =============================================================================
# mlx/create-engine-manifest.py
#
# Generate an immutable .mlx-gateway-engine.json for one pinned mlx-serve build.
# Run only after the binary and its lib/ artifacts are verified. The manifest
# hashes the binary and every file in <binary_dir>/lib; the gateway then fails
# closed before exec unless they still match. Never generated automatically.
# =============================================================================

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlx_gateway.utils.engine_attestation import (
    ENGINE_MANIFEST_NAME,
    build_engine_manifest,
    write_engine_manifest,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, help="Pinned mlx-serve binary path")
    parser.add_argument(
        "--manifest-out",
        help=f"Manifest path (default: <binary_dir>/{ENGINE_MANIFEST_NAME})",
    )
    parser.add_argument("--contract-version", default="mlx-serve-control-v1")
    parser.add_argument("--upstream-repository", default="")
    parser.add_argument("--upstream-ref", default="")
    parser.add_argument("--upstream-commit", default="")
    parser.add_argument("--fork-commit", default="")
    parser.add_argument("--build-timestamp", default="")
    parser.add_argument(
        "--capability",
        action="append",
        default=[],
        help="Engine capability id (repeatable)",
    )
    parser.add_argument("--build-flags", default="")
    parser.add_argument("--mlx-core-identity", default="")
    parser.add_argument("--mlxc-identity", default="")
    parser.add_argument("--code-signing-identity", default="")
    args = parser.parse_args()

    binary = Path(args.binary).expanduser()

    if not binary.is_file():
        parser.error(f"binary is not a file: {binary}")

    manifest = build_engine_manifest(
        binary,
        contract_version=args.contract_version,
        upstream_repository=args.upstream_repository,
        upstream_ref=args.upstream_ref,
        upstream_commit=args.upstream_commit,
        fork_commit=args.fork_commit,
        build_timestamp=args.build_timestamp,
        capabilities=args.capability,
        build_flags=args.build_flags,
        mlx_core_identity=args.mlx_core_identity,
        mlxc_identity=args.mlxc_identity,
        code_signing_identity=args.code_signing_identity,
    )

    manifest_out = (
        Path(args.manifest_out).expanduser()
        if args.manifest_out
        else binary.parent / ENGINE_MANIFEST_NAME
    )
    target = write_engine_manifest(manifest_out, manifest)
    print(f"Wrote {target} (binary + {len(manifest['libraries'])} libraries attested)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
