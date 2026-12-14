#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="${MLX_GATEWAY_CONFIG:-$ROOT/mlx/mlx.json}"
PYTHON="$ROOT/.venv/bin/python"
LOG_FILE="$HOME/Library/Logs/alka-homelab/mlx-gateway.log"
AUDIT_LOG="${MLX_CONTROL_AUDIT_LOG:-$HOME/Library/Logs/alka-homelab/control-plane-audit.log}"
MANUAL_LABEL="net.alkahomelab.mlx-gateway.manual"
MANUAL_PLIST="$HOME/Library/Application Support/alka-homelab/$MANUAL_LABEL.plist"
DOMAIN="gui/$(id -u)"

read -r PORT BACKEND_PORT GPU_WIRED_LIMIT_MB GRACEFUL_SHUTDOWN_S STOP_BUDGET_S < <(
    "$PYTHON" - "$CONFIG" <<'PY'
import json
import sys

cfg = json.load(open(sys.argv[1]))
print(
    cfg["port"],
    cfg["backend_port"],
    cfg["gpu_wired_limit_mb"],
    int(cfg["graceful_shutdown_s"]),
    int(cfg["maintenance_stop_budget_s"]),
)
PY
)
SET_GPU_LIMIT="${SET_GPU_LIMIT:-1}"

# After API keys are enabled the gateway's /health requires the admin header;
# probe with it when the environment provides one (same source as the plist
# env passthrough).
health_probe() {
    local url="$1"
    local timeout="${2:-2}"

    if [[ -n "${MLX_EXPECTED_ADMIN_HEADER:-}" ]]; then
        curl -fsS --max-time "$timeout" -H "X-Alka-Mlx: ${MLX_EXPECTED_ADMIN_HEADER}" "$url"
    else
        curl -fsS --max-time "$timeout" "$url"
    fi
}

set_gpu_limit() {
    [[ "$SET_GPU_LIMIT" == "1" ]] || return 0

    echo "Raising GPU wired-memory limit to ${GPU_WIRED_LIMIT_MB} MB (sudo)..."
    if sudo sysctl -w iogpu.wired_limit_mb="$GPU_WIRED_LIMIT_MB" >/dev/null 2>&1; then
        local applied_limit
        applied_limit="$(sysctl -n iogpu.wired_limit_mb)"
        printf '%s GPU wired-memory limit applied: requested=%sMB actual=%sMB\n' \
            "$(date '+%Y-%m-%dT%H:%M:%S%z')" \
            "$GPU_WIRED_LIMIT_MB" \
            "$applied_limit" | tee -a "$LOG_FILE"
    else
        echo "Failed to set iogpu.wired_limit_mb; gateway was not started" >&2
        return 1
    fi
}

job_loaded() {
    launchctl print "$DOMAIN/$MANUAL_LABEL" >/dev/null 2>&1
}

job_pid() {
    local pid
    pid="$(launchctl print "$DOMAIN/$MANUAL_LABEL" 2>/dev/null |
        awk '/^[[:space:]]*pid =/{print $3; exit}')" || true
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] && echo "$pid"
}

process_identity() {
    ps -o lstart= -p "$1" 2>/dev/null || true
}

# F-T3-09 (K10): structured control-plane audit trail. Fields per plan:
# time+TZ, user/UID, tty, action, reason, result, pid before/after. NEVER
# env, headers or argv (a process command line can carry secrets). First
# creation is 0600 via umask. Direct launchctl use outside this script
# stays unaudited — the runbook must acknowledge that limit.
audit_control() {
    local action="$1" reason="$2" result="$3" pid_before="${4:-none}" pid_after="${5:-none}" detail="${6:-}"
    local tty user uid
    tty="$(ps -o tty= -p $$ 2>/dev/null | tr -d ' ' || true)"
    [[ -z "$tty" || "$tty" == "??" ]] && tty="no-tty"
    user="$(id -un 2>/dev/null || echo unknown)"
    uid="$(id -u 2>/dev/null || echo unknown)"
    mkdir -p "$(dirname "$AUDIT_LOG")" 2>/dev/null || true
    (
        umask 077
        printf '%s user=%s uid=%s tty=%s action=%s reason=%s result=%s pid_before=%s pid_after=%s %s\n' \
            "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$user" "$uid" "$tty" "$action" "$reason" \
            "$result" "$pid_before" "$pid_after" "$detail" >> "$AUDIT_LOG"
    ) 2>/dev/null || true
}

wait_for_job_removal() {
    for _ in {1..40}; do
        job_loaded || return 0
        sleep 0.25
    done

    return 1
}

