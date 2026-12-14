#!/usr/bin/env python3
# =============================================================================
# mlx/create-model-install-manifest.py
#
# Generate an immutable .mlx-gateway-install.json for one verified model root.
# Run only after download size/hash/shard checks pass. The manifest is written
# atomically; the gateway then fails closed unless the checkpoint matches it.
# =============================================================================

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlx_gateway.utils.model_installation import build_manifest, write_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="Verified model directory")
    parser.add_argument("--hf-id", required=True, help="Hugging Face repository id")
    parser.add_argument("--revision", required=True, help="Pinned 40-hex commit revision")
    args = parser.parse_args()

    root = Path(args.root).expanduser()

    if not root.is_dir():
        parser.error(f"root is not a directory: {root}")

    manifest = build_manifest(root, args.hf_id, args.revision)
    target = write_manifest(root, manifest)
    print(f"Wrote {target} ({len(manifest['files'])} files attested)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
