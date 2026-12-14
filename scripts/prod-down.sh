set -euo pipefail

if grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
    echo "Legacy Lima deployment is unsupported on WSL2; see documentations/PROD_SETUP.md." >&2
    exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
    if ! command -v limactl >/dev/null 2>&1; then
        echo "✗ Neither 'docker' nor 'limactl' found on PATH." >&2
        exit 1
    fi
    SCRIPT_REL=$(basename "$0")
    REPO_ABS=$(cd "$(dirname "$0")/.." && pwd -P)
    exec limactl shell "${ALKA_LIMA_INSTANCE:-alka-homelab}" -- \
        bash -c 'repo=$1; script=$2; shift 2; cd "$repo" && exec bash "./scripts/$script" "$@"' \
        bash "$REPO_ABS" "$SCRIPT_REL" "$@"
fi

cd "$(dirname "$0")/.."

echo "→ Removing PROD overlay (cloudflared) — LAN stack keeps running"
docker compose up -d --remove-orphans

echo
if docker ps --format '{{.Names}}' | grep -q '^alka-homelab-cloudflared$'; then
    echo "✗ cloudflared still present — manual investigation needed:"
    docker ps --filter 'name=cloudflared'
    exit 1
fi
echo "✓ cloudflared removed. Public tunnel is offline."
echo
echo "Stack status:"
docker compose ps
