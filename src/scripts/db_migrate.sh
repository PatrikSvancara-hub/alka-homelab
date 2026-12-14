set -euo pipefail

PYTHON="${PYTHON:-.venv/bin/python}"
ALEMBIC="${ALEMBIC:-.venv/bin/alembic -c src/db/alembic.ini}"
MAX_RETRIES=10

[ -x "${PYTHON}" ] || { echo "Runtime Python not found: ${PYTHON}" >&2; exit 1; }
[ -x .venv/bin/alembic ] || { echo "Runtime Alembic not found: .venv/bin/alembic" >&2; exit 1; }


echo "Running Alka-Homelab SQL migrations..."
"${PYTHON}" - <<'PYEOF'
import asyncio
import asyncpg
import os
from pathlib import Path

MIGRATIONS_DIR = Path("src/db/versions/alka")

SQL_FILES = [
    "000_init_schema.sql",
    "001_add_web_search_columns.sql",
    "002_add_session_source_columns.sql",
    "003_add_audit_log.sql",
    "004_add_conversation_summaries.sql",
    "005_add_indexes_and_notifications_error.sql",
    "006_add_user_id_to_projects.sql",
    "007_add_image_continuity.sql",
    "008_add_reset_recommended.sql",
    "009_create_admin_user.sql",
]

async def run():
    db_url = os.environ["DATABASE_URL"]
    conn_str = db_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(conn_str)
    try:
        for filename in SQL_FILES:
            path = MIGRATIONS_DIR / filename
            if not path.exists():
                print(f"  SKIP {filename} (file not found)")
                continue
            sql = path.read_text()
            await conn.execute(sql)
            print(f"  OK   {filename}")
    finally:
        await conn.close()

asyncio.run(run())
print("Alka-Homelab SQL migrations complete.")
PYEOF

for attempt in $(seq 1 $MAX_RETRIES); do
  echo "Migration attempt $attempt/$MAX_RETRIES..."

  OUTPUT=$($ALEMBIC upgrade head 2>&1) && {
    echo "$OUTPUT"
    echo "Migrations completed successfully."
    exit 0
  }

  echo "$OUTPUT"

  if echo "$OUTPUT" | grep -qE "Can't locate revision"; then
    echo "Stale revision in alka_alembic_version — clearing via SQL..."
    "${PYTHON}" - <<'PYEOF'
import asyncio
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine
from src.core.config import settings

async def clear():
    engine = create_async_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.execute(sqlalchemy.text("DELETE FROM alka_alembic_version"))
    await engine.dispose()
    print("alka_alembic_version cleared")

asyncio.run(clear())
PYEOF
    continue
  fi

  REVISION=$(echo "$OUTPUT" | grep -oE 'Running upgrade .* -> ([a-z0-9]+)' | tail -1 | grep -oE '[a-z0-9]+$')

  if [ -z "$REVISION" ]; then
    echo "Migration failed with an unrecoverable error (no revision found)."
    exit 1
  fi

  if echo "$OUTPUT" | grep -qE "DuplicateColumn|DuplicateTable|DuplicateObject|UndefinedObject|UndefinedTable|already exists|does not exist"; then
    echo "Schema object drift (exists / missing from a stamped-over revision) for revision $REVISION — stamping and retrying..."
    $ALEMBIC stamp "$REVISION"
  else
    echo "Migration failed with an unrecoverable error."
    exit 1
  fi
done

echo "Migration failed after $MAX_RETRIES attempts."
exit 1
