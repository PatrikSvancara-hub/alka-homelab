#!/usr/bin/env python3
"""mlx-watch — low-cost detection for the MLX gateway (K14 / F-T3-09).

Runs every 5 minutes from its own LaunchAgent. READ-ONLY by contract:
never probes inference, never restarts anything, never touches the
gateway. Checks per run:

  * gateway PID + last-exit code from launchctl (process change detection)
  * 401/429 increments in the gateway log since the last run
  * log growth (bytes) for gateway + serve logs
  * free disk on the volume holding the logs

Alerts go to a local file channel (mode 600) until an external channel
is approved (plan K14 GO); per-alert-key cooldown prevents fatigue.
State persists between runs (mode 600). Single instance enforced via a
pid file.

Exit codes: 0 always for launchd friendliness (problems are alerted,
not crashed on); 2 only for a second-instance refusal.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_BASE = Path.home() / "Library/Application Support/alka-homelab"
DEFAULT_LOG_DIR = Path.home() / "Library/Logs/alka-homelab"
# Both supported startup paths (mlx-start.sh manual job and the committed
# LaunchAgent template documented in mlx/README.md) are monitored, so the
# watchdog cannot report a healthy gateway as down after an operator switch.
LABELS = (
    "net.alkahomelab.mlx-gateway.manual",
    "net.alkahomelab.mlx-gateway",
)

DEFAULTS: dict[str, Any] = {
    "http_error_delta": 20,  # 401+429 lines per window
    "log_growth_bytes": 50_000_000,  # per window
    "min_free_disk_bytes": 10_000_000_000,
    "cooldown_s": 1800,
}

STATE_FILENAME = "watch-state.json"
ALERT_FILENAME = "mlx-watch-alerts.log"
PIDFILE_FILENAME = "mlx-watch.pid"
WATCHED_LOGS: tuple[str, ...] = ("mlx-gateway.log", "mlx-serve.log")
STATUS_401 = "401"
STATUS_429 = "429"
# substrings that mark a gateway-log line as an auth/throttle event
HTTP_LINE_MARKERS: dict[str, tuple[str, ...]] = {
    STATUS_401: (" 401 ", "401 UNAUTHORIZED"),
    STATUS_429: (" 429 ", "429 TOO MANY"),
}
OK_EXIT_SENTINELS: tuple[Any, ...] = (None, "0", "(never exited)")
MANUAL_LABEL_SUFFIX = ".manual"
MANUAL_TAG = "manual"
TEMPLATE_TAG = "template"


def _write_private(path: Path, data: str) -> None:
    """Atomic 0600 replace: a failed write (e.g. disk full) leaves the
    PREVIOUS state file intact instead of a truncated husk, so pending
    events and offsets survive and the next run can retry."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)  # tighten a pre-existing loose temp BEFORE writing
        except OSError:
            os.close(fd)
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def gateway_status(launchctl: str = "launchctl") -> dict[str, Any]:
    """PIDs + last exit from launchctl for every supported job label — no
    probing of the service itself."""
    jobs: list[dict[str, Any]] = []
    for label in LABELS:
        out: dict[str, Any] = {
            "label": label,
            "loaded": False,
            "pid": None,
            "last_exit": None,
        }
        try:
            proc = subprocess.run(
                [launchctl, "print", f"gui/{os.getuid()}/{label}"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            jobs.append(out)
            continue
        if proc.returncode != 0:
            jobs.append(out)
            continue
        out["loaded"] = True
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("pid = "):
                out["pid"] = stripped.split("=", 1)[1].strip()
            elif stripped.startswith("last exit code ="):
                out["last_exit"] = stripped.split("=", 1)[1].strip()
        jobs.append(out)
    pids = [j["pid"] for j in jobs if j["pid"] is not None]
    return {
        "loaded": any(j["loaded"] for j in jobs),
        "pid": pids[0] if pids else None,
        # last-exit is evaluated PER LABEL below — never attributed across
        # jobs, so one job's stale exit cannot mask or fake another's.
        "jobs": jobs,
        "dual": len(pids) > 1,
    }


def scan_log_increments(
    log_path: Path,
    offset: int,
    size: int,
) -> tuple[int, int, int, int]:
    """Return (n401, n429, new_offset, reset_flag) for bytes (offset→size).

    Rotation/truncation (size < offset) resets to 0 and re-reads from
    the start of the (small) new file.
    """
    reset = 0
    if size < offset:
        offset, reset = 0, 1
    n401 = n429 = 0
    if size > offset:
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(offset)
                for line in fh:
                    if any(m in line for m in HTTP_LINE_MARKERS[STATUS_401]):
                        n401 += 1
                    elif any(m in line for m in HTTP_LINE_MARKERS[STATUS_429]):
                        n429 += 1
                new_offset = fh.tell()
        except OSError:
            return 0, 0, offset, reset
        return n401, n429, new_offset, reset
    return 0, 0, offset, reset


def check(
    state: dict[str, Any],
    *,
    now: float,
    gw: dict[str, Any],
    http_deltas: dict[str, Any],
    growth: dict[str, int],
    free_disk: int,
    cfg: dict[str, Any],
) -> tuple[dict[str, str], dict[str, Any]]:
    """Pure detection: returns (alerts, new_state)."""
    alerts: dict[str, str] = {}
    prev_pid = state.get("pid")
    pid = gw.get("pid")
    if pid is None:
        # down is CURRENT health, independent of the prior snapshot — a
        # persistent outage keeps re-alerting; apply_cooldown caps the rate
        alerts["gateway-down"] = "gateway job no longer has a PID"
    elif pid is not None and prev_pid is not None and pid != prev_pid:
        alerts["gateway-restarted"] = f"PID changed {prev_pid} → {pid}"
    if gw.get("dual"):
        alerts["gateway-dual-instance"] = "both gateway jobs have live PIDs"
    for job in gw.get("jobs", []):
        last_exit = job.get("last_exit")
        if job.get("loaded") and last_exit not in OK_EXIT_SENTINELS:
            tag = (
                MANUAL_TAG
                if str(job.get("label", "")).endswith(MANUAL_LABEL_SUFFIX)
                else TEMPLATE_TAG
            )
            alerts[f"gateway-nonzero-exit-{tag}"] = f"{job.get('label')} last exit code {last_exit}"

    total_http = http_deltas.get(STATUS_401, 0) + http_deltas.get(STATUS_429, 0)
    if total_http >= cfg["http_error_delta"]:
        alerts["http-error-burst"] = (
            f"401+429 delta {total_http} ≥ {cfg['http_error_delta']} in window"
        )
    for name, delta in growth.items():
        if delta >= cfg["log_growth_bytes"]:
            alerts[f"log-growth-{name}"] = f"{name} grew {delta} bytes ≥ {cfg['log_growth_bytes']}"
    if free_disk < cfg["min_free_disk_bytes"]:
        alerts["low-disk"] = f"free disk {free_disk} < {cfg['min_free_disk_bytes']}"

    new_state: dict[str, Any] = {
        "ts": now,
        "pid": pid,
        "loaded": gw.get("loaded", False),
        "offsets": http_deltas.get("offsets", {}),
        "inodes": http_deltas.get("inodes", {}),
    }
    return alerts, new_state


def apply_cooldown(
    alerts: dict[str, str],
    state: dict[str, Any],
    *,
    now: float,
    cooldown_s: int,
) -> dict[str, str]:
    fired = state.get("alerted", {})
    fresh: dict[str, str] = {}
    for key, msg in alerts.items():
        last = fired.get(key)
        if isinstance(last, (int, float)) and now - last < cooldown_s:
            continue
        fresh[key] = msg
        fired[key] = now
    state["alerted"] = fired
    return fresh


def deliver_file(alert_path: Path, lines: list[str]) -> bool:
    """Append-only file channel; created 0600 atomically (no window of
    world-readable bytes, no chmod-after-write race). Delivery is
    AT-LEAST-ONCE by contract: a partial write followed by an error (e.g.
    disk full) may duplicate an alert on retry — losing a detected event
    is worse than a duplicate. Cooldown caps repeats after SUCCESSFUL
    delivery; while a partial-write failure persists, retries continue
    every window and may repeat already-partially-written lines — an
    explicitly accepted trade-off for a broken channel.
    """
    payload = "".join(line + "\n" for line in lines).encode("utf-8")
    try:
        alert_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(alert_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            # tighten a pre-existing loose file BEFORE any bytes are written
            os.fchmod(fd, 0o600)
            written = 0
            while written < len(payload):
                written += os.write(fd, payload[written:])
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


_singleton_fd: int | None = None


def acquire_singleton(pidfile: Path) -> bool:
    """flock-based exclusion: the kernel holds the lock on the fd for the
    holder's whole lifetime — no init window, no stale-reclaim unlink race,
    dead holders release automatically. The pidfile is never unlinked."""
    global _singleton_fd
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(pidfile), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    _singleton_fd = fd
    return True


def run(base: Path, log_dir: Path, launchctl: str = "launchctl") -> int:
    global _singleton_fd
    now = time.time()
    state_path = base / STATE_FILENAME
    alert_path = log_dir / ALERT_FILENAME
    pidfile = base / PIDFILE_FILENAME
    if not acquire_singleton(pidfile):
        return 2
    try:
        state = load_state(state_path)
        cfg = dict(DEFAULTS)
        gw = gateway_status(launchctl)
        carried = state.get("pending", {}).get("alerts", {})

        offsets: dict[str, int] = dict(state.get("offsets", {}))
        inodes: dict[str, int] = dict(state.get("inodes", {}))
        n401 = n429 = 0
        growth: dict[str, int] = {}
        first_run = "pid" not in state and not offsets
        for name in WATCHED_LOGS:
            log = log_dir / name
            try:
                st = log.stat()
                size, inode = st.st_size, st.st_ino
            except OSError:
                size, inode = 0, 0
            prev_off = int(offsets.get(name, 0))
            if inodes.get(name) not in (None, inode) and inode:
                prev_off = 0  # renamed/rotated even though it grew
            if first_run and inode:
                offsets[name] = size  # baseline: never scan history
                growth[name] = 0
                inodes[name] = inode
                continue
            a, b, new_off, _reset = scan_log_increments(log, prev_off, size)
            n401 += a
            n429 += b
            offsets[name] = new_off
            growth[name] = max(0, size - prev_off)
            if inode:
                inodes[name] = inode

        try:
            free_disk = shutil.disk_usage(log_dir).free
        except OSError:
            free_disk = 2**62

        http_deltas = {
            STATUS_401: n401,
            STATUS_429: n429,
            "offsets": offsets,
            "inodes": inodes,
        }
        alerts, new_state = check(
            state,
            now=now,
            gw=gw,
            http_deltas=http_deltas,
            growth=growth,
            free_disk=free_disk,
            cfg=cfg,
        )
        for key, msg in carried.items():
            # undelivered events from a previous run outrank nothing but the
            # cooldown; a fresh detection of the same key keeps its newer msg
            alerts.setdefault(key, msg)
        fresh = apply_cooldown(alerts, state, now=now, cooldown_s=cfg["cooldown_s"])
        new_state["alerted"] = state.get("alerted", {})
        if fresh:
            lines = [
                f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(now))}Z alert={key} {msg}"
                for key, msg in fresh.items()
            ]
            if not deliver_file(alert_path, lines):
                # Channel down: undo the cooldown marks and carry the alert
                # EVENTS themselves in state["pending"]["alerts"] until a
                # delivery succeeds — later snapshots clearing the condition
                # must not swallow a real, already-detected event. Offsets
                # and process snapshots stay current; history is never
                # rescanned, so a first-run failure invents no false alert
                # and loses no event — provided the state persist itself
                # succeeds (see the persist guard below).
                fired = dict(state.get("alerted", {}))
                fired = {k: v for k, v in fired.items() if k not in fresh}
                state["alerted"] = fired
                new_state["alerted"] = fired
                new_state["pending"] = {"alerts": {**carried, **fresh}}
        try:
            _write_private(state_path, json.dumps(new_state, sort_keys=True))
        except OSError:
            # Neither channel writable: the previous state stayed intact
            # (atomic replace), so carried events and log-derived offsets
            # survive for the next run. The honest limit: a NEW transient
            # snapshot event detected in this same run is lost if its
            # condition clears before the next successful persist+deliver.
            return 1
        return 0
    finally:
        if _singleton_fd is not None:
            fcntl.flock(_singleton_fd, fcntl.LOCK_UN)
            os.close(_singleton_fd)
            _singleton_fd = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", type=Path, default=DEFAULT_BASE)
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--launchctl", default="launchctl")
    args = parser.parse_args(argv)
    return run(args.base, args.log_dir, args.launchctl)


if __name__ == "__main__":
    sys.exit(main())