wait_for_port_release() {
    for _ in $(seq 1 $((STOP_BUDGET_S * 4))); do
        lsof -nP -iTCP:"$1" -sTCP:LISTEN -t >/dev/null 2>&1 || return 0
        sleep 0.25
    done

    return 1
}

write_manual_plist() {
    "$PYTHON" - "$MANUAL_PLIST" "$MANUAL_LABEL" "$ROOT" "$CONFIG" "$LOG_FILE" \
        "$PORT" "$GRACEFUL_SHUTDOWN_S" <<'PY'
import plistlib
import json
import os
import sys
from pathlib import Path

target, label, root, config, log_file, port, graceful = sys.argv[1:]
payload = {
    "Label": label,
    "ProgramArguments": [
        str(Path(root) / ".venv/bin/python"),
        "-m", "uvicorn", "mlx_gateway.app:create_app", "--factory",
        "--host", "127.0.0.1", "--port", port, "--workers", "1",
        "--no-access-log",
        # K15: loopback peer is the truth; never let Uvicorn rewrite
        # scope["client"] from client-supplied X-Forwarded-For.
        "--no-proxy-headers",
        "--log-config", f"{root}/mlx/mlx_gateway/uvicorn_log_config.json",
        "--timeout-graceful-shutdown", graceful,
    ],
    # K11: files the job creates (logs) must never be world-readable.
    "Umask": 0o077,
    "WorkingDirectory": root,
    "EnvironmentVariables": {
        "PYTHONPATH": f"{root}/mlx:{root}",
        "MLX_GATEWAY_CONFIG": config,
    },
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 10,
    "StandardOutPath": log_file,
    "StandardErrorPath": log_file,
}

configured = json.loads(Path(config).read_text(encoding="utf-8"))
for name in configured.get("engine", {}).get("env_passthrough", []):
    if isinstance(name, str) and name in os.environ:
        payload["EnvironmentVariables"][name] = os.environ[name]

with open(target, "wb") as stream:
    plistlib.dump(payload, stream)
PY
}

