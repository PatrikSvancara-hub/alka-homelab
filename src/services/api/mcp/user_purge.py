"""Reconciliation + purge core for MCP rows owned by deleted OWU users.

Service/repository layer behind the ``src/scripts/cleanup_deleted_users.py``
CLI adapter (templates layering: the script parses arguments and prints;
everything that classifies identities, reads the registry or mutates rows
lives here). The safety contract (fail-closed classification, drift-bound
approval, advisory-lock transaction, output hygiene) is documented in the
CLI module docstring and enforced here.

Bounds (#129 BATR2/C2/C3): every identity read STREAMS instead of
materializing whole tables via ``.all()`` (the old 30+ MiB double-buffer
vector), and DELETEs are chunked so bind-parameter lists stay bounded.
These are resource-EFFICIENCY measures only — no input is refused for its
size (size caps on stores are not a defense,
an agent can read and send anything anyway).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import async_sessionmaker

UUID4_PATTERN = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z"
)

CLEANED_TABLES: tuple[str, ...] = (
    "cli_session_task_dependencies",
    "cli_session_registry_events",
    "cli_session_command_receipts",
    "cli_session_prefs",
    "cli_session_tasks",
    "cli_session_projects",
)

_ADVISORY_LOCK_KEY = 72_616_001
_LEGACY_CLI_PREFIX = "cli:"
_TOKEN_PREFIX = "sk-"

DELETE_BATCH_OWNERS = 500

OwnerKind = Literal["alive", "token_alive", "ghost", "token_ghost", "ambiguous"]


class NoGoError(Exception):
    """Self-authored, sanitized abort reason — safe to print verbatim.

    Only uuid-shaped ids, counts and fixed text may enter this message.
    Anything else must go through the type-only generic handler."""


@dataclass
class OwuState:
    """Live OWU identity snapshot — never printed raw."""

    users: set[str] = field(default_factory=set)
    keys: dict[str, str] = field(default_factory=dict)
    key_owner_counts: dict[str, int] = field(default_factory=dict)
    null_key_rows: int = 0


def _is_provable_ghost(value: str, state: OwuState) -> bool:
    """A value is a provably-dead OWU identity only if it is a canonical
    lowercase uuid4 (module-level ``UUID4_PATTERN``) and absent from both
    current users and known keys.
    Anything else (legacy strings, blanks, ``cli:``, token-shaped values) is
    not attributable and must never be purged."""
    return (
        bool(UUID4_PATTERN.fullmatch(value or ""))
        and value not in state.users
        and value not in state.keys
    )


def classify_owner(owner: str, state: OwuState) -> tuple[OwnerKind, str | None]:
    """``(kind, ghost_user_id_or_None)``. Fail-closed: a token only produces
    ``token_ghost`` when its mapping target is ITSELF a provable ghost — a
    target that is a live user, another token, a ``cli:`` id or anything
    non-uuid4 makes the row ambiguous instead (no identity chaining)."""
    if owner in state.users:
        return "alive", None
    if owner in state.keys:
        target = state.keys[owner]
        if target in state.users:
            return "token_alive", None
        if _is_provable_ghost(target, state):
            return "token_ghost", target
        return "ambiguous", None
    if _is_provable_ghost(owner, state):
        return "ghost", owner
    return "ambiguous", None


def mask_owner(owner: str) -> str:
    """Printable identifier that can never leak a raw token."""
    if owner.startswith(_TOKEN_PREFIX):
        digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:12]
        return f"sk-***{digest}"
    if not owner.strip():
        return "<empty>"
    if not UUID4_PATTERN.fullmatch(owner):
        return f"unattributed:{hashlib.sha256(owner.encode('utf-8')).hexdigest()[:12]}"
    return owner


@dataclass
class GhostBucket:
    """Everything proven to belong to one dead OWU user."""

    user_id: str
    tokens: set[str] = field(default_factory=set)
    per_table: dict[str, int] = field(default_factory=dict)
    api_key_rows: int = 0

    @property
    def owners(self) -> set[str]:
        return {self.user_id, *self.tokens}

    @property
    def total_rows(self) -> int:
        return sum(self.per_table.values())


@dataclass
class ReconcileReport:
    ghosts: dict[str, GhostBucket] = field(default_factory=dict)
    api_key_only_orphans: dict[str, int] = field(default_factory=dict)
    ambiguous_rows: dict[str, int] = field(default_factory=dict)
    ambiguous_samples: list[str] = field(default_factory=list)
    anomalies: dict[str, int] = field(default_factory=dict)
    alive_rows: int = 0
    deleted_per_table: dict[str, int] = field(default_factory=dict)
    deleted_api_key_rows: int = 0

    @property
    def target_owners(self) -> set[str]:
        owners: set[str] = set()
        for bucket in self.ghosts.values():
            owners |= bucket.owners
        return owners

    @property
    def purge_ids(self) -> set[str]:
        """The operator-approvable identity set (uuid4 ghosts + orphans)."""
        return set(self.ghosts) | set(self.api_key_only_orphans)

    @property
    def go(self) -> bool:
        return not any(self.anomalies.values())


async def load_owu_state(session: Any) -> OwuState:
    """Streamed identity snapshot (C2: bounded memory per row, no bulk
    ``.all()`` materialization).

    A single streaming pass over ``api_key`` fills the token map, the
    per-owner counts and the NULL-owner tally — one query, no second
    materialization (C3).
    """
    state = OwuState()
    users_result = await session.stream(text('SELECT id FROM "user"'))
    async for (user_id,) in users_result:
        state.users.add(str(user_id))

    keys_result = await session.stream(text('SELECT "key", user_id FROM api_key'))
    async for key, user_id in keys_result:
        if user_id is None:
            state.null_key_rows += 1
            continue
        state.keys[str(key)] = str(user_id)
        owner = str(user_id)
        state.key_owner_counts[owner] = state.key_owner_counts.get(owner, 0) + 1

    return state


async def reconcile(session: Any, state: OwuState) -> ReconcileReport:
    """Reconciliation against an ALREADY-LOADED identity snapshot, on the
    caller's session (so apply can run it inside the write transaction).
    Counts and masked ids only — raw tokens are held in memory solely for
    classification and never printed."""
    report = ReconcileReport()
    for table in CLEANED_TABLES:
        owner_counts_sql = f"SELECT user_id, COUNT(*) FROM {table} GROUP BY user_id"
        table_result = await session.stream(text(owner_counts_sql))
        async for owner, count in table_result:
            kind, ghost = classify_owner(str(owner), state)
            if kind in ("alive", "token_alive"):
                report.alive_rows += int(count)
            elif kind in ("ghost", "token_ghost"):
                assert ghost is not None
                bucket = report.ghosts.setdefault(ghost, GhostBucket(user_id=ghost))
                bucket.per_table[table] = bucket.per_table.get(table, 0) + int(count)
                if kind == "token_ghost":
                    bucket.tokens.add(str(owner))
            else:
                report.ambiguous_rows[table] = report.ambiguous_rows.get(table, 0) + int(count)
                if len(report.ambiguous_samples) < 10:
                    report.ambiguous_samples.append(f"{table}:{mask_owner(str(owner))}")

    for owner, count in state.key_owner_counts.items():
        if owner in state.users:
            continue
        if UUID4_PATTERN.fullmatch(owner):
            if owner in report.ghosts:
                report.ghosts[owner].api_key_rows += int(count)
            else:
                report.api_key_only_orphans[owner] = report.api_key_only_orphans.get(
                    owner, 0
                ) + int(count)
        else:
            report.ambiguous_rows["api_key(unattributed_owner)"] = report.ambiguous_rows.get(
                "api_key(unattributed_owner)", 0
            ) + int(count)
            if len(report.ambiguous_samples) < 10:
                report.ambiguous_samples.append(f"api_key:{mask_owner(owner)}")

    if state.null_key_rows:
        report.ambiguous_rows["api_key(null_owner)"] = state.null_key_rows

    targets = sorted(report.target_owners)
    if targets:
        report.anomalies = await _check_cross_owner_anomalies(session, targets)
    return report


async def build_report(session_factory: async_sessionmaker) -> ReconcileReport:
    """Read-only reconciliation on a fresh session + fresh OWU state."""
    async with session_factory() as session:
        state = await load_owu_state(session)
        return await reconcile(session, state)


async def _check_cross_owner_anomalies(session: Any, targets: list[str]) -> dict[str, int]:
    """Rows of SURVIVING users that reference rows being purged. Deleting the
    targets would CASCADE onto them (dependencies: task edges AND the
    project CASCADE) or SET NULL their project link (tasks) — silent damage
    to a live account. Fail closed.

    The owner set is MATERIALIZED into a session-scoped temp table instead
    of bind-expanded (C3, #132 review): an expanding ``IN :scope`` grows the
    driver's parameter list with the number of ghosts, so a large — but
    perfectly valid — reconciliation would die on the parameter limit
    (SQLite repeats positional params per reference; asyncpg rejects more
    than 32767 query arguments). The temp table keeps the EXACT whole-set semantics (a survivor
    referencing a purged row in ANY part of the set is still caught), needs
    no chunking gymnastics, and refuses nothing for its size — the set is
    bounded by the rows being deleted, which is exactly what the deletes
    already touch."""
    await session.execute(text("CREATE TEMP TABLE IF NOT EXISTS _purge_targets (user_id TEXT)"))
    await session.execute(text("DELETE FROM _purge_targets"))
    await session.execute(
        text("INSERT INTO _purge_targets (user_id) VALUES (:u)"),
        [{"u": owner} for owner in targets],
    )
    deps = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM cli_session_task_dependencies d "
                "WHERE NOT EXISTS (SELECT 1 FROM _purge_targets s WHERE s.user_id = d.user_id) "
                "AND (d.task_id IN (SELECT id FROM cli_session_tasks "
                "WHERE user_id IN (SELECT user_id FROM _purge_targets)) "
                "OR d.depends_on_task_id IN (SELECT id FROM cli_session_tasks "
                "WHERE user_id IN (SELECT user_id FROM _purge_targets)) "
                "OR d.project_id IN (SELECT id FROM cli_session_projects "
                "WHERE user_id IN (SELECT user_id FROM _purge_targets)))"
            )
        )
    ).scalar()
    tasks = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM cli_session_tasks t "
                "WHERE NOT EXISTS (SELECT 1 FROM _purge_targets s WHERE s.user_id = t.user_id) "
                "AND t.project_id IN (SELECT id FROM cli_session_projects "
                "WHERE user_id IN (SELECT user_id FROM _purge_targets))"
            )
        )
    ).scalar()
    await session.execute(text("DROP TABLE IF EXISTS _purge_targets"))
    anomalies = {
        "dependencies_foreign_rows": int(deps or 0),
        "tasks_foreign_rows": int(tasks or 0),
    }
    return {k: v for k, v in anomalies.items() if v}


def _owner_chunks(values: list[str]) -> Iterator[list[str]]:
    for start in range(0, len(values), DELETE_BATCH_OWNERS):
        yield values[start : start + DELETE_BATCH_OWNERS]


async def apply_purge(
    session_factory: async_sessionmaker, *, is_postgres: bool, approved: frozenset[str]
) -> ReconcileReport:
    """Purge ONLY the approved ghost ids, from a plan rebuilt inside the
    write transaction.

    Raises NoGoError (transaction rolled back, nothing deleted) when: no
    approval given, anomalies present, or the freshly-found purge set differs
    from the approved set in any way (plan drift)."""
    if not approved:
        raise NoGoError("apply requires --confirm-ghosts with the operator-approved ids")

    async with session_factory() as session:
        async with session.begin():
            if is_postgres:
                got = (
                    await session.execute(
                        text("SELECT pg_try_advisory_xact_lock(:k)"),
                        {"k": _ADVISORY_LOCK_KEY},
                    )
                ).scalar()
                if not got:
                    raise NoGoError("advisory lock busy — another migration/apply is running")
            state = await load_owu_state(session)
            report = await reconcile(session, state)
            if not report.go:
                raise NoGoError(f"cross-owner anomalies: {report.anomalies}")
            found = report.purge_ids
            if found != set(approved):
                missing = sorted(mask_owner(v) for v in set(approved) - found)
                extra = sorted(mask_owner(v) for v in found - set(approved))
                raise NoGoError(
                    f"plan drift since approval — nothing deleted "
                    f"(approved-but-gone={missing or '[]'} newly-found={extra or '[]'})"
                )
            all_owners = sorted(report.target_owners)
            for table in CLEANED_TABLES:
                delete_sql = f"DELETE FROM {table} WHERE user_id IN :scope"
                for chunk in _owner_chunks(all_owners):
                    result = await session.execute(
                        text(delete_sql).bindparams(bindparam("scope", expanding=True)),
                        {"scope": chunk},
                    )
                    report.deleted_per_table[table] = report.deleted_per_table.get(table, 0) + int(
                        result.rowcount
                    )
            for chunk in _owner_chunks(sorted(report.purge_ids)):
                result = await session.execute(
                    text("DELETE FROM api_key WHERE user_id IN :scope").bindparams(
                        bindparam("scope", expanding=True)
                    ),
                    {"scope": chunk},
                )
                report.deleted_api_key_rows += int(result.rowcount)
    return report


async def verify_purge(session_factory: async_sessionmaker) -> ReconcileReport:
    """Re-reconcile: ghost buckets and attributable orphan api_key rows must
    be gone. Ambiguous rows are out of scope and never fail verification.
    NOTE: this certifies the moment of the check — already-authenticated MCP
    requests can still finish after key revocation; a quiet re-report is the
    final word."""
    return await build_report(session_factory)
