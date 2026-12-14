# =============================================================================
# mlx/tests/test_key_store.py
#
# Key store contracts: hash-only roundtrip, 0600/owner checks, flock-backed
# multi-writer mutation, snapshot-cache reads and fail-closed corruption
# handling with fixed reason tokens only.
# =============================================================================

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

import pytest
from mlx_gateway.key_store import (
    REASON_CORRUPT,
    REASON_MISSING,
    REASON_PERMISSIONS,
    KeyRecord,
    KeyStore,
    KeyStoreReader,
    StoreUnavailable,
    hash_secret,
)


def make_record(index: int, **overrides: object) -> KeyRecord:
    fields: dict[str, object] = {
        "id": f"k{index}",
        "label": f"label-{index}",
        "admin": False,
        "require_both": False,
        "created": "2026-10-25T20:00:00Z",
        "expires_at": None,
        "revoked": False,
        "bearer_sha256": hash_secret(f"bearer-{index}"),
        "header_name": f"X-Alka-K-{index:08x}",
        "header_value_sha256": hash_secret(f"value-{index}"),
    }
    fields.update(overrides)
    return KeyRecord(**fields)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> KeyStore:
    return KeyStore(tmp_path / "keys.json")


def seed(store: KeyStore, count: int) -> None:
    store.mutate(lambda records: records + [make_record(index) for index in range(count)])


def test_roundtrip_keeps_only_hashes(store: KeyStore) -> None:
    seed(store, 2)
    records = store.read()

    assert [record.id for record in records] == ["k0", "k1"]
    assert records[0].bearer_sha256 == hash_secret("bearer-0")

    raw = store.path.read_text()
    assert "bearer-0" not in raw
    assert "value-0" not in raw


def test_written_file_is_owner_only(store: KeyStore) -> None:
    seed(store, 1)
    info = os.stat(store.path)

    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_uid == os.geteuid()


def test_read_fails_closed_on_loose_permissions(store: KeyStore) -> None:
    seed(store, 1)
    store.path.chmod(0o644)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.read()

    assert excinfo.value.reason == REASON_PERMISSIONS


def test_missing_store_is_empty_for_writers_and_fail_closed_for_reader(
    store: KeyStore,
) -> None:
    assert store.read() == []

    reader = KeyStoreReader(store.path)

    with pytest.raises(StoreUnavailable) as excinfo:
        reader.load()

    assert excinfo.value.reason == REASON_MISSING


@pytest.mark.parametrize(
    ("mutate_document", "expected"),
    [
        (lambda document: document.update(schema_version=2), REASON_CORRUPT),
        (lambda document: document.update(unexpected=1), REASON_CORRUPT),
        (lambda document: document["keys"][0].pop("label"), REASON_CORRUPT),
        (lambda document: document["keys"][0].update(bearer_sha256="deadbeef"), REASON_CORRUPT),
        (lambda document: document["keys"][0].update(admin=True), REASON_CORRUPT),
        (
            lambda document: document["keys"][0].update(header_name="X Alka K!"),
            REASON_CORRUPT,
        ),
        (lambda document: document["keys"].append(dict(document["keys"][0])), REASON_CORRUPT),
        (
            lambda document: document["keys"][1].update(
                header_name=document["keys"][0]["header_name"].upper()
            ),
            REASON_CORRUPT,
        ),
    ],
)
def test_corrupt_documents_fail_closed(
    store: KeyStore,
    tmp_path: Path,
    mutate_document: object,
    expected: str,
) -> None:
    seed(store, 2)
    document = json.loads(store.path.read_text())
    mutate_document(document)  # type: ignore[operator]
    store.path.write_text(json.dumps(document))
    store.path.chmod(0o600)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.read()

    assert excinfo.value.reason == expected


def test_invalid_json_fails_closed_without_traceback_reason(store: KeyStore) -> None:
    seed(store, 1)
    store.path.write_text("{not json")
    store.path.chmod(0o600)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.read()

    assert excinfo.value.reason in {REASON_CORRUPT, "torn"}


def test_parallel_mutations_never_lose_updates(store: KeyStore) -> None:
    writers = 8
    barrier = threading.Barrier(writers)

    def add(index: int) -> None:
        barrier.wait()
        store.mutate(lambda records: records + [make_record(100 + index)])

    threads = [threading.Thread(target=add, args=(index,)) for index in range(writers)]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(store.read()) == writers


def test_reader_caches_until_identity_changes(store: KeyStore) -> None:
    seed(store, 1)
    reader = KeyStoreReader(store.path)

    first = reader.load()

    assert reader.load() is first

    store.mutate(lambda records: records + [make_record(9)])
    second = reader.load()

    assert [record.id for record in second] == ["k0", "k9"]
    assert second is not first


def test_mutation_rejects_duplicate_ids(store: KeyStore) -> None:
    seed(store, 1)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.mutate(lambda records: records + [make_record(0, label="other")])

    assert excinfo.value.reason == REASON_CORRUPT
    assert [record.id for record in store.read()] == ["k0"]


def test_symlinked_store_fails_closed(tmp_path: Path, store: KeyStore) -> None:
    seed(store, 1)
    target = tmp_path / "elsewhere.json"
    store.path.rename(target)
    target.chmod(0o600)
    store.path.symlink_to(target)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.read()

    assert excinfo.value.reason == REASON_PERMISSIONS


def test_symlinked_lock_blocks_mutation(tmp_path: Path, store: KeyStore) -> None:
    decoy = tmp_path / "decoy.lock"
    decoy.write_text("")
    decoy.chmod(0o600)
    store._lock_path.symlink_to(decoy)

    with pytest.raises(StoreUnavailable) as excinfo:
        store.mutate(lambda records: records + [make_record(1)])

    assert excinfo.value.reason == REASON_PERMISSIONS
    assert not store.path.exists()


def test_cached_reader_fails_closed_on_runtime_symlink_swap(
    store: KeyStore,
    tmp_path: Path,
) -> None:
    seed(store, 1)
    reader = KeyStoreReader(store.path)

    assert [record.id for record in reader.load()] == ["k0"]

    target = tmp_path / "elsewhere.json"
    store.path.rename(target)
    target.chmod(0o600)
    store.path.symlink_to(target)

    with pytest.raises(StoreUnavailable) as excinfo:
        reader.load()

    assert excinfo.value.reason == REASON_PERMISSIONS
