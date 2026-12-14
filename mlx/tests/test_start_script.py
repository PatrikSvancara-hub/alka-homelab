# =============================================================================
# mlx/tests/test_start_script.py
#
# Supervisor contract for mlx-start.sh using fake launchctl/curl/lsof/sudo
# and a temporary HOME. Real kill-path signalling uses a real child process.
# =============================================================================

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "mlx-start.sh"
REPO_PLIST = SCRIPT.with_name("net.alkahomelab.mlx-gateway.plist")
STATE_DIR = Path("Library/Application Support/alka-homelab")
MANUAL_PLIST = STATE_DIR / "net.alkahomelab.mlx-gateway.manual.plist"
AUDIT_LOG = Path("Library/Logs/alka-homelab/control-plane-audit.log")


def make_config(tmp_path: Path, *, port: int = 2235, backend_port: int = 21234) -> Path:
    source = tmp_path / "mlx.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "host": "127.0.0.1",
                "port": port,
                "backend_host": "127.0.0.1",
                "backend_port": backend_port,
                "backend_binary": str(tmp_path / "mlx-serve"),
                "model_dir": str(tmp_path),
                "backend_log": str(tmp_path / "backend.log"),
                "max_waiting": 8,
                "queue_timeout_s": 900,
                "load_timeout_s": 600,
                "request_timeout_s": 7200,
                "max_body_bytes": 50331648,
                "max_response_bytes": 67108864,
                "body_timeout_s": 120,
                "idle_evict_s": 28800,
                "gpu_wired_limit_mb": 118784,
                "backend_start_timeout_s": 60,
                "backend_stop_timeout_s": 15,
                "backend_kill_timeout_s": 5,
                "backend_health_timeout_s": 2,
                "backend_health_probe_interval_s": 30,
                "backend_restart_limit": 3,
                "backend_restart_window_s": 600,
                "graceful_shutdown_s": 1,
                "maintenance_stop_budget_s": 6,
                "backend_runtime": {
                    "context_size": 262144,
                    "max_concurrent": 1,
                    "max_resident_models": 1,
                    "max_resident_mem_gb": 115,
                    "kv_quant": "off",
                    "disable_decode_attn_quant": True,
                    "stall_timeout_s": 1800,
                    "prefill_chunk_tokens": 4096,
                    "prefix_cache_mem_gb": 4,
                    "prefix_cache_disk_gb": 1400,
                    "log_level": "info",
                    "disable_backend_log_file": True,
                    "metrics": True,
                },
                "models": {},
            }
        )
    )
    return source


def make_fake_bin(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)

    scripts = {
        "launchctl": """#!/bin/bash
case "$1" in
    print)
        [[ -f "$FAKE_LAUNCHD_LOADED" ]] || exit 1
        pid="$(cat "$FAKE_LAUNCHD_PID" 2>/dev/null || true)"
        [[ -n "$pid" ]] && echo "	    pid = $pid"
        exit 0
        ;;
    bootout)
        [[ "${FAKE_BOOTOUT_RC:-0}" == "0" ]] || exit 1
        rm -f "$FAKE_LAUNCHD_LOADED" "$FAKE_LAUNCHD_PID"
        exit 0
        ;;
    bootstrap)
        [[ "${FAKE_BOOTSTRAP_RC:-0}" == "0" ]] || exit 1
        touch "$FAKE_LAUNCHD_LOADED"
        printf '%s' "${FAKE_LAUNCHD_PID_VALUE:-}" > "$FAKE_LAUNCHD_PID"
        exit 0
        ;;
esac
exit 0
""",
        "curl": """#!/bin/bash
exit "${FAKE_CURL_RC:-0}"
""",
        "lsof": """#!/bin/bash
printf '%s\\n' "$*" >> "${FAKE_LSOF_LOG:-/dev/null}"
exit "${FAKE_LSOF_RC:-1}"
""",
        "sudo": """#!/bin/bash
exit 0
""",
        "sysctl": """#!/bin/bash
if [[ "$1" == "-n" ]]; then
    echo "${FAKE_SYSCTL_LIMIT:-118784}"
fi
exit 0
""",
    }

    for name, body in scripts.items():
        path = fake_bin / name
        path.write_text(body)
        path.chmod(0o755)

    return fake_bin


