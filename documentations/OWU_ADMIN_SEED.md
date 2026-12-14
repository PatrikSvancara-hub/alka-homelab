# Seeding admin users — operator guide

The OWU API surface does **not** allow creating or promoting admin users.
The `admin_role_guard` mounted into the OWU container
(`openwebui/patches/admin_role_guard.py`) returns HTTP 400 for any of:

| Path | Form field that triggers the guard |
|---|---|
| `POST /api/v1/auths/add` | `role: "admin"` |
| `POST /api/v1/users/{user_id}/update` | `role: "admin"` |

New admin accounts must therefore be seeded **directly in Postgres** by
the operator. This guide documents the two safe workflows.

The commands use the default PostgreSQL user `user` and database `homelab`.
If you configured different values, use your `POSTGRES_USER` and `POSTGRES_DB`.

> Demoting an existing admin to user (`role: "user"`) **is** still
> allowed via the API — the guard blocks elevation only, never reduction.

## Schema reference

OWU stores accounts across two tables (both in the `public` schema):

| Table | Key columns | Purpose |
|---|---|---|
| `user` | `id` (uuid), `email`, `name`, `role`, `profile_image_url`, `last_active_at`, `created_at`, `updated_at` | Profile + role |
| `auth` | `id` (FK → `user.id`), `email`, `password` (bcrypt), `active` | Login credentials |

`role` is a plain `text` column with three accepted values: `"user"`,
`"admin"`, `"pending"` — there is no DB-side enum constraint, so a bad
string would silently break the application until corrected.

## Workflow A — promote an existing user (recommended)

This is the safe, repeatable pattern. Create the account via the OWU UI
(or the API with `role: "user"`), then flip the role in Postgres.

```bash
# 1. Create the user via API (or via OWU UI Admin → Users → Add User).
ADMIN_TOKEN="$(grep '^OPENWEBUI_ADMIN_TOKEN=' .env | cut -d= -f2)"
NEW_EMAIL=second-admin@example.com

curl -sS -X POST "http://localhost:3000/api/v1/auths/add" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{
    \"name\": \"Second Admin\",
    \"email\": \"${NEW_EMAIL}\",
    \"password\": \"ChangeMe!2026\",
    \"role\": \"user\"
  }"

# 2. Confirm the row exists and is currently role=user.
docker compose exec postgres psql -U user -d homelab -c \
  "SELECT id, email, role FROM public.\"user\" WHERE email='${NEW_EMAIL}';"

# 3. Flip role → admin.
docker compose exec postgres psql -U user -d homelab -c \
  "UPDATE public.\"user\" SET role='admin', updated_at=EXTRACT(EPOCH FROM NOW())::bigint WHERE email='${NEW_EMAIL}';"

# 4. Verify.
docker compose exec postgres psql -U user -d homelab -c \
  "SELECT id, email, role FROM public.\"user\" WHERE email='${NEW_EMAIL}';"
# → role | admin
```

The new admin can sign in immediately — no OWU restart needed; role is
re-evaluated per request from the DB row.

## Workflow B — full direct insert (no API touch)

Use only when the API is unavailable (e.g. bootstrap on a fresh DB).
Requires generating a bcrypt hash for the password manually.

```bash
# 1. Generate a bcrypt hash for the password (matches OWU's passlib format).
NEW_PASSWORD='ChangeMe!2026'
PWHASH="$(uv run python -c "
import bcrypt, sys
print(bcrypt.hashpw(sys.argv[1].encode(), bcrypt.gensalt()).decode())
" "${NEW_PASSWORD}")"
echo "${PWHASH}"
# → $2b$12$....

# 2. Pick a UUID for the new account.
NEW_ID="$(uv run python -c 'import uuid; print(uuid.uuid4())')"
NEW_EMAIL=bootstrap-admin@example.com
NEW_NAME='Bootstrap Admin'

# 3. Insert both rows in one transaction.
docker compose exec -T postgres psql -U user -d homelab <<SQL
BEGIN;

INSERT INTO public."user" (id, email, name, role, profile_image_url, last_active_at, created_at, updated_at)
VALUES (
  '${NEW_ID}',
  '${NEW_EMAIL}',
  '${NEW_NAME}',
  'admin',
  '/user.png',
  EXTRACT(EPOCH FROM NOW())::bigint,
  EXTRACT(EPOCH FROM NOW())::bigint,
  EXTRACT(EPOCH FROM NOW())::bigint
);

INSERT INTO public.auth (id, email, password, active)
VALUES (
  '${NEW_ID}',
  '${NEW_EMAIL}',
  '${PWHASH}',
  true
);

COMMIT;
SQL

# 4. Verify both rows landed and are linked.
docker compose exec postgres psql -U user -d homelab -c "
SELECT u.id, u.email, u.role, a.active
FROM public.\"user\" u
JOIN public.auth a USING (id)
WHERE u.email='${NEW_EMAIL}';"
```

