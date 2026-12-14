# =============================================================================
# mlx/mlx_gateway/key_store.py
#
# On-disk API key store (mlx/keys.json, mode 0600, never in git). The file
# holds hashes only: sha256 of the Bearer token and of the header value, so a
# leaked store never yields a usable credential.
#
# Write protocol: advisory flock on a side lock file across the whole
# read-modify-write, then temp file -> fsync -> mode/owner check ->
# os.replace, so concurrent CLI mutations can never lose an update and a
# reader never observes a torn file.
#
# Read protocol (gateway): snapshot via open+fstat; the cache key is
# (st_dev, st_ino, st_mtime_ns, st_size) and a mid-read stat change retries on
# a consistent snapshot. A corrupt, unreadable, wrongly permissioned or
# missing store raises StoreUnavailable so callers fail closed; the reason is
# a fixed token and never contains key material.
# =============================================================================

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

SCHEMA_VERSION = 1

_HEX64_PATTERN = re.compile(r"[0-9a-f]{64}")
_TOKEN_PATTERN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

_RECORD_KEYS = {
    "id",
    "label",
    "admin",
    "require_both",
    "created",
    "expires_at",
    "revoked",
    "bearer_sha256",
    "header_name",
    "header_value_sha256",
}

# Fixed fail-closed reasons. These are the only strings allowed to reach logs.
REASON_MISSING = "missing"
REASON_CORRUPT = "corrupt"
REASON_PERMISSIONS = "permissions"
REASON_TORN = "torn"

_MAX_SNAPSHOT_ATTEMPTS = 3