ACTION="${1:-status}"
shift || true
REASON="unspecified"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --reason)
            if [[ $# -lt 2 ]]; then
                echo "--reason requires a value" >&2
                exit 2
            fi
            # allowlist charset, bounded — one audit field per key, never
            # injectable structure; operators must not put secrets in reason
            REASON="$(printf '%s' "$2" | tr -c 'A-Za-z0-9._:/-' '?' | cut -c1-80)"
            [[ -z "$REASON" ]] && REASON="unspecified"
            shift 2
            ;;
        *)
            shift
            ;;
    esac
done

case "$ACTION" in
    start)
        if job_loaded; then
            pid="$(job_pid || true)"

            if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null &&
                health_probe "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
                audit_control start already-running ok none "$pid"
                echo "Gateway already running (PID $pid)"
                exit 0
            fi

            echo "Booting out stale loaded job without a healthy process..."
            reason="unhealthy-or-missing-pid"
            [[ "$REASON" != "unspecified" ]] && reason="$REASON"
            if launchctl bootout "$DOMAIN/$MANUAL_LABEL" >/dev/null 2>&1; then
                if wait_for_job_removal; then
                    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
                        audit_control stale-bootout "$reason" ok "${pid}" "${pid}" "cleanup=job-removed-process-draining"
                    else
                        audit_control stale-bootout "$reason" ok "${pid:-none}" none "cleanup=ok"
                    fi
                else
                    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
                        audit_control stale-bootout "$reason" fail "${pid}" "${pid}" "cleanup=still-loaded"
                    else
                        audit_control stale-bootout "$reason" fail "${pid:-none}" unknown "cleanup=still-loaded"
                    fi
                    echo "launchd kept the stale job loaded; inspect manually" >&2
                    exit 1
                fi
            else
                if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
                    audit_control stale-bootout "$reason" fail "${pid}" "${pid}" "cleanup=bootout-rejected"
                else
                    audit_control stale-bootout "$reason" fail "${pid:-none}" unknown "cleanup=bootout-rejected"
                fi
                echo "launchd kept the stale job loaded; inspect manually" >&2
                exit 1
            fi
        fi

        if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
            audit_control start port-in-use fail none none
            echo "Port $PORT is in use; existing listener was not touched" >&2
            exit 1
        fi

        mkdir -p "$(dirname "$MANUAL_PLIST")" "$(dirname "$LOG_FILE")"
        set_gpu_limit
        write_manual_plist

        if ! launchctl bootstrap "$DOMAIN" "$MANUAL_PLIST"; then
            audit_control bootstrap launchd-rejected fail none none
            rm -f "$MANUAL_PLIST"
            echo "launchctl bootstrap failed; temporary plist removed" >&2
            exit 1
        fi

        for _ in {1..40}; do
            if health_probe "http://127.0.0.1:$PORT/health" 1 >/dev/null 2>&1; then
                audit_control start ready ok none "$(job_pid || true)"
                echo "Gateway ready on 127.0.0.1:$PORT (backend starts on first inference)"
                exit 0
            fi
            sleep 0.25
        done

        fail_pid="$(job_pid || true)"
        if ! launchctl bootout "$DOMAIN/$MANUAL_LABEL" >/dev/null 2>&1; then
            post_pid="$(job_pid || true)"
            audit_control start-fail-bootout health-timeout fail "${fail_pid:-none}" "${post_pid:-unknown}" "cleanup=bootout-rejected"
        elif ! wait_for_job_removal; then
            post_pid="$(job_pid || true)"
            audit_control start-fail-bootout health-timeout fail "${fail_pid:-none}" "${post_pid:-unknown}" "cleanup=still-loaded"
        elif [[ -n "$fail_pid" ]] && kill -0 "$fail_pid" 2>/dev/null; then
            audit_control start-fail-bootout health-timeout fail "${fail_pid}" "${fail_pid}" "cleanup=job-removed-process-draining"
        else
            audit_control start-fail-bootout health-timeout fail "${fail_pid:-none}" none "cleanup=ok"
        fi
        rm -f "$MANUAL_PLIST"
        echo "Gateway failed to start; temporary plist removed; see $LOG_FILE" >&2
        exit 1
        ;;
    stop)
        stopped_pid=""
        identity=""
        pid="$(job_pid || true)"

        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            stopped_pid="$pid"
            identity="$(process_identity "$pid")"
        fi

        if job_loaded; then
            stop_reason="user-stop"
            [[ "$REASON" != "unspecified" ]] && stop_reason="$REASON"
            if launchctl bootout "$DOMAIN/$MANUAL_LABEL" >/dev/null 2>&1; then
                if [[ -n "$stopped_pid" ]] && kill -0 "$stopped_pid" 2>/dev/null; then
                    audit_control stop "$stop_reason" ok "${stopped_pid}" "${stopped_pid}" "cleanup=process-still-draining"
                else
                    audit_control stop "$stop_reason" ok "${stopped_pid:-none}" none "cleanup=ok"
                fi
            else
                if [[ -n "$stopped_pid" ]] && kill -0 "$stopped_pid" 2>/dev/null; then
                    audit_control stop "$stop_reason" fail "${stopped_pid}" "${stopped_pid}" "cleanup=bootout-rejected"
                else
                    audit_control stop "$stop_reason" fail "${stopped_pid:-none}" unknown "cleanup=bootout-rejected"
                fi
            fi
        fi

        if [[ -n "$stopped_pid" ]]; then
            deadline=$(( $(date +%s) + STOP_BUDGET_S ))

            while kill -0 "$stopped_pid" 2>/dev/null &&
                (( $(date +%s) < deadline )); do
                sleep 0.25
            done

            if kill -0 "$stopped_pid" 2>/dev/null; then
                current_identity="$(process_identity "$stopped_pid")"

                if [[ -n "$identity" && "$current_identity" == "$identity" ]]; then
                    echo "Gateway PID $stopped_pid outlived the ${STOP_BUDGET_S}s budget; SIGKILL" >&2
                    audit_control sigkill "stop-budget-${STOP_BUDGET_S}s" attempted "$stopped_pid" "$stopped_pid"
                    kill -9 "$stopped_pid" 2>/dev/null || true

                    for _ in {1..20}; do
                        kill -0 "$stopped_pid" 2>/dev/null || break
                        sleep 0.25
                    done
                else
                    echo "PID $stopped_pid is no longer the gateway process; not signalling" >&2
                fi
            fi
        fi

        rm -f "$MANUAL_PLIST"

        if ! wait_for_port_release "$PORT"; then
            echo "Gateway port $PORT is still occupied; listener was not touched" >&2
            exit 1
        fi

        if lsof -nP -iTCP:"$BACKEND_PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
            echo "Backend port $BACKEND_PORT is still occupied; unverified process was not killed" >&2
            exit 1
        fi

        if [[ -z "$stopped_pid" ]] && ! job_loaded; then
            echo "Gateway is not running"
        else
            echo "Gateway stopped"
        fi
        ;;
    status)
        pid="$(job_pid || true)"

        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            echo "Gateway PID $pid on 127.0.0.1:$PORT"
            health_probe "http://127.0.0.1:$PORT/health"
            echo
        elif job_loaded; then
            echo "Job loaded but no live gateway process; run stop then start" >&2
            exit 1
        else
            echo "Gateway is not running"
            exit 1
        fi
        ;;
    *)
        echo "Usage: $0 {start|stop|status}" >&2
        exit 2
        ;;
esac
