#!/usr/bin/env python3
# =============================================================================
# mlx/mlx-keys.py
#
# Operator CLI for the MLX gateway API key store (mlx/keys.json). The only
# mutation path: there is deliberately no admin HTTP endpoint. Every mutation
# runs under the store's writer lock, persists hashes only, and prints a
# plaintext credential exactly once (at generation time).
#
# Commands:
#   import-admin  read MLX_API_KEY / ALKA_MLX_HEADER_VALUE from .env and
#                 upsert the admin record (require_both, no expiry)
#   add           generate a Bearer token + X-K-<8hex> header pair
#                 (default validity: until the next local 08:00 — "daily";
#                 STRICT by default: both channels must be presented together,
#                 --either-channel relaxes a single record, e.g. OWU RAG)
#   list          masked inventory
#   revoke        mark a key revoked (kept for the audit trail)
#   strict        flip require_both on an existing record (--off to relax)
#   extend        move a key's expiry forward
#   prune         drop revoked and expired records
# =============================================================================

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlx_gateway.key_store import (  # noqa: E402
    KeyRecord,
    KeyStore,
    StoreUnavailable,
    hash_secret,
)
from mlx_gateway.utils.http_protocol import HOP_HEADERS  # noqa: E402

DEFAULT_STORE = Path(__file__).resolve().parent / "keys.json"
DEFAULT_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

GENERATED_NAME_PREFIX = "X-K-"
#: Legacy per-user header names (X-Alka-K-<8hex>) stay valid: admission
#: matches them by exact stored name and the gateway strips both shapes
#: (http_protocol.GENERATED_NAME_PATTERN). Only NEW generations use the
#: unbranded prefix so a per-user header no longer hints at X-Alka-Mlx.
ADMIN_ID = "admin"
ADMIN_HEADER_NAME = "X-Alka-Mlx"

_FORBIDDEN_NAMES = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-alka-mlx",
        "x-request-id",
        *HOP_HEADERS,
    }
)
_FORBIDDEN_PREFIXES = ("x-forwarded-", "cf-")

_RELATIVE_EXPIRY = re.compile(r"^(\d+)([hd])$")

# Static daily window: per-user keys are valid from creation until the next
# upcoming 08:00 machine-local time (08:00 -> 08:00 rotation). Stored as UTC.
DAILY_ANCHOR_HOUR = 8
DEFAULT_EXPIRY = "daily"