The new admin can now sign in at `/auth` with `${NEW_EMAIL}` /
`${NEW_PASSWORD}`. Change the password immediately from the OWU UI
(Settings → Account).

## Demoting an admin to user

Admin → user demotion is allowed via the regular API; no DB write needed:

```bash
ADMIN_TOKEN="$(grep '^OPENWEBUI_ADMIN_TOKEN=' .env | cut -d= -f2)"
USER_ID=<uuid-of-admin-to-demote>

curl -sS -X POST "http://localhost:3000/api/v1/users/${USER_ID}/update" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"role": "user"}'
```

If you would rather do it in Postgres for symmetry with the seed flow:

```bash
docker compose exec postgres psql -U user -d homelab -c \
  "UPDATE public.\"user\" SET role='user', updated_at=EXTRACT(EPOCH FROM NOW())::bigint WHERE email='<email>';"
```

## Audit — list every admin

```bash
docker compose exec postgres psql -U user -d homelab -c \
  "SELECT email, role, to_timestamp(created_at) AS created FROM public.\"user\" WHERE role='admin' ORDER BY created_at;"
```

## Verify the guard is wired correctly

After an OWU image update or compose recreate:

```bash
docker exec open-webui grep -nE 'assert_not_admin' \
  /app/backend/open_webui/routers/auths.py \
  /app/backend/open_webui/routers/users.py
# Expected — one hit per file:
#   .../auths.py:<line>:    assert_not_admin(form_data.role, action="add_user")
#   .../users.py:<line>:    assert_not_admin(form_data.role, action="update_user")
```

If a hit is missing, the brand-patch `sed` in `docker-compose.yml` failed
silently. The container would have died at startup with
`FATAL: admin_role_guard patch missed in <file>` in its logs — inspect
`docker logs open-webui` and update the `sed` pattern to match the new
upstream layout.

## End-to-end smoke test

```bash
ADMIN_TOKEN="$(grep '^OPENWEBUI_ADMIN_TOKEN=' .env | cut -d= -f2)"

# Should return HTTP 400 with detail mentioning add_user.
curl -sS -o /tmp/r1 -w "HTTP %{http_code}\n" -X POST \
  "http://localhost:3000/api/v1/auths/add" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"name":"Smoke","email":"smoke-admin@test","password":"x","role":"admin"}'
cat /tmp/r1 ; echo

# Should return HTTP 200 (sanity — legitimate role=user still works).
curl -sS -o /tmp/r2 -w "HTTP %{http_code}\n" -X POST \
  "http://localhost:3000/api/v1/auths/add" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"name":"Smoke","email":"smoke-user@test","password":"x","role":"user"}'
cat /tmp/r2 ; echo

# Cleanup the sanity user.
docker compose exec postgres psql -U user -d homelab -c \
  "DELETE FROM public.auth  WHERE email='smoke-user@test';
   DELETE FROM public.\"user\" WHERE email='smoke-user@test';"
```

For full pytest coverage run `tests/functional_owu/test_admin_role_block.py`
(see `tests/functional_owu/conftest.py` for the `OWU_ADMIN_TOKEN` env
setup).

## Reference files

- `openwebui/patches/admin_role_guard.py` — `OwuRole` enum + `assert_not_admin()` helper
- `docker-compose.yml` (`open-webui.command`) — brand-patch `sed` that injects `assert_not_admin` into both OWU routers; includes `FATAL:` guards so a missed patch hard-fails container startup
- `tests/functional_owu/test_admin_role_block.py` — 4 cases (2 negative, 2 sanity) covering both endpoints
- `documentations/SIGNIN_LOCKOUT.md` — sibling guide for the Redis-backed login lockout
