set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=1
fi

LIMA_VM="${OWU_LIMA_VM:-alka-homelab}"
PG_CONTAINER="${OWU_PG_CONTAINER:-alka-homelab-postgres-1}"
OWU_CONTAINER="${OWU_CONTAINER:-open-webui}"
DB_USER="${POSTGRES_USER:-user}"
DB_NAME="${POSTGRES_DB:-homelab}"
TARGET_STAMP="a0b1c2d3e4f5"
EXPECTED_HEAD="461111b60977"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TS="$(date +%Y%m%d_%H%M%S)"
DUMP_LOCAL="${REPO_ROOT}/owu_premigration_${TS}.dump"

log() { printf '\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '\033[1;33m[%s] WARN: %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '\033[1;31m[%s] FATAL: %s\033[0m\n' "$(date +%H:%M:%S)" "$*" >&2; exit 1; }

run_or_show() {
    if [[ $DRY_RUN -eq 1 ]]; then
        printf '    DRY-RUN $ %s\n' "$*"
    else
        eval "$@"
    fi
}

log "Step 0: preconditions"
command -v limactl >/dev/null || die "limactl not on PATH"
limactl list --format '{{.Name}}\t{{.Status}}' | grep -q "^${LIMA_VM}.*Running" \
    || die "lima VM '${LIMA_VM}' is not running"

container_running() {
    limactl shell "${LIMA_VM}" -- docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null | grep -q true
}
container_running "${PG_CONTAINER}" || die "container '${PG_CONTAINER}' not running"
container_running "${OWU_CONTAINER}" || die "container '${OWU_CONTAINER}' not running"

current_rev=$(limactl shell "${LIMA_VM}" -- docker exec "${PG_CONTAINER}" \
    psql -U "${DB_USER}" -d "${DB_NAME}" -tA \
    -c "SELECT version_num FROM alembic_version;" | tr -d '[:space:]')
log "Current alembic_version = '${current_rev}'"

if [[ "${current_rev}" == "${EXPECTED_HEAD}" ]]; then
    log "Already at head (${EXPECTED_HEAD}) — nothing to do."
    exit 0
fi
if [[ "${current_rev}" != "r0s1t2u3v4w5" && "${current_rev}" != "${TARGET_STAMP}" ]]; then
    die "Unexpected alembic_version='${current_rev}'. Expected 'r0s1t2u3v4w5' or '${TARGET_STAMP}'. Bailing — investigate manually."
fi

log "Step 1: snapshot DB to ${DUMP_LOCAL}"
run_or_show "limactl shell ${LIMA_VM} -- docker exec ${PG_CONTAINER} pg_dump -U ${DB_USER} -d ${DB_NAME} -Fc -f /tmp/owu_premigration_${TS}.dump"
run_or_show "limactl shell ${LIMA_VM} -- docker cp ${PG_CONTAINER}:/tmp/owu_premigration_${TS}.dump /tmp/owu_premigration_${TS}.dump"
run_or_show "limactl copy ${LIMA_VM}:/tmp/owu_premigration_${TS}.dump ${DUMP_LOCAL}"
if [[ $DRY_RUN -eq 0 ]]; then
    [[ -s "${DUMP_LOCAL}" ]] || die "Snapshot file is empty: ${DUMP_LOCAL}"
    log "Snapshot OK: $(ls -lh "${DUMP_LOCAL}" | awk '{print $5}')"
fi

if [[ "${current_rev}" == "r0s1t2u3v4w5" ]]; then
    log "Step 2: stamp alembic_version r0s1t2u3v4w5 -> ${TARGET_STAMP}"
    run_or_show "limactl shell ${LIMA_VM} -- docker exec ${PG_CONTAINER} psql -U ${DB_USER} -d ${DB_NAME} -c \"UPDATE alembic_version SET version_num = '${TARGET_STAMP}' WHERE version_num = 'r0s1t2u3v4w5';\""
else
    log "Step 2: already stamped at ${TARGET_STAMP} — skipping"
fi

log "Step 3: alembic upgrade head"
run_or_show "limactl shell ${LIMA_VM} -- docker exec ${OWU_CONTAINER} bash -c 'cd /app/backend && alembic -c open_webui/migrations/alembic.ini upgrade head'"

log "Step 4: restart ${OWU_CONTAINER}"
run_or_show "limactl shell ${LIMA_VM} -- docker restart ${OWU_CONTAINER}"

if [[ $DRY_RUN -eq 1 ]]; then
    log "Dry run complete — no changes made."
    exit 0
fi

log "Step 4b: wait for healthy"
SECONDS=0
until [[ "$(limactl shell ${LIMA_VM} -- docker inspect -f '{{.State.Health.Status}}' ${OWU_CONTAINER} 2>/dev/null)" == "healthy" ]]; do
    if (( SECONDS > 180 )); then
        die "open-webui did not become healthy within 3 min. Check: limactl shell ${LIMA_VM} -- docker logs --tail 200 ${OWU_CONTAINER}"
    fi
    sleep 2
done
log "open-webui healthy."

log "Step 5: verify"
new_rev=$(limactl shell "${LIMA_VM}" -- docker exec "${PG_CONTAINER}" \
    psql -U "${DB_USER}" -d "${DB_NAME}" -tA \
    -c "SELECT version_num FROM alembic_version;" | tr -d '[:space:]')
[[ "${new_rev}" == "${EXPECTED_HEAD}" ]] || die "alembic_version='${new_rev}' but expected '${EXPECTED_HEAD}'"
log "alembic_version = ${new_rev} ✓"

kf_cols=$(limactl shell "${LIMA_VM}" -- docker exec "${PG_CONTAINER}" \
    psql -U "${DB_USER}" -d "${DB_NAME}" -tA \
    -c "SELECT column_name FROM information_schema.columns WHERE table_name='knowledge_file' AND column_name='directory_id';" | tr -d '[:space:]')
[[ "${kf_cols}" == "directory_id" ]] || die "knowledge_file.directory_id still missing"
log "knowledge_file.directory_id present ✓"

kd_exists=$(limactl shell "${LIMA_VM}" -- docker exec "${PG_CONTAINER}" \
    psql -U "${DB_USER}" -d "${DB_NAME}" -tA \
    -c "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='knowledge_directory');" | tr -d '[:space:]')
[[ "${kd_exists}" == "t" ]] || die "knowledge_directory table still missing"
log "knowledge_directory table exists ✓"

log "Done. Snapshot retained at ${DUMP_LOCAL}."
log "Next: re-run 'uv run pytest tests/functional_owu/ -v' with OWU_ADMIN_TOKEN exported."
