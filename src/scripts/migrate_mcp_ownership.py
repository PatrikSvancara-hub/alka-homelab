"""MCP ownership migration — raw Bearer token owners → OWU ``user_id``.

F-T1-02 remediation (K4/K5/K6 of ``notes/implementation-plan.md``).

Authority for the ``token → user_id`` mapping is OWU's ``api_key``
table, exported beforehand by the operator runbook (expired rows
included — expiry never rewrites historical ownership). This tool never
connects to OWU itself; it consumes an injected mapping file so the
production blast radius stays a single Postgres target.

Modes (mutually exclusive): ``--dry-run``, ``--apply``, ``--verify``,
``--rollback`` (with ``--undo-file``).

Safety contract:

  * Explicit target confirmation: ``--confirm-db`` must equal
    ``current_database()`` of the registry URL.
  * NO-GO semantics: any unmappable owner or any post-map collision on
    ``(user_id, operation, idempotency_key)`` aborts apply with exit 2.
    Never an admin fallback, never silent retention of token owners.
  * ``cli:<session_id>`` and already-normalized user ids are kept.
  * ``cli_session_prefs`` is INVENTORIED (counts only) but not migrated;
  * Row-level undo journal written OUTSIDE the repository, encrypted
    with a key derived from ``--undo-key`` (Fernet/PBKDF2). Many-to-one
    merges are only reversible through it.
  * Output is counts and safe identifiers only — raw tokens never
    appear in stdout, logs, or the undo journal (undo stores the old
    owner value only inside the encrypted payload).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

MIGRATED_TABLES: tuple[str, ...] = (
    "cli_session_projects",
    "cli_session_tasks",
    "cli_session_registry_events",
    "cli_session_command_receipts",
    "cli_session_task_dependencies",
)
INVENTORY_ONLY_TABLES: tuple[str, ...] = ("cli_session_prefs",)

PK_COLUMNS: dict[str, tuple[str, ...]] = {
    "cli_session_projects": ("id",),
    "cli_session_tasks": ("id",),
    "cli_session_registry_events": ("id",),
    "cli_session_command_receipts": ("id",),
    "cli_session_task_dependencies": ("task_id", "depends_on_task_id"),
}

_ADVISORY_LOCK_KEY = 72_616_001
_LOCK_TIMEOUT_S = 5
_LEGACY_CLI_PREFIX = "cli:"


@dataclass
class Inventory:
    """Per-table classification counts — never raw values."""

    per_table: dict[str, dict[str, int]] = field(default_factory=dict)
    unmappable_total: int = 0
    map_total: int = 0
    keep_total: int = 0
    prefs_token_rows: int = 0
    prefs_total: int = 0

    @property
    def go(self) -> bool:
        return self.unmappable_total == 0


@dataclass
class CollisionReport:
    receipts_collisions: int = 0

    @property
    def go(self) -> bool:
        return self.receipts_collisions == 0


def classify(
    owner: str,
    mapping: dict[str, str],
    valid_user_ids: set[str],
) -> tuple[str, str | None]:
    """Return ``(kind, target)`` with kind in keep|map|unmappable."""
    if owner in mapping:
        return "map", mapping[owner]
    if owner in valid_user_ids:
        return "keep", None
    if owner.startswith(_LEGACY_CLI_PREFIX):
        return "keep", None
    return "unmappable", None


def load_mapping(mapping_file: Path) -> tuple[dict[str, str], set[str]]:
    """``{token: user_id}`` JSON + the derived set of valid user ids."""
    raw = json.loads(mapping_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        raise ValueError("mapping file must be a JSON object of token→user_id strings")
    return raw, set(raw.values())


async def _current_database(conn: Any, *, is_postgres: bool) -> str:
    if not is_postgres:
        return "sqlite"
    return str((await conn.execute(text("SELECT current_database()"))).scalar())


async def build_inventory(
    session_factory: async_sessionmaker,
    mapping: dict[str, str],
    valid_user_ids: set[str],
) -> Inventory:
    inv = Inventory()
    async with session_factory() as session:
        for table in MIGRATED_TABLES:
            rows = (await session.execute(text(f"SELECT user_id FROM {table}"))).scalars().all()
            counts = {"total": len(rows), "keep": 0, "map": 0, "unmappable": 0}
            for owner in rows:
                kind, _ = classify(str(owner), mapping, valid_user_ids)
                counts[kind] += 1
            inv.per_table[table] = counts
            inv.keep_total += counts["keep"]
            inv.map_total += counts["map"]
            inv.unmappable_total += counts["unmappable"]
        prefs_rows = (
            (await session.execute(text("SELECT user_id FROM cli_session_prefs"))).scalars().all()
        )
        inv.prefs_total = len(prefs_rows)
        inv.prefs_token_rows = sum(
            1 for owner in prefs_rows if classify(str(owner), mapping, valid_user_ids)[0] != "keep"
        )
    return inv


async def check_collisions(
    session_factory: async_sessionmaker,
    mapping: dict[str, str],
) -> CollisionReport:
    """Post-map duplicates on the receipts unique key (dry, SELECT-only)."""
    report = CollisionReport()
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT user_id, operation, idempotency_key FROM cli_session_command_receipts")
            )
        ).all()
    seen: dict[tuple[str, str, str], str] = {}
    for owner, operation, idem in rows:
        target = mapping.get(str(owner), str(owner))
        key = (target, str(operation), str(idem))
        if key in seen:
            report.receipts_collisions += 1
        else:
            seen[key] = target
    return report


def _undo_key(key: str) -> bytes:
    from base64 import urlsafe_b64encode

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    salt = b"alka-mcp-ownership-undo-v1"
    dk = PBKDF2HMAC(hashes.SHA256(), length=32, salt=salt, iterations=600_000).derive(
        key.encode("utf-8")
    )
    return urlsafe_b64encode(dk)


def _encrypt_undo(entries: list[dict[str, Any]], key: str) -> bytes:
    from cryptography.fernet import Fernet

    return Fernet(_undo_key(key)).encrypt(json.dumps(entries).encode("utf-8"))


def _decrypt_undo(data: bytes, key: str) -> list[dict[str, Any]]:
    from cryptography.fernet import Fernet

    f = Fernet(_undo_key(key))
    return json.loads(f.decrypt(data).decode("utf-8"))


class UndoJournalError(RuntimeError):
    """Undo journal failed schema validation — no SQL was attempted."""


def _validate_undo_entries(entries: Any) -> list[dict[str, Any]]:
    """Fail-closed schema gate between decryption and any SQL (F2/F3).

    Fernet proves provenance, not safety: the whole batch must match the
    migration schema before a single statement is built, because table
    names and PK column names flow into the SQL text (PK *values* stay
    bound parameters). Column ORDER is taken from ``PK_COLUMNS``, never
    from JSON key order. Error messages carry the entry index and the
    failing category only — never owner values or journal content.

    Field contract (Alka #112 decision): ``new`` is MANDATORY — the only
    writer this tool has ever had always emitted it, so a journal without
    it is hand-edited or corrupt and must fail closed. Its value may be
    any string, including ``""``: the rollback owner guard compares it
    verbatim, so no entry is ever restored unguarded.
    """
    if not isinstance(entries, list):
        raise UndoJournalError("undo journal malformed: root is not a list")
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise UndoJournalError(f"undo journal entry {i} malformed: not an object")
        table = entry.get("table")
        if not isinstance(table, str) or table not in MIGRATED_TABLES:
            raise UndoJournalError(f"undo journal entry {i} invalid: table not in allowlist")
        pk = entry.get("pk")
        if not isinstance(pk, dict):
            raise UndoJournalError(f"undo journal entry {i} invalid: pk not an object")
        if set(pk) != set(PK_COLUMNS[table]):
            raise UndoJournalError(f"undo journal entry {i} invalid: pk columns mismatch")
        for owner_field in ("old_user_id", "new"):
            if not isinstance(entry.get(owner_field), str):
                raise UndoJournalError(
                    f"undo journal entry {i} invalid: owner field '{owner_field}' "
                    "missing or not a string"
                )
    return entries


def _validate_undo_path(path: Path, repo_root: Path) -> None:
    resolved = path.resolve()
    if repo_root in resolved.parents or resolved == repo_root:
        raise ValueError("undo file must live OUTSIDE the repository")


def _write_undo_atomic(payload: bytes, undo_path: Path) -> None:
    """Exclusive atomic undo write — never truncates or races an existing
    journal: tmp is O_EXCL, publication is os.link (atomic, fails if the
    final path appeared meanwhile), never os.replace."""
    tmp_path = undo_path.with_name(undo_path.name + ".tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.link(tmp_path, undo_path)
        dir_fd = os.open(str(undo_path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        tmp_path.unlink(missing_ok=True)


async def apply_migration(
    session_factory: async_sessionmaker,
    mapping: dict[str, str],
    valid_user_ids: set[str],
    undo_key: str,
    undo_path: Path,
    repo_root: Path,
    *,
    is_postgres: bool,
) -> tuple[int, list[dict[str, Any]]]:
    """Undo-first transactional apply. Returns (changed_rows, undo_entries).

    Ordering is load-bearing: the encrypted journal is committed to disk
    BEFORE any UPDATE, so a failed encryption/write leaves the DB
    untouched, and a failed transaction leaves a (harmless) journal.
    """
    _validate_undo_path(undo_path, repo_root)
    undo_path.parent.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    async with session_factory() as session:
        for table in MIGRATED_TABLES:
            pk_cols = PK_COLUMNS[table]
            cols = ", ".join(pk_cols)
            rows = (await session.execute(text(f"SELECT {cols}, user_id FROM {table}"))).all()
            for row in rows:
                owner = str(row[-1])
                kind, target = classify(owner, mapping, valid_user_ids)
                if kind != "map" or target is None:
                    continue
                pk = {col: row[i] for i, col in enumerate(pk_cols)}
                entries.append({"table": table, "pk": pk, "old_user_id": owner, "new": target})

    if not entries:
        return 0, []

    payload = _encrypt_undo(entries, undo_key)
    _write_undo_atomic(payload, undo_path)

    changed = 0
    async with session_factory() as session:
        async with session.begin():
            conn = await session.connection()
            if is_postgres:
                await conn.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT_S}s'"))
                await conn.execute(
                    text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}
                )
            for entry in entries:
                table = entry["table"]
                entry_pk: dict[str, Any] = dict(entry["pk"])
                where = " AND ".join(f"{col} = :pk_{col}" for col in entry_pk)
                params = {
                    "new": entry["new"],
                    "old": entry["old_user_id"],
                    **{f"pk_{c}": v for c, v in entry_pk.items()},
                }
                result = await session.execute(
                    text(f"UPDATE {table} SET user_id = :new WHERE {where} AND user_id = :old"),
                    params,
                )
                if int(result.rowcount or 0) != 1:
                    raise RuntimeError(
                        f"row drift on {table} (owner changed after planning) — rolled back"
                    )
                changed += 1
    for entry in entries:
        entry.pop("new", None)
    return changed, entries


async def rollback_migration(
    session_factory: async_sessionmaker,
    undo_path: Path,
    undo_key: str,
) -> tuple[int, int]:
    from cryptography.fernet import InvalidToken

    try:
        entries = _decrypt_undo(undo_path.read_bytes(), undo_key)
    except (InvalidToken, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UndoJournalError(
            f"undo journal unreadable ({type(exc).__name__}) — wrong key or corrupt file"
        ) from exc
    entries = _validate_undo_entries(entries)
    restored = 0
    async with session_factory() as session:
        async with session.begin():
            for entry in entries:
                table: str = entry["table"]
                pk_cols = list(PK_COLUMNS[table])
                where = " AND ".join(f"{col} = :pk_{col}" for col in pk_cols)
                current = (
                    await session.execute(
                        text(f"SELECT user_id FROM {table} WHERE {where}"),
                        {f"pk_{c}": entry["pk"][c] for c in pk_cols},
                    )
                ).scalar()
                if current != entry["new"]:
                    raise RuntimeError(f"rollback drift on {table} — entire rollback aborted")
            for entry in entries:
                table = entry["table"]
                pk_cols = list(PK_COLUMNS[table])
                where = " AND ".join(f"{col} = :pk_{col}" for col in pk_cols)
                params = {
                    "old": entry["old_user_id"],
                    "expected": entry["new"],
                    **{f"pk_{c}": entry["pk"][c] for c in pk_cols},
                }
                result = await session.execute(
                    text(
                        f"UPDATE {table} SET user_id = :old WHERE {where} AND user_id = :expected"
                    ),
                    params,
                )
                if int(result.rowcount or 0) != 1:
                    raise RuntimeError(f"rollback rowcount drift on {table} — aborted")
                restored += 1
    return restored, 0


async def verify_migration(
    session_factory: async_sessionmaker,
    mapping: dict[str, str],
    valid_user_ids: set[str],
) -> bool:
    inv = await build_inventory(session_factory, mapping, valid_user_ids)
    return inv.map_total == 0 and inv.unmappable_total == 0


def _make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--registry-url", required=True, help="SQLAlchemy async URL of the registry DB"
    )
    parser.add_argument(
        "--mapping-file", type=Path, required=True, help="JSON {token: user_id} from OWU api_key"
    )
    parser.add_argument(
        "--confirm-db", required=True, help="must equal current_database() of the target"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    parser.add_argument(
        "--undo-file", type=Path, help="encrypted undo journal (apply: target, rollback: source)"
    )
    parser.add_argument(
        "--undo-key-env", default="MCP_MIGRATION_UNDO_KEY", help="env var holding the undo key"
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--interactive-key", action="store_true", help="prompt for the undo key instead of env"
    )
    args = parser.parse_args(argv)

    mapping, valid_user_ids = load_mapping(args.mapping_file)
    engine = _make_engine(args.registry_url)
    factory = async_sessionmaker(engine)
    is_postgres = args.registry_url.startswith("postgresql")

    from sqlalchemy.exc import SQLAlchemyError

    commit_state = "pre-commit"
    try:
        async with factory() as session:
            actual_db = await _current_database(session, is_postgres=is_postgres)
        if actual_db != args.confirm_db:
            print(f"NO-GO: target database is {actual_db!r}, --confirm-db said {args.confirm_db!r}")
            return 2

        if args.dry_run or args.apply:
            inv = await build_inventory(factory, mapping, valid_user_ids)
            col = await check_collisions(factory, mapping)
            print(
                json.dumps(
                    {
                        "inventory": inv.per_table,
                        "prefs_total": inv.prefs_total,
                        "prefs_non_keep_rows": inv.prefs_token_rows,
                        "receipts_collisions": col.receipts_collisions,
                    },
                    sort_keys=True,
                )
            )
            if not inv.go:
                print(f"NO-GO: {inv.unmappable_total} unmappable owner rows (never auto-assigned)")
                return 2
            if not col.go:
                print(
                    f"NO-GO: {col.receipts_collisions} post-map receipt collisions "
                    "(nothing deleted)"
                )
                return 2
            if args.dry_run:
                print(f"DRY-RUN GO: {inv.map_total} rows would migrate")
                return 0
            if args.undo_file is None:
                print("NO-GO: --apply requires --undo-file outside the repo")
                return 2
            if args.interactive_key:
                undo_key = getpass.getpass("undo key: ")
            else:
                undo_key = os.environ.get(args.undo_key_env, "")
            if not undo_key:
                print(f"NO-GO: undo key missing (env {args.undo_key_env})")
                return 2
            try:
                changed, _ = await apply_migration(
                    factory,
                    mapping,
                    valid_user_ids,
                    undo_key,
                    args.undo_file,
                    args.repo_root,
                    is_postgres=is_postgres,
                )
            except ValueError as exc:
                print(f"NO-GO: {exc}")
                return 2
            commit_state = "committed"
            print(f"APPLIED: {changed} rows migrated (undo journal written)")
            inv2 = await build_inventory(factory, mapping, valid_user_ids)
            print(f"POST: map={inv2.map_total} unmappable={inv2.unmappable_total}")
            return 0 if inv2.map_total == 0 and inv2.unmappable_total == 0 else 2

        if args.verify:
            ok = await verify_migration(factory, mapping, valid_user_ids)
            print("VERIFY OK" if ok else "VERIFY FAILED: token-like owners remain")
            return 0 if ok else 2

        if args.rollback:
            if args.undo_file is None:
                print("NO-GO: --rollback requires --undo-file")
                return 2
            if args.interactive_key:
                undo_key = getpass.getpass("undo key: ")
            else:
                undo_key = os.environ.get(args.undo_key_env, "")
            if not undo_key:
                print(f"NO-GO: undo key missing (env {args.undo_key_env})")
                return 2
            try:
                restored, skipped = await rollback_migration(factory, args.undo_file, undo_key)
            except UndoJournalError as exc:
                print(f"NO-GO: {exc}")
                return 2
            if skipped:
                print(
                    f"NO-GO: PARTIAL rollback — {restored} restored, {skipped} drifted "
                    "(inconsistent ownership; escalate, do not resume traffic)"
                )
                return 2
            print(f"ROLLBACK: {restored} rows restored")
            return 0
    except (SQLAlchemyError, RuntimeError) as exc:
        if commit_state == "committed":
            print(
                f"WARNING: apply COMMITTED, post-check failed ({type(exc).__name__}) "
                "— run --verify before exposing the API"
            )
            return 2
        print(
            f"CRITICAL: database error ({type(exc).__name__}) — commit state "
            "UNKNOWN; do NOT resume traffic; run --verify after DB is reachable"
        )
        return 2
    finally:
        await engine.dispose()
    return 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