def run_script(
    tmp_path: Path,
    config: Path,
    *args: str,
    loaded: bool = False,
    job_pid: str = "",
    curl_rc: str = "0",
    lsof_rc: str = "1",
    bootstrap_rc: str = "0",
    bootout_rc: str = "0",
) -> subprocess.CompletedProcess[str]:
    fake_bin = make_fake_bin(tmp_path)
    env = {
        **dict(os.environ),
        "HOME": str(tmp_path),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "MLX_GATEWAY_CONFIG": str(config),
        "SET_GPU_LIMIT": "0",
        "FAKE_LAUNCHD_LOADED": str(tmp_path / "launchd-loaded"),
        "FAKE_LAUNCHD_PID": str(tmp_path / "launchd-pid"),
        "FAKE_LAUNCHD_PID_VALUE": job_pid,
        "FAKE_CURL_RC": curl_rc,
        "FAKE_LSOF_RC": lsof_rc,
        "FAKE_LSOF_LOG": str(tmp_path / "lsof.log"),
        "FAKE_BOOTSTRAP_RC": bootstrap_rc,
        "FAKE_BOOTOUT_RC": bootout_rc,
    }

    if loaded:
        Path(env["FAKE_LAUNCHD_LOADED"]).touch()
        Path(env["FAKE_LAUNCHD_PID"]).write_text(job_pid)

    return subprocess.run(
        [str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def plist_args(plist_path: Path) -> list[str]:
    with plist_path.open("rb") as stream:
        return plistlib.load(stream)["ProgramArguments"]


def test_stop_boots_out_loaded_job_without_pid(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    plist_target = tmp_path / MANUAL_PLIST
    plist_target.write_text("stale")

    result = run_script(tmp_path, config, "stop", loaded=True, job_pid="")

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "launchd-loaded").exists()
    assert not plist_target.exists()


def test_start_recovers_loaded_job_without_healthy_pid(tmp_path: Path) -> None:
    config = make_config(tmp_path)

    result = run_script(tmp_path, config, "start", loaded=True, job_pid="")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "launchd-loaded").exists()
    assert "Gateway ready" in result.stdout


def test_start_rejects_occupied_port_without_bootstrapping(tmp_path: Path) -> None:
    config = make_config(tmp_path)

    result = run_script(tmp_path, config, "start", lsof_rc="0")

    assert result.returncode == 1
    assert "in use" in result.stderr
    assert not (tmp_path / "launchd-loaded").exists()


def test_failed_start_boots_out_job_and_removes_temporary_plist(tmp_path: Path) -> None:
    config = make_config(tmp_path)

    result = run_script(tmp_path, config, "start", curl_rc="1")

    assert result.returncode == 1
    assert "failed to start" in result.stderr
    assert not (tmp_path / "launchd-loaded").exists()
    assert not (tmp_path / MANUAL_PLIST).exists()


def test_generated_plist_contains_graceful_shutdown_timeout(tmp_path: Path) -> None:
    config = make_config(tmp_path)

    result = run_script(tmp_path, config, "start")

    assert result.returncode == 0, result.stderr
    generated = tmp_path / MANUAL_PLIST
    assert "--timeout-graceful-shutdown" in plist_args(generated)
    assert (
        plist_args(generated)[plist_args(generated).index("--timeout-graceful-shutdown") + 1] == "1"
    )

    repo_args: list[str] = plist_args(REPO_PLIST)
    assert repo_args[repo_args.index("--timeout-graceful-shutdown") + 1] == "90"


def test_stop_kills_gateway_process_after_budget_expires(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    stubborn = subprocess.Popen(
        ["/bin/bash", "-c", "trap '' TERM; sleep 30"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        started = time.monotonic()
        result = run_script(
            tmp_path,
            config,
            "stop",
            loaded=True,
            job_pid=str(stubborn.pid),
        )
        elapsed = time.monotonic() - started

        assert result.returncode == 0, result.stderr
        assert "SIGKILL" in result.stderr
        assert 6 <= elapsed < 20
        stubborn.wait(timeout=5)
    finally:
        if stubborn.poll() is None:
            stubborn.kill()
            stubborn.wait(timeout=5)


def test_start_honors_mlx_gateway_config_override(tmp_path: Path) -> None:
    config = make_config(tmp_path, port=2235)

    result = run_script(tmp_path, config, "start")

    assert result.returncode == 0, result.stderr
    assert "-iTCP:2235" in (tmp_path / "lsof.log").read_text()


def test_script_no_longer_creates_pid_file(tmp_path: Path) -> None:
    config = make_config(tmp_path)

    result = run_script(tmp_path, config, "start")
    assert result.returncode == 0, result.stderr
    result = run_script(tmp_path, config, "stop")
    assert result.returncode == 0, result.stderr

    pid_files = list(tmp_path.rglob("mlx-gateway.pid"))
    assert pid_files == []


def test_repository_mlx_json_stop_budget_is_120_seconds(tmp_path: Path) -> None:
    repo_config = Path(__file__).resolve().parents[1] / "mlx.json"
    data: dict[str, Any] = json.loads(repo_config.read_text())

    assert data["maintenance_stop_budget_s"] == 120
    assert (
        data["graceful_shutdown_s"]
        + data["backend_stop_timeout_s"]
        + data["backend_kill_timeout_s"]
        <= data["maintenance_stop_budget_s"] - 5
    )


def test_start_stale_bootout_writes_audit_lines(tmp_path: Path) -> None:
    """K10/F-T3-09: control-plane kills must be reconstructable from logs."""
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    result = run_script(
        tmp_path,
        config,
        "start",
        loaded=True,
        job_pid="99999999",
        curl_rc="1",
    )
    audit = tmp_path / AUDIT_LOG
    assert audit.exists(), f"no audit log; rc={result.returncode} {result.stderr[:200]}"
    assert audit.stat().st_mode & 0o777 == 0o600, "audit file must be 600 at first write"
    text = audit.read_text(encoding="utf-8")
    assert "action=stale-bootout" in text
    assert "result=ok" in text and "result=fail" in text  # bootout ok, start fail
    assert "action=start-fail-bootout" in text
    assert "uid=" in text and "tty=" in text and "pid_before=" in text
    assert "cmd=" not in text  # argv never logged


def test_start_already_running_branch_audits(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    result = run_script(
        tmp_path,
        config,
        "start",
        loaded=True,
        job_pid=str(os.getpid()),
        curl_rc="0",
    )
    assert "already running" in result.stdout
    audit = tmp_path / AUDIT_LOG
    text = audit.read_text(encoding="utf-8")
    assert "action=start" in text
    assert "reason=already-running" in text
    assert "result=ok" in text


def test_bootstrap_failure_is_audited(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    result = run_script(tmp_path, config, "start", bootstrap_rc="1")
    assert result.returncode == 1
    audit = tmp_path / AUDIT_LOG
    text = audit.read_text(encoding="utf-8")
    assert "action=bootstrap" in text
    assert "result=fail" in text


def test_stop_writes_audit_before_bootout(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    (tmp_path / AUDIT_LOG.parent).mkdir(parents=True)
    run_script(tmp_path, config, "stop", loaded=True, job_pid="")
    audit = tmp_path / AUDIT_LOG
    assert audit.exists()
    text = audit.read_text(encoding="utf-8")
    assert "action=stop" in text
    assert "reason=user-stop" in text
    assert "cmd=" not in text


def test_manual_plist_has_umask_and_tz_log_config(tmp_path: Path) -> None:
    """K11: job-created files 600 (Umask) + TZ-explicit uvicorn logs."""
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(tmp_path, config, "start")
    plist_target = tmp_path / MANUAL_PLIST
    with plist_target.open("rb") as stream:
        payload = plistlib.load(stream)
    assert payload["Umask"] == 0o077
    args = payload["ProgramArguments"]
    assert "--log-config" in args
    assert any(a.endswith("mlx_gateway/uvicorn_log_config.json") for a in args)
    # K15: Uvicorn must not rewrite scope["client"] from XFF on loopback
    assert "--no-proxy-headers" in args


def test_uvicorn_log_config_json_is_loadable(tmp_path: Path) -> None:
    import json
    import logging.config
    from unittest.mock import patch

    cfg_path = SCRIPT.parent / "mlx_gateway" / "uvicorn_log_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    with patch("mlx_gateway.log_config.TzFormatter", TzFormatterForTest):
        logging.config.dictConfig(cfg)  # must not raise


class TzFormatterForTest:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass


def test_tz_formatter_renders_explicit_utc() -> None:
    import logging as std_logging

    from mlx_gateway.log_config import TzFormatter

    record = std_logging.LogRecord("mlx.gateway", std_logging.INFO, "f.py", 1, "hello", None, None)
    record.created = 1762000000.123
    record.msecs = 123
    out = TzFormatter().formatTime(record)
    assert out.endswith("+00:00")
    assert out.startswith("2025-")


def test_stop_bootout_failure_is_audited_fail(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(tmp_path, config, "stop", loaded=True, job_pid="", bootout_rc="1")
    audit = tmp_path / AUDIT_LOG
    text = audit.read_text(encoding="utf-8")
    assert "action=stop" in text
    assert "result=fail" in text


def test_reason_flag_flows_into_audit(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(
        tmp_path,
        config,
        "stop",
        "--reason",
        "planned-maintenance",
        loaded=True,
        job_pid="",
    )
    audit = tmp_path / AUDIT_LOG
    text = audit.read_text(encoding="utf-8")
    assert "reason=planned-maintenance" in text


def test_reason_without_value_is_rejected(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    result = run_script(tmp_path, config, "stop", "--reason")
    assert result.returncode == 2
    assert "--reason requires a value" in result.stderr


def test_reason_is_sanitized_to_single_line(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(
        tmp_path,
        config,
        "stop",
        "--reason",
        "line1\nline2\tplanned",
        loaded=True,
        job_pid="",
    )
    audit = tmp_path / AUDIT_LOG
    lines = [ln for ln in audit.read_text(encoding="utf-8").splitlines() if "action=stop" in ln]
    assert len(lines) == 1
    assert "reason=line1?line2?planned" in lines[0]


def test_reason_structured_text_is_neutralized(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(
        tmp_path,
        config,
        "stop",
        "--reason",
        "maintenance result=ok",
        loaded=True,
        job_pid="",
    )
    audit = tmp_path / AUDIT_LOG
    line = [ln for ln in audit.read_text(encoding="utf-8").splitlines() if "action=stop" in ln][0]
    assert "result=ok" in line  # the real result field, exactly once
    assert line.count("result=") == 1
    assert "reason=maintenance?result?ok" in line


def test_stop_rejected_reports_live_pid_or_unknown(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    proc = subprocess.Popen(["sleep", "30"])
    try:
        run_script(
            tmp_path,
            config,
            "stop",
            loaded=True,
            job_pid=str(proc.pid),
            bootout_rc="1",
        )
    finally:
        proc.kill()
        proc.wait(timeout=5)
    audit = tmp_path / AUDIT_LOG
    line = [ln for ln in audit.read_text(encoding="utf-8").splitlines() if "action=stop" in ln][0]
    assert f"pid_after={proc.pid}" in line
    assert "cleanup=bootout-rejected" in line


def test_stop_rejected_dead_pid_reports_unknown(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    run_script(tmp_path, config, "stop", loaded=True, job_pid="99999999", bootout_rc="1")
    audit = tmp_path / AUDIT_LOG
    line = [ln for ln in audit.read_text(encoding="utf-8").splitlines() if "action=stop" in ln][0]
    assert "pid_after=unknown" in line
    assert "cleanup=bootout-rejected" in line


def test_stale_bootout_ok_but_process_draining_is_audited(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    proc = subprocess.Popen(["sleep", "30"])
    try:
        run_script(
            tmp_path,
            config,
            "start",
            loaded=True,
            job_pid=str(proc.pid),
            curl_rc="1",
        )
    finally:
        proc.kill()
        proc.wait(timeout=5)
    audit = tmp_path / AUDIT_LOG
    line = [
        ln for ln in audit.read_text(encoding="utf-8").splitlines() if "action=stale-bootout" in ln
    ][0]
    assert "cleanup=job-removed-process-draining" in line
    assert f"pid_after={proc.pid}" in line


def test_start_fail_bootout_draining_is_audited(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    (tmp_path / STATE_DIR).mkdir(parents=True)
    proc = subprocess.Popen(["sleep", "30"])
    try:
        run_script(
            tmp_path,
            config,
            "start",
            loaded=False,
            job_pid=str(proc.pid),
            curl_rc="1",
        )
    finally:
        proc.kill()
        proc.wait(timeout=5)
    audit = tmp_path / AUDIT_LOG
    line = [
        ln
        for ln in audit.read_text(encoding="utf-8").splitlines()
        if "action=start-fail-bootout" in ln
    ][0]
    assert "cleanup=job-removed-process-draining" in line
    assert f"pid_after={proc.pid}" in line


def test_committed_plist_template_has_no_proxy_headers() -> None:
    import plistlib

    with REPO_PLIST.open("rb") as stream:
        args = plistlib.load(stream)["ProgramArguments"]
    assert "--no-proxy-headers" in args


@pytest.mark.skipif(os.name != "posix", reason="macOS templates use the POSIX account name")
def test_macos_templates_resolve_home_and_checkout(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    checkout = tmp_path / "Checkout & Python"
    templates = checkout / "mlx"
    templates.mkdir(parents=True)
    renderer = templates / "render-macos-config.py"
    shutil.copyfile(SCRIPT.with_name(renderer.name), renderer)
    for template in SCRIPT.parent.glob("net.alkahomelab.*.plist"):
        shutil.copyfile(template, templates / template.name)
    shutil.copytree(SCRIPT.parent / "logrotate", templates / "logrotate")

    home = tmp_path / "Home & [Logs]"
    home.mkdir()
    output = home / "Application Support" / "launchd"
    command = [sys.executable, str(renderer), str(output)]
    env = {**os.environ, "HOME": str(home)}
    subprocess.run(command, cwd=tmp_path, env=env, check=True, capture_output=True)

    gateway = plistlib.loads((output / REPO_PLIST.name).read_bytes())
    assert gateway["WorkingDirectory"] == str(checkout)
    assert gateway["ProgramArguments"][0] == str(checkout / ".venv/bin/python")
    assert gateway["EnvironmentVariables"]["MLX_GATEWAY_CONFIG"] == str(templates / "mlx.json")

    log_dir = home / "Library/Logs/alka-homelab"
    assert gateway["StandardOutPath"] == str(log_dir / "mlx-gateway.log")
    watchdog = plistlib.loads((output / "net.alkahomelab.mlx-watch.plist").read_bytes())
    assert watchdog["ProgramArguments"][1] == str(templates / "mlx-watch.py")
    assert watchdog["StandardOutPath"] == str(log_dir / "mlx-watch.log")

    rotation = plistlib.loads((output / "net.alkahomelab.logrotate.plist").read_bytes())
    configs = sorted((output / "logrotate").glob("*.logrotate"))
    assert len(configs) == 4
    assert sorted(rotation["ProgramArguments"][3:]) == [str(path) for path in configs]
    audit_config = (output / "logrotate/mlx-control.logrotate").read_text(encoding="utf-8")
    assert f'/Home & [[]Logs]/Library/Logs/alka-homelab/{AUDIT_LOG.name}" {{' in audit_config
    assert "${OPERATOR}" not in audit_config

    repeated = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert repeated.returncode != 0
    assert "output directory already exists" in repeated.stderr