class CliError(Exception):
    """Operator-facing failure; the message must never contain key material."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_zone() -> ZoneInfo | None:
    """Best-effort IANA zone of the machine (Python 3.12-safe, no tzlocal dep).

    Same time policy as the MCP gate store (kept as a LOCAL copy on purpose —
    mlx/ ships standalone on the Mac, decision #129; keep both in sync via the
    shared test cases). Abbreviations from ``astimezone()`` must NEVER be fed
    to ZoneInfo; an explicit TZ env — empty, POSIX-rule or bogus — short-
    circuits to None (refuse to guess), and the caller falls back to exact
    fixed-offset arithmetic for that frame.
    """

    tz_env = os.environ.get("TZ")

    if tz_env is not None:
        key = tz_env.strip().lstrip(":")

        if not key:
            return None

        try:
            return ZoneInfo(key)
        except (ValueError, KeyError):
            return None

    try:
        link = os.readlink("/etc/localtime")
    except OSError:
        link = ""

    if "/zoneinfo/" in link:
        try:
            return ZoneInfo(link.split("/zoneinfo/", 1)[1])
        except (ValueError, KeyError):
            pass

    system = getattr(ZoneInfo, "system", None)

    if system is not None:
        try:
            return system()  # type: ignore[no-any-return]
        except (ValueError, KeyError):
            pass

    return None


def _local_now() -> datetime:
    """Local wall clock now — seam so the default path is testable."""

    return datetime.now().astimezone()


def next_daily_expiry(now: datetime | None = None) -> str:
    """ISO instant of the next strictly-future local 08:00 (stored as UTC).

    DST-correct whenever the machine's IANA zone is discoverable
    (:func:`local_zone`): candidate days are built in the real zone, so a
    daylight-saving transition between creation and expiry shifts the UTC
    instant exactly like the wall clock does. Fixed-offset frames use plain
    wall arithmetic, which is exact for a fixed offset.
    """

    current = now if now is not None else _local_now()

    if current.tzinfo is None:
        current = current.astimezone()

    tz: ZoneInfo | None

    if isinstance(current.tzinfo, ZoneInfo):
        tz = current.tzinfo
    elif now is None:
        tz = local_zone()
    else:
        tz = None

    if tz is not None:
        day = current.date()

        for _ in range(2):
            candidate = datetime.combine(day, dt_time(DAILY_ANCHOR_HOUR, 0), tzinfo=tz)

            if candidate.astimezone(UTC) > current.astimezone(UTC):
                return _iso(candidate)

            day += timedelta(days=1)

        raise AssertionError("daily expiry search window exceeded")  # pragma: no cover

    anchor = current.replace(hour=DAILY_ANCHOR_HOUR, minute=0, second=0, microsecond=0)

    if current >= anchor:
        anchor += timedelta(days=1)

    return _iso(anchor)


def parse_expiry(value: str, *, now: datetime | None = None) -> str:
    """Return an ISO expiry from ``daily``, ``30d``/``12h`` shorthand or ISO."""

    if value == DEFAULT_EXPIRY:
        return next_daily_expiry(now)

    match = _RELATIVE_EXPIRY.fullmatch(value)

    if match is not None:
        amount = int(match.group(1))
        unit = timedelta(days=1) if match.group(2) == "d" else timedelta(hours=1)
        return _iso((now or utc_now()) + amount * unit)

    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CliError(f"Invalid --expires value: {value!r}") from exc

    if moment.tzinfo is None:
        raise CliError("--expires ISO timestamp must include a timezone")

    return _iso(moment)


def is_expired(expires_at: str | None, *, now: datetime | None = None) -> bool:
    if expires_at is None:
        return False

    try:
        moment = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return True

    if moment.tzinfo is None:
        # A naive timestamp cannot be compared against aware now — treat it
        # as expired (conservative), never crash, never treat as valid.
        return True

    return moment <= (now or utc_now())


def generate_header_name(existing: set[str]) -> str:
    """Generate a unique, RFC 7230-safe header name outside the denylist."""

    while True:
        name = f"{GENERATED_NAME_PREFIX}{secrets.token_hex(4)}"
        lowered = name.lower()

        if lowered in _FORBIDDEN_NAMES or lowered.startswith(_FORBIDDEN_PREFIXES):
            continue

        if lowered in existing:
            continue

        return name


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}

    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        raise CliError(f"Cannot read env file: {exc.strerror or exc}") from exc

    for line in lines:
        stripped = line.strip()

        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue

        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip().strip('"').strip("'")

    return values


def _mask(digest: str) -> str:
    return f"{digest[:8]}…"


def _load_env_pair(env_file: Path) -> tuple[str, str]:
    values = read_env_file(env_file)
    bearer = values.get("MLX_API_KEY", "")
    header_value = values.get("ALKA_MLX_HEADER_VALUE", "")

    if not bearer or not header_value:
        raise CliError("MLX_API_KEY and ALKA_MLX_HEADER_VALUE must be set in the env file")

    return bearer, header_value


def cmd_import_admin(args: argparse.Namespace) -> int:
    bearer, header_value = _load_env_pair(Path(args.env_file))

    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        remaining = [record for record in records if record.id != ADMIN_ID]
        remaining.append(
            KeyRecord(
                id=ADMIN_ID,
                label=ADMIN_ID,
                admin=True,
                require_both=True,
                created=_iso(utc_now()),
                expires_at=None,
                revoked=False,
                bearer_sha256=hash_secret(bearer),
                header_name=ADMIN_HEADER_NAME,
                header_value_sha256=hash_secret(header_value),
            )
        )
        return remaining

    args.store_obj.mutate(apply)
    print("admin record imported (require_both, no expiry)")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    label = args.label.strip()

    if not label:
        raise CliError("--label must not be empty")

    if len(label) > 256:
        raise CliError("--label exceeds 256 chars")

    expires_at = parse_expiry(args.expires or DEFAULT_EXPIRY)

    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        existing = {record.header_name.lower() for record in records}
        name = generate_header_name(existing)
        records.append(
            KeyRecord(
                id=f"k{secrets.token_hex(3)}",
                label=label,
                admin=False,
                require_both=not args.either_channel,
                created=_iso(utc_now()),
                expires_at=expires_at,
                revoked=False,
                bearer_sha256=hash_secret(bearer),
                header_name=name,
                header_value_sha256=hash_secret(header_value),
            )
        )
        return records

    bearer = f"mlx-{secrets.token_urlsafe(32)}"
    header_value = secrets.token_urlsafe(32)
    # mutate() returns the validated RESULT set — no second read needed to
    # find the new record (a re-read is a fresh lock + parse for nothing).
    result = args.store_obj.mutate(apply)

    record = next(item for item in result if item.bearer_sha256 == hash_secret(bearer))

    print("Store these values now; they are never shown again.")
    print(f"id:           {record.id}")
    print(f"label:        {record.label}")
    print(f"expires_at:   {record.expires_at or 'never'}")
    print(f"Authorization: Bearer {bearer}")
    print(f"{record.header_name}: {header_value}")
    if record.require_both:
        print("note: this key requires BOTH channels together (Bearer + header pair)")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    records = args.store_obj.read()

    if not records:
        print("no keys")
        return 0

    for record in records:
        state = (
            "revoked"
            if record.revoked
            else "expired"
            if is_expired(record.expires_at)
            else "active"
        )
        print(
            f"{record.id:<10} {state:<8} "
            f"{'admin' if record.admin else 'strict' if record.require_both else 'user ':<6} "
            f"{record.label:<20} bearer={_mask(record.bearer_sha256)} "
            f"header={record.header_name}:{_mask(record.header_value_sha256)} "
            f"expires={record.expires_at or 'never'}"
        )

    return 0


def _find(records: list[KeyRecord], key_id: str) -> KeyRecord:
    for record in records:
        if record.id == key_id:
            return record

    raise CliError(f"Unknown key id: {key_id}")


def cmd_revoke(args: argparse.Namespace) -> int:
    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        record = _find(records, args.id)

        if record.admin:
            raise CliError("The admin record cannot be revoked; rotate .env and re-import")

        return [replace(record, revoked=True) if r is record else r for r in records]

    args.store_obj.mutate(apply)
    print(f"revoked {args.id}")
    return 0


def cmd_extend(args: argparse.Namespace) -> int:
    expires_at = parse_expiry(args.expires)

    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        record = _find(records, args.id)

        if record.admin:
            raise CliError("The admin record never expires")

        if record.revoked:
            raise CliError(f"Key {args.id} is revoked; add a new key instead")

        return [replace(record, expires_at=expires_at) if r is record else r for r in records]

    args.store_obj.mutate(apply)
    print(f"extended {args.id} until {expires_at}")
    return 0


def cmd_strict(args: argparse.Namespace) -> int:
    """Flip require_both on an existing record — channel policy only, the
    stored hashes (and therefore the client's values) never change."""

    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        record = _find(records, args.id)

        if record.admin:
            raise CliError("The admin record is always strict; it cannot be changed")

        want = not args.off

        if record.require_both == want:
            raise CliError(f"Key {args.id} already require_both={want}")

        return [replace(record, require_both=want) if r is record else r for r in records]

    args.store_obj.mutate(apply)
    print(f"strict {args.id}: require_both={'false' if args.off else 'true'}")
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    removed: list[str] = []

    def apply(records: list[KeyRecord]) -> list[KeyRecord]:
        removed.clear()
        kept = []

        for record in records:
            if record.admin or not (record.revoked or is_expired(record.expires_at)):
                kept.append(record)
            else:
                removed.append(record.id)

        return kept

    args.store_obj.mutate(apply)
    print(f"pruned {len(removed)}: {', '.join(removed) if removed else '-'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MLX gateway API key store administration (hash-only store, flock writes)"
    )
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE, help="keys.json path")
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import-admin", help="upsert admin record from .env values")
    imp.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    imp.set_defaults(handler=cmd_import_admin)

    add = sub.add_parser("add", help="generate a per-user key pair")
    add.add_argument("--label", required=True)
    add.add_argument(
        "--expires",
        help="daily (default: next local 08:00) / 30d / 12h shorthand or ISO timestamp",
    )
    add.add_argument(
        "--either-channel",
        action="store_true",
        help="relax to Bearer OR header pair (service keys that cannot send a "
        "custom header, e.g. OWU RAG embeddings). Default is STRICT: the key "
        "only works when Bearer AND its X-K header pair are sent together.",
    )
    add.set_defaults(handler=cmd_add)

    lst = sub.add_parser("list", help="masked key inventory")
    lst.set_defaults(handler=cmd_list)

    rev = sub.add_parser("revoke", help="mark a key revoked")
    rev.add_argument("--id", required=True)
    rev.set_defaults(handler=cmd_revoke)

    ext = sub.add_parser("extend", help="move a key expiry forward")
    ext.add_argument("--id", required=True)
    ext.add_argument("--expires", required=True, help="daily / 30d / 12h / ISO timestamp")
    ext.set_defaults(handler=cmd_extend)

    strict = sub.add_parser("strict", help="flip the strict channel policy on a record")
    strict.add_argument("--id", required=True)
    strict.add_argument(
        "--off",
        action="store_true",
        help="relax the record to Bearer OR header (e.g. for a service key)",
    )
    strict.set_defaults(handler=cmd_strict)

    prune = sub.add_parser("prune", help="drop revoked and expired records")
    prune.set_defaults(handler=cmd_prune)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.store_obj = KeyStore(args.store)

    try:
        return int(args.handler(args))
    except (CliError, StoreUnavailable) as exc:
        reason = getattr(exc, "reason", str(exc))
        print(f"error: {reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
