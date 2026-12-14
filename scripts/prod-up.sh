set -euo pipefail

if grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
    echo "Legacy Lima deployment is unsupported on WSL2; see documentations/PROD_SETUP.md." >&2
    exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
    if ! command -v limactl >/dev/null 2>&1; then
        echo "✗ Neither 'docker' nor 'limactl' found on PATH." >&2
        echo "  Install Lima (brew install lima) or run this script inside your Lima VM." >&2
        exit 1
    fi
    SCRIPT_REL=$(basename "$0")
    REPO_ABS=$(cd "$(dirname "$0")/.." && pwd -P)
    exec limactl shell "${ALKA_LIMA_INSTANCE:-alka-homelab}" -- \
        bash -c 'repo=$1; script=$2; shift 2; cd "$repo" && exec bash "./scripts/$script" "$@"' \
        bash "$REPO_ABS" "$SCRIPT_REL" "$@"
fi

cd "$(dirname "$0")/.."

if [[ ! -f .env.prod ]]; then
    cat <<'EOF' >&2
✗ .env.prod missing.

Copy the template and fill in CF_TUNNEL_TOKEN + EXTERNAL_DOMAIN:

    cp .env.prod.example .env.prod
    nano .env.prod

Full guide: documentations/PROD_SETUP.md
EOF
    exit 1
fi

if grep -q 'CHANGE_ME_paste_full_token' .env.prod; then
    echo "✗ .env.prod still contains the CHANGE_ME placeholder for CF_TUNNEL_TOKEN." >&2
    echo "  Paste the real token from CF dashboard (Step 2 in documentations/PROD_SETUP.md)." >&2
    exit 1
fi

echo "→ Activating PROD overlay (LAN stays up, cloudflared added)"
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    --env-file .env --env-file .env.prod \
    up -d

echo
echo "→ Tailing cloudflared for 10s — look for 'Registered tunnel connection'"
timeout 10 docker logs -f alka-homelab-cloudflared 2>&1 | head -40 || true

echo
echo "Stack status:"
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    --env-file .env --env-file .env.prod \
    ps
