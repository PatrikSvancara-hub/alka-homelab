#!/usr/bin/env python3
"""Stage and restore a model template; never restarts services.

Usage: deploy.py deploy MODEL_DIR BACKUP_DIR TEMPLATE
       deploy.py restore MODEL_DIR BACKUP_DIR
Run only while the model is idle and requests are quiesced.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mlx_gateway.utils.model_installation import build_manifest

NAMES = ("chat_template.jinja", "tokenizer_config.json", ".mlx-gateway-install.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replace(path, data, mode):
    fd, tmp = tempfile.mkstemp(prefix=".template-deploy-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def restore(root, backup):
    state = json.loads((backup / "state.json").read_text())
    if state["root"] != str(root.resolve()):
        raise ValueError("Backup belongs to a different model directory")
    copies = {}
    for name in NAMES:
        entry = state["files"][name]
        copies[name] = (backup / name).read_bytes()
        if digest(copies[name]) != entry["before"]:
            raise ValueError(f"Backup corrupted: {name}")
        if digest((root / name).read_bytes()) not in (entry["before"], entry["after"]):
            raise ValueError(f"Unexpected current file; refusing restore: {name}")
    for name in NAMES:
        replace(root / name, copies[name], state["files"][name]["mode"])
    print("Restored original files; service not restarted.")


def deploy(root, backup, template):
    root = root.resolve()
    before = {n: (root / n).read_bytes() for n in NAMES}
    modes = {n: stat.S_IMODE((root / n).stat().st_mode) for n in NAMES}
    manifest = json.loads(before[NAMES[2]])
    old = json.loads(before[NAMES[1]])
    old_template = old["chat_template"]
    if before[NAMES[0]].decode() != old_template:
        raise ValueError("Live standalone and embedded templates differ; refusing deployment")
    new_template = template.read_text()
    raw = before[NAMES[1]].decode()
    old_encoded = json.dumps(old_template)[1:-1]
    new_encoded = json.dumps(new_template)[1:-1]
    if raw.count(old_encoded) != 1:
        raise ValueError("Embedded template is not uniquely locatable")
    new_json = raw.replace(old_encoded, new_encoded).encode()
    parsed = json.loads(new_json)
    if parsed["chat_template"] != new_template or any(
        parsed[k] != old[k] for k in old if k != "chat_template"
    ):
        raise ValueError("Tokenizer configuration validation failed")
    actual = build_manifest(root, manifest["hf_id"], manifest["revision"])
    if actual != manifest:
        raise ValueError("Current manifest does not match model files; refusing deployment")
    actual["files"][NAMES[0]] = len(new_template.encode())
    actual["files"][NAMES[1]] = len(new_json)
    new_manifest = json.dumps(actual, indent=2, sort_keys=True).encode()
    after = dict(zip(NAMES, (new_template.encode(), new_json, new_manifest)))
    backup.mkdir(mode=0o700, parents=False, exist_ok=False)
    state = {
        "root": str(root),
        "files": {
            n: {"before": digest(before[n]), "after": digest(after[n]), "mode": modes[n]}
            for n in NAMES
        },
    }
    for name in NAMES:
        (backup / name).write_bytes(before[name])
        os.chmod(backup / name, 0o600)
    (backup / "state.json").write_text(json.dumps(state, indent=2))
    os.chmod(backup / "state.json", 0o600)
    for name in NAMES:
        if digest((root / name).read_bytes()) != state["files"][name]["before"]:
            raise ValueError(f"File changed during preparation: {name}; no files written")
    try:
        for name in NAMES:
            replace(root / name, after[name], modes[name])
        for name in NAMES:
            if digest((root / name).read_bytes()) != state["files"][name]["after"]:
                raise ValueError(f"Post-write verification failed: {name}")
    except Exception:
        restore(root, backup)
        raise
    print(f"Staged successfully. Backup: {backup}; service not restarted.")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "deploy":
        deploy(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
    elif len(sys.argv) == 4 and sys.argv[1] == "restore":
        restore(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        sys.exit(__doc__)
