"""K14 mlx-watch fixture tests — no live services touched."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

_SPEC = importlib.util.spec_from_file_location(
    "mlx_watch", Path(__file__).resolve().parents[1] / "mlx-watch.py"
)
assert _SPEC and _SPEC.loader
_mw = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_mw)

acquire_singleton = _mw.acquire_singleton
apply_cooldown = _mw.apply_cooldown
check = _mw.check
deliver_file = _mw.deliver_file
run = _mw.run
scan_log_increments = _mw.scan_log_increments

CFG = {
    "http_error_delta": 5,
    "log_growth_bytes": 1000,
    "min_free_disk_bytes": 100,
    "cooldown_s": 1800,
}


def _manual_launchctl(tmp_path: Path, name: str, pid: str, last_exit: str = "") -> Path:
    """Fake launchctl: PID only for the *.manual label, rc 1 elsewhere."""
    script = tmp_path / name
    inner = f"echo 'pid = {pid}'"
    if last_exit:
        inner += f"; echo 'last exit code = {last_exit}'"
    script.write_text(
        f'#!/bin/bash\ncase "$2" in *.manual) {inner};; *) exit 1;; esac\nexit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _gw(pid: str | None = "111", loaded: bool = True, last_exit: Any = "0") -> dict:
    return {
        "loaded": loaded,
        "pid": pid,
        "dual": False,
        "jobs": [
            {
                "label": "net.alkahomelab.mlx-gateway.manual",
                "loaded": loaded,
                "pid": pid,
                "last_exit": last_exit,
            }
        ],
    }


def test_pid_change_alerts() -> None:
    alerts, _ = check(
        {"pid": "111", "loaded": True},
        now=1000.0,
        gw=_gw("222"),
        http_deltas={"401": 0, "429": 0, "offsets": {}},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-restarted" in alerts


def test_missing_process_alerts() -> None:
    alerts, _ = check(
        {"pid": "111", "loaded": True},
        now=1000.0,
        gw=_gw(None, loaded=True),
        http_deltas={"401": 0, "429": 0, "offsets": {}},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-down" in alerts


def test_nonzero_exit_alerts() -> None:
    alerts, _ = check(
        {"pid": "111", "loaded": True},
        now=1000.0,
        gw=_gw("111", last_exit="1"),
        http_deltas={"401": 0, "429": 0, "offsets": {}},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-nonzero-exit-manual" in alerts


def test_http_burst_threshold() -> None:
    alerts, _ = check(
        {"pid": "111", "loaded": True},
        now=1000.0,
        gw=_gw("111"),
        http_deltas={"401": 3, "429": 2, "offsets": {}},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "http-error-burst" in alerts


def test_rotation_resets_offset(tmp_path: Path) -> None:
    log = tmp_path / "mlx-gateway.log"
    log.write_text("x" * 50 + " 401 \n", encoding="utf-8")
    a, b, off, reset = scan_log_increments(log, 9999, log.stat().st_size)
    assert reset == 1
    assert b == 0 and a == 1
    assert off == log.stat().st_size


def test_increment_counts_only_new_bytes(tmp_path: Path) -> None:
    log = tmp_path / "mlx-gateway.log"
    log.write_text("old 401 line\n", encoding="utf-8")
    first_off = log.stat().st_size
    with log.open("a", encoding="utf-8") as fh:
        fh.write("new 429 line\nnew 429 line\n")
    a, b, off, reset = scan_log_increments(log, first_off, log.stat().st_size)
    assert (a, b, reset) == (0, 2, 0)
    assert off == log.stat().st_size


def test_cooldown_suppresses_duplicate_alert() -> None:
    state: dict[str, Any] = {}
    now = 1000.0
    first = apply_cooldown({"gateway-down": "x"}, state, now=now, cooldown_s=1800)
    second = apply_cooldown({"gateway-down": "x"}, state, now=now + 60, cooldown_s=1800)
    third = apply_cooldown({"gateway-down": "x"}, state, now=now + 3600, cooldown_s=1800)
    assert "gateway-down" in first
    assert second == {}
    assert "gateway-down" in third


def test_channel_failure_does_not_raise(tmp_path: Path) -> None:
    bad = tmp_path / "missing" / "alerts.log"
    bad.parent.mkdir()
    bad.parent.chmod(0o500)
    try:
        assert deliver_file(bad, ["alert=x boom"]) is False
    finally:
        bad.parent.chmod(0o700)


def test_run_end_to_end_writes_private_state_and_alert(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    fake_launchctl = _manual_launchctl(tmp_path, "launchctl", "4242", "0")
    log = logs / "mlx-gateway.log"
    log.write_text("historic 401 line\n" * 30, encoding="utf-8")
    rc = run(base, logs, launchctl=str(fake_launchctl))
    assert rc == 0
    assert not (logs / "mlx-watch-alerts.log").exists()  # first run baselines
    with log.open("a", encoding="utf-8") as fh:
        fh.write("a 401 b\n" * 25)
    rc = run(base, logs, launchctl=str(fake_launchctl))
    assert rc == 0
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert state["pid"] == "4242"
    assert (base / "watch-state.json").stat().st_mode & 0o777 == 0o600
    alerts = logs / "mlx-watch-alerts.log"
    assert alerts.exists()
    text = alerts.read_text(encoding="utf-8")
    assert "alert=http-error-burst" in text
    assert alerts.stat().st_mode & 0o777 == 0o600


def test_second_instance_refuses(tmp_path: Path) -> None:
    pidfile = tmp_path / "watch.pid"
    assert acquire_singleton(pidfile) is True
    assert acquire_singleton(pidfile) is False  # held by live fd, no init window
    fcntl.flock(_mw._singleton_fd, fcntl.LOCK_UN)  # simulate holder exit
    os.close(_mw._singleton_fd)
    _mw._singleton_fd = None
    assert acquire_singleton(pidfile) is True  # dead holder reclaimed
    fcntl.flock(_mw._singleton_fd, fcntl.LOCK_UN)
    os.close(_mw._singleton_fd)
    _mw._singleton_fd = None


def test_process_alert_survives_channel_failure(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc_a = _manual_launchctl(tmp_path, "lc-a", "7")
    lc_b = _manual_launchctl(tmp_path, "lc-b", "9")
    (logs / "mlx-gateway.log").write_text("x\n", encoding="utf-8")
    run(base, logs, launchctl=str(lc_a))  # baseline, pid 7
    blocked = logs / "mlx-watch-alerts.log"
    blocked.mkdir()
    run(base, logs, launchctl=str(lc_b))  # restart while channel down
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert "gateway-restarted" in state["pending"]["alerts"]  # event carried
    blocked.rmdir()
    run(base, logs, launchctl=str(lc_b))
    text = blocked.read_text(encoding="utf-8")
    assert "alert=gateway-restarted" in text
    run(base, logs, launchctl=str(lc_b))  # cooldown: no duplicate
    assert blocked.read_text(encoding="utf-8").count("gateway-restarted") == 1


def test_deliver_file_tightens_existing_mode(tmp_path: Path) -> None:
    target = tmp_path / "alerts.log"
    target.write_text("old\n", encoding="utf-8")
    target.chmod(0o644)
    assert deliver_file(target, ["new line"]) is True
    assert target.stat().st_mode & 0o777 == 0o600


def test_failed_delivery_retries_next_window(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    fake_launchctl = _manual_launchctl(tmp_path, "launchctl", "7")
    log = logs / "mlx-gateway.log"
    log.write_text("x\n", encoding="utf-8")
    run(base, logs, launchctl=str(fake_launchctl))  # baseline
    with log.open("a", encoding="utf-8") as fh:
        fh.write("hit 429 x\n" * 25)
    alerts_dir_target = logs / "mlx-watch-alerts.log"
    alerts_dir_target.mkdir()  # a DIRECTORY → append channel must fail
    run(base, logs, launchctl=str(fake_launchctl))
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert state.get("alerted", {}).get("http-error-burst") is None
    alerts_dir_target.rmdir()
    run(base, logs, launchctl=str(fake_launchctl))
    assert alerts_dir_target.exists()  # retried once channel recovered


def test_first_run_down_survives_channel_failure(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc_down = tmp_path / "lc-down"
    lc_down.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    lc_down.chmod(0o755)
    (logs / "mlx-gateway.log").write_text("a 401 b\n" * 30, encoding="utf-8")
    blocked = logs / "mlx-watch-alerts.log"
    blocked.mkdir()
    run(base, logs, launchctl=str(lc_down))  # first run, down, channel blocked
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert "gateway-down" in state["pending"]["alerts"]
    assert state["offsets"]["mlx-gateway.log"] > 0  # baseline persisted
    blocked.rmdir()
    run(base, logs, launchctl=str(lc_down))
    text = blocked.read_text(encoding="utf-8")
    assert "alert=gateway-down" in text
    assert "http-error-burst" not in text  # history never pages


def test_state_file_tightened_before_write(tmp_path: Path) -> None:
    state = tmp_path / "watch-state.json"
    state.write_text("{}", encoding="utf-8")
    state.chmod(0o644)
    _mw._write_private(state, '{"a": 1}')
    assert state.stat().st_mode & 0o777 == 0o600


def test_log_growth_alert_survives_channel_failure(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc = _manual_launchctl(tmp_path, "launchctl", "7")
    log = logs / "mlx-gateway.log"
    log.write_text("x\n", encoding="utf-8")
    run(base, logs, launchctl=str(lc))  # baseline
    with log.open("r+", encoding="utf-8") as fh:
        fh.seek(50_000_001)
        fh.write("y")  # sparse growth past the 50MB threshold
    blocked = logs / "mlx-watch-alerts.log"
    blocked.mkdir()
    run(base, logs, launchctl=str(lc))
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert "log-growth-mlx-gateway.log" in state["pending"]["alerts"]
    blocked.rmdir()
    run(base, logs, launchctl=str(lc))
    text = blocked.read_text(encoding="utf-8")
    assert "alert=log-growth-mlx-gateway.log" in text


def test_transient_alert_delivered_after_condition_clears(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc_down = tmp_path / "lc-down"
    lc_down.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    lc_down.chmod(0o755)
    lc_up = _manual_launchctl(tmp_path, "lc-up", "7")
    (logs / "mlx-gateway.log").write_text("x\n", encoding="utf-8")
    blocked = logs / "mlx-watch-alerts.log"
    blocked.mkdir()
    run(base, logs, launchctl=str(lc_down))  # down + channel blocked
    blocked.rmdir()
    run(base, logs, launchctl=str(lc_up))  # gateway recovered before retry
    text = blocked.read_text(encoding="utf-8")
    assert "alert=gateway-down" in text  # real event, delivered late


def test_partial_write_is_at_least_once(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "alerts.log"
    real_write = os.write
    calls = {"n": 0}

    def half_then_fail(fd, data):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:
            return real_write(fd, data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_mw.os, "write", half_then_fail)
    assert deliver_file(target, ["alert=demo first line"]) is False
    assert target.stat().st_mode & 0o777 == 0o600  # partial bytes stayed private
    monkeypatch.setattr(_mw.os, "write", real_write)
    assert deliver_file(target, ["alert=demo first line"]) is True
    text = target.read_text(encoding="utf-8")
    assert "alert=demo first line" in text  # retried, duplicate tolerated


def test_partial_write_failure_carries_pending(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc = _manual_launchctl(tmp_path, "launchctl", "7")
    log = logs / "mlx-gateway.log"
    log.write_text("x\n", encoding="utf-8")
    run(base, logs, launchctl=str(lc))  # baseline
    with log.open("a", encoding="utf-8") as fh:
        fh.write("hit 429 x\n" * 25)
    state_path = base / "watch-state.json"
    real_deliver = _mw.deliver_file

    def partial_fail(path, lines):  # type: ignore[no-untyped-def]
        real_deliver(path, [line[:10] for line in lines])  # truncated bytes land
        return False

    monkeypatch.setattr(_mw, "deliver_file", partial_fail)
    run(base, logs, launchctl=str(lc))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "http-error-burst" in state["pending"]["alerts"]
    monkeypatch.setattr(_mw, "deliver_file", real_deliver)
    run(base, logs, launchctl=str(lc))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "pending" not in state  # cleared after successful retry
    assert "alert=http-error-burst" in (logs / "mlx-watch-alerts.log").read_text(encoding="utf-8")


def test_repeated_partial_failures_keep_retrying(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc = _manual_launchctl(tmp_path, "launchctl", "7")
    log = logs / "mlx-gateway.log"
    log.write_text("x\n", encoding="utf-8")
    run(base, logs, launchctl=str(lc))
    with log.open("a", encoding="utf-8") as fh:
        fh.write("hit 429 x\n" * 25)
    (logs / "mlx-serve.log").write_text("z\n" * 5, encoding="utf-8")
    with (logs / "mlx-serve.log").open("r+", encoding="utf-8") as fh:
        fh.seek(50_000_001)
        fh.write("y")  # second alert class in the same batch
    state_path = base / "watch-state.json"
    real_deliver = _mw.deliver_file

    def partial_fail(path, lines):  # type: ignore[no-untyped-def]
        real_deliver(path, [line[:10] for line in lines])
        return False

    monkeypatch.setattr(_mw, "deliver_file", partial_fail)
    for _ in range(3):
        run(base, logs, launchctl=str(lc))
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert "http-error-burst" in state["pending"]["alerts"]
        assert "log-growth-mlx-serve.log" in state["pending"]["alerts"]
    monkeypatch.setattr(_mw, "deliver_file", real_deliver)
    run(base, logs, launchctl=str(lc))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "pending" not in state
    text = (logs / "mlx-watch-alerts.log").read_text(encoding="utf-8")
    assert text.count("alert=http-error-burst") == 1  # one full copy after recovery
    assert text.count("alert=log-growth-mlx-serve.log") == 1


def test_fchmod_failure_does_not_leak_fd(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "alerts.log"
    real_fchmod = os.fchmod

    def bad_fchmod(fd, mode):  # type: ignore[no-untyped-def]
        raise OSError(1, "Operation not permitted")

    def fd_count() -> int:
        return len(os.listdir("/dev/fd"))

    monkeypatch.setattr(_mw.os, "fchmod", bad_fchmod)
    before = fd_count()
    assert deliver_file(target, ["alert=x"]) is False
    assert fd_count() == before
    state = tmp_path / "watch-state.json"
    try:
        _mw._write_private(state, "{}")
    except OSError:
        pass
    assert fd_count() == before
    monkeypatch.setattr(_mw.os, "fchmod", real_fchmod)


def test_state_write_failure_keeps_previous_state(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc = _manual_launchctl(tmp_path, "launchctl", "7")
    log = logs / "mlx-gateway.log"
    log.write_text("x\n", encoding="utf-8")
    assert run(base, logs, launchctl=str(lc)) == 0
    state_path = base / "watch-state.json"
    before = json.loads(state_path.read_text(encoding="utf-8"))

    real_replace = os.replace

    def bad_replace(src, dst):  # type: ignore[no-untyped-def]
        raise OSError(28, "No space left on device")

    blocked = logs / "mlx-watch-alerts.log"
    blocked.mkdir()  # alert channel down AND state write fails: total outage
    monkeypatch.setattr(_mw.os, "replace", bad_replace)
    with log.open("a", encoding="utf-8") as fh:
        fh.write("hit 429 x\n" * 25)
    assert run(base, logs, launchctl=str(lc)) == 1
    assert json.loads(state_path.read_text(encoding="utf-8")) == before  # intact
    tmp = base / "watch-state.json.tmp"
    assert not tmp.exists()  # temp husk cleaned up
    monkeypatch.setattr(_mw.os, "replace", real_replace)
    blocked.rmdir()
    assert run(base, logs, launchctl=str(lc)) == 0  # re-derived from intact state
    assert "alert=http-error-burst" in blocked.read_text(encoding="utf-8")


def test_persistent_down_realerts_after_cooldown() -> None:
    alerts, _ = check(
        {"pid": None, "loaded": False},
        now=1000.0,
        gw=_gw(None, loaded=False),
        http_deltas={},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-down" in alerts  # current health, not edge-triggered
    ok, _ = check(
        {"pid": None, "loaded": False},
        now=1000.0,
        gw=_gw("5"),
        http_deltas={},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert not ok


def test_down_reminder_rate_limited_by_cooldown(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc_down = tmp_path / "lc-down"
    lc_down.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    lc_down.chmod(0o755)
    (logs / "mlx-gateway.log").write_text("x\n", encoding="utf-8")
    assert run(base, logs, launchctl=str(lc_down)) == 0
    assert run(base, logs, launchctl=str(lc_down)) == 0  # cooldown suppresses
    alerts = logs / "mlx-watch-alerts.log"
    assert alerts.read_text(encoding="utf-8").count("gateway-down") == 1
    state_path = base / "watch-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["alerted"]["gateway-down"] -= 3600  # cooldown window elapsed
    _mw._write_private(state_path, json.dumps(state, sort_keys=True))
    assert run(base, logs, launchctl=str(lc_down)) == 0  # reminder after expiry
    assert alerts.read_text(encoding="utf-8").count("gateway-down") == 2


def _label_aware_launchctl(tmp_path: Path, name: str, loaded: dict[str, str]) -> Path:
    """Fake launchctl echoing a per-label pid; labels absent from `loaded`
    return rc 1 (not loaded)."""
    script = tmp_path / name
    body = ["#!/bin/bash"]
    for label, pid in loaded.items():
        body.append(f'case "$2" in *{label}) echo "\tpid = {pid}"; exit 0;; esac')
    body.append("exit 1")
    script.write_text("\n".join(body) + "\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_template_job_is_monitored(tmp_path: Path) -> None:
    base = tmp_path / "base"
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    lc = _label_aware_launchctl(tmp_path, "lc", {"net.alkahomelab.mlx-gateway": "8"})
    (logs / "mlx-gateway.log").write_text("x\n", encoding="utf-8")
    assert run(base, logs, launchctl=str(lc)) == 0
    state = json.loads((base / "watch-state.json").read_text(encoding="utf-8"))
    assert state["pid"] == "8"
    assert not (logs / "mlx-watch-alerts.log").exists()  # healthy, no paging
    lc2 = _label_aware_launchctl(tmp_path, "lc2", {"net.alkahomelab.mlx-gateway": "9"})
    assert run(base, logs, launchctl=str(lc2)) == 0
    assert "alert=gateway-restarted" in (logs / "mlx-watch-alerts.log").read_text(encoding="utf-8")


def test_dual_instance_alerts(tmp_path: Path) -> None:
    alerts, _ = check(
        {"pid": "7", "loaded": True},
        now=1000.0,
        gw={
            "loaded": True,
            "pid": "7",
            "dual": True,
            "jobs": [
                {
                    "label": "net.alkahomelab.mlx-gateway.manual",
                    "loaded": True,
                    "pid": "7",
                    "last_exit": "0",
                },
                {
                    "label": "net.alkahomelab.mlx-gateway",
                    "loaded": True,
                    "pid": "8",
                    "last_exit": "0",
                },
            ],
        },
        http_deltas={},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-dual-instance" in alerts


def _two_label_launchctl(tmp_path: Path) -> Path:
    script = tmp_path / "lc-mixed"
    script.write_text(
        "#!/bin/bash\n"
        'case "$2" in\n'
        "  *.manual)\n"
        "    echo 'job-state = not running'\n"
        "    echo '\tlast exit code = 0'\n"
        "    exit 0;;\n"
        "  *mlx-gateway)\n"
        "    echo '\tpid = 8'\n"
        "    echo '\tlast exit code = 3'\n"
        "    exit 0;;\n"
        "esac\n"
        "exit 1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_last_exit_attributed_per_label(tmp_path: Path) -> None:
    lc = _two_label_launchctl(tmp_path)
    gw = _mw.gateway_status(launchctl=str(lc))
    assert gw["pid"] == "8" and gw["loaded"] and not gw["dual"]
    alerts, _ = check(
        {"pid": "8", "loaded": True},
        now=1000.0,
        gw=gw,
        http_deltas={},
        growth={},
        free_disk=10**12,
        cfg=CFG,
    )
    assert "gateway-nonzero-exit-template" in alerts
    assert "gateway-nonzero-exit-manual" not in alerts
    assert "net.alkahomelab.mlx-gateway" in alerts["gateway-nonzero-exit-template"]


def test_gateway_status_aggregates_two_live_pids(tmp_path: Path) -> None:
    script = tmp_path / "lc-dual"
    script.write_text(
        "#!/bin/bash\n"
        'case "$2" in\n'
        "  *.manual) echo '\tpid = 7'; exit 0;;\n"
        "  *mlx-gateway) echo '\tpid = 8'; exit 0;;\n"
        "esac\nexit 1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    gw = _mw.gateway_status(launchctl=str(script))
    assert gw["dual"] is True
    assert gw["pid"] == "7"  # manual first in LABELS order