class StoreUnavailable(Exception):
    """The store cannot be trusted; every authenticated route must fail closed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class KeyRecord:
    id: str
    label: str
    admin: bool
    require_both: bool
    created: str
    expires_at: str | None
    revoked: bool
    bearer_sha256: str
    header_name: str
    header_value_sha256: str

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "admin": self.admin,
            "require_both": self.require_both,
            "created": self.created,
            "expires_at": self.expires_at,
            "revoked": self.revoked,
            "bearer_sha256": self.bearer_sha256,
            "header_name": self.header_name,
            "header_value_sha256": self.header_value_sha256,
        }

    @staticmethod
    def from_json(value: object) -> KeyRecord:
        if not isinstance(value, dict):
            raise StoreUnavailable(REASON_CORRUPT)

        if set(value) != _RECORD_KEYS:
            raise StoreUnavailable(REASON_CORRUPT)

        record = KeyRecord(
            id=_text(value["id"]),
            label=_text(value["label"]),
            admin=_flag(value["admin"]),
            require_both=_flag(value["require_both"]),
            created=_text(value["created"]),
            expires_at=_text_or_none(value["expires_at"]),
            revoked=_flag(value["revoked"]),
            bearer_sha256=_digest(value["bearer_sha256"]),
            header_name=_header_name(value["header_name"]),
            header_value_sha256=_digest(value["header_value_sha256"]),
        )

        if record.admin and not record.require_both:
            raise StoreUnavailable(REASON_CORRUPT)

        return record


def hash_secret(value: str) -> str:
    """Hash one credential value; only the digest is ever persisted."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class KeyStore:
    """Atomic multi-writer access to one keys.json document."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def read(self) -> list[KeyRecord]:
        """Return the validated record list from one consistent snapshot."""

        return list(_read_snapshot(self._path))

    def mutate(self, transform: Callable[[list[KeyRecord]], list[KeyRecord]]) -> list[KeyRecord]:
        """Apply ``transform`` to the current records under the writer lock.

        A missing store starts as an empty record list so ``import-admin`` can
        bootstrap it; gateway-side fail-closed on missing is enforced by
        :meth:`KeyStoreReader.load`, not here.
        """

        with _WriterLock(self._lock_path):
            records = transform(list(_read_snapshot(self._path)))
            # Write-path strict round-trip: whatever mutate accepts must be
            # exactly what the reader parses. Without this, one bad field
            # (e.g. an empty label) writes a store this implementation can
            # never read back — a permanent self-DoS. Read hot path stays
            # single-pass; only the writer pays the extra validation.
            result = _validate_records(
                [KeyRecord.from_json(record.to_json()) for record in records]
            )
            _atomic_write(self._path, _serialize(result))
            return result

    @property
    def _lock_path(self) -> Path:
        return self._path.with_name(f"{self._path.name}.lock")


class KeyStoreReader:
    """Cached gateway-side reader keyed on (st_dev, st_ino, st_mtime_ns, st_size)."""

    def __init__(self, path: str | Path) -> None:
        self._store = KeyStore(path)
        self._cache_key: tuple[int, int, int, int] | None = None
        self._cache: tuple[KeyRecord, ...] = ()

    @property
    def path(self) -> Path:
        return self._store.path

    def load(self) -> tuple[KeyRecord, ...]:
        # open+fstat on every call (plan §2.1 read protocol): the cache key is
        # only trusted after the path itself passed O_NOFOLLOW and the
        # regular-file/mode/owner checks, so a runtime swap of the store to a
        # symlink cannot hit the cache of a previously valid read.
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError as exc:
            raise StoreUnavailable(REASON_MISSING) from exc
        except OSError as exc:
            raise StoreUnavailable(REASON_PERMISSIONS) from exc

        with os.fdopen(fd, "rb") as handle:
            try:
                info = os.fstat(handle.fileno())
            except OSError as exc:
                raise StoreUnavailable(REASON_CORRUPT) from exc

        _check_file_stat(info)
        cache_key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)

        if self._cache_key == cache_key:
            return self._cache

        records = tuple(_read_snapshot(self.path, require_existing=True))
        self._cache_key = cache_key
        self._cache = records
        return records


class _WriterLock:
    """Exclusive advisory flock on a stable side lock file.

    Locking the store file itself would be wrong: os.replace swaps its inode,
    so a second writer could flock the displaced inode and both writers could
    proceed at once. The side lock never changes inode for a given path.
    """

    def __init__(self, lock_path: Path) -> None:
        self._lock_path = lock_path
        self._file: TextIO | None = None

    def __enter__(self) -> _WriterLock:
        lock_path = self._lock_path
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            # O_NOFOLLOW: the lock must be a real file we own, never a symlink
            # an attacker (or a stale temp) redirects to another inode — a
            # redirected lock is no lock at all.
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise StoreUnavailable(REASON_PERMISSIONS) from exc

        try:
            info = os.fstat(fd)

            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise StoreUnavailable(REASON_PERMISSIONS)

            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self._file = os.fdopen(fd, "r+")
        return self

    def __exit__(self, *exc_info: object) -> None:
        file = self._file
        self._file = None
        if file is not None:
            file.close()


def _read_snapshot(path: Path, *, require_existing: bool = False) -> tuple[KeyRecord, ...]:
    last_reason = REASON_TORN

    for _ in range(_MAX_SNAPSHOT_ATTEMPTS):
        try:
            # O_NOFOLLOW: the store must be the file itself, never a symlink
            # pointing at content someone else controls.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError as exc:
            if require_existing:
                raise StoreUnavailable(REASON_MISSING) from exc
            return ()
        except OSError as exc:
            # ELOOP (symlink) and every other open failure fail closed.
            raise StoreUnavailable(REASON_PERMISSIONS) from exc

        with os.fdopen(fd, "rb") as handle:
            try:
                before = os.fstat(handle.fileno())
                data = handle.read()
                after = os.fstat(handle.fileno())
            except OSError:
                raise StoreUnavailable(REASON_CORRUPT) from None

        before_key = (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size)
        after_key = (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size)

        if before_key != after_key:
            continue

        _check_file_stat(before)

        try:
            return _parse(data)
        except StoreUnavailable as exc:
            # A torn read can also surface as invalid JSON; retry once on a
            # fresh snapshot before declaring the store corrupt.
            last_reason = exc.reason
            time.sleep(0.01)

    raise StoreUnavailable(last_reason)


def _check_file_stat(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise StoreUnavailable(REASON_PERMISSIONS)

    mode = stat.S_IMODE(info.st_mode)

    if mode not in (0o600, 0o400):
        raise StoreUnavailable(REASON_PERMISSIONS)

    if info.st_uid != os.geteuid():
        raise StoreUnavailable(REASON_PERMISSIONS)


def _serialize(records: list[KeyRecord]) -> bytes:
    document = {
        "schema_version": SCHEMA_VERSION,
        "keys": [record.to_json() for record in records],
    }
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _parse(data: bytes) -> tuple[KeyRecord, ...]:
    try:
        document = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise StoreUnavailable(REASON_CORRUPT) from exc

    if not isinstance(document, dict):
        raise StoreUnavailable(REASON_CORRUPT)

    if set(document) != {"schema_version", "keys"}:
        raise StoreUnavailable(REASON_CORRUPT)

    if document["schema_version"] != SCHEMA_VERSION:
        raise StoreUnavailable(REASON_CORRUPT)

    raw_keys = document["keys"]

    if not isinstance(raw_keys, list):
        raise StoreUnavailable(REASON_CORRUPT)

    return tuple(_validate_records([KeyRecord.from_json(item) for item in raw_keys]))


def _validate_records(records: list[KeyRecord]) -> list[KeyRecord]:
    ids = [record.id for record in records]

    if len(set(ids)) != len(ids):
        raise StoreUnavailable(REASON_CORRUPT)

    names = [record.header_name.lower() for record in records]

    if len(set(names)) != len(names):
        raise StoreUnavailable(REASON_CORRUPT)

    return records


def _atomic_write(path: Path, payload: bytes) -> None:
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)

    fd, temp_name = tempfile.mkstemp(dir=directory, prefix=f".{path.name}.", suffix=".tmp")

    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

        info = os.stat(temp_name)

        if stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise StoreUnavailable(REASON_PERMISSIONS)

        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise

    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise StoreUnavailable(REASON_CORRUPT)
    return value


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    return _text(value)


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise StoreUnavailable(REASON_CORRUPT)
    return value


def _digest(value: object) -> str:
    if not isinstance(value, str) or _HEX64_PATTERN.fullmatch(value) is None:
        raise StoreUnavailable(REASON_CORRUPT)
    return value


def _header_name(value: object) -> str:
    if not isinstance(value, str) or _TOKEN_PATTERN.fullmatch(value) is None:
        raise StoreUnavailable(REASON_CORRUPT)
    return value
