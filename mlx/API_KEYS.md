# MLX gateway API keys

Run all key commands from the repository root on the gateway Mac, as the same
account that runs the gateway. The default store, `mlx/keys.json`, is
git-ignored and keeps hashes of the secrets. If `api_keys.store` in
[`mlx.json`](mlx.json) points elsewhere, set `KEY_STORE` to that path and pass
`--store "$KEY_STORE"` before the subcommand. Key changes take effect on the
next request.

## Set up the admin pair

[Generate two separate secrets](../README.md#generating-local-secrets) and set
`MLX_API_KEY` and `ALKA_MLX_HEADER_VALUE` in the gateway's `.env`, then run:

```bash
.venv/bin/python mlx/mlx-keys.py import-admin
```

The admin pair has no expiry and is reserved for gateway administration.
It requires both `Authorization: Bearer <MLX_API_KEY>` and
`X-Alka-Mlx: <ALKA_MLX_HEADER_VALUE>`. To rotate it, update `.env` and run the
import again.

## Issue a user key

```bash
.venv/bin/python mlx/mlx-keys.py add --label "laptop" --expires 30d
```

Use a descriptive label for each user, device, or service. The command prints
the key ID, Bearer token, and a generated `X-K-<8hex>` header name and value.
Save both credentials when issued; their values are shown only once.

Without `--expires`, the key expires at the next 08:00 in the Mac's local time.
You can also use `12h`, `30d`, or an ISO 8601 timestamp with a timezone.

## Use the key

Client requests need both headers by default. Set `MLX_API_KEY` to the issued
`mlx-...` token, `MLX_HEADER_NAME` to the exact generated header name, and
`MLX_HEADER_VALUE` to its issued value. Then verify access from the Mac:

```bash
curl -fsS http://127.0.0.1:1235/v1/models \
  -H "Authorization: Bearer $MLX_API_KEY" \
  -H "$MLX_HEADER_NAME: $MLX_HEADER_VALUE"
```

For LAN or production, use the [corresponding base URL](README.md#connect-a-client)
and append `/models`. In OpenCode, set both headers in the MLX provider's
`options.headers`. Use `Bearer {env:MLX_API_KEY}` for `Authorization` and
`{env:MLX_HEADER_VALUE}` for the generated header's value. Replace the header
name in the profile with the exact name from `add`.

For a service that can send only a Bearer token, issue a separate key with
`--either-channel`. The standard Open WebUI Compose settings pass only Bearer
tokens, so issue separate keys with this flag for `OWU_MLX_API_KEY` (chat) and
`OWU_RAG_MLX_API_KEY` (embeddings).

## Manage keys

Set `KEY_ID` to the ID reported by `add` or `list`:

```bash
.venv/bin/python mlx/mlx-keys.py list
.venv/bin/python mlx/mlx-keys.py extend --id "$KEY_ID" --expires 30d
.venv/bin/python mlx/mlx-keys.py revoke --id "$KEY_ID"
```

`list` shows whether a key is active, expired, or revoked. If a request returns
`401 KEY_INVALID`, check the key's status and that the client sends both
headers with the correct values. To replace a lost or compromised key, revoke
it and issue a new one.
