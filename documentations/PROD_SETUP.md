# Production access through Cloudflare Tunnel

Publish an existing Alka-Homelab stack at `https://<EXTERNAL_DOMAIN>` while
keeping its LAN entry point at `http://<STACK_HOSTNAME>`. In the repository's
current layout, the main Docker Compose stack and `cloudflared` run on WSL2.
The Mac runs the separate MLX and voice gateway.

```text
Public client → Cloudflare HTTPS → cloudflared on WSL2 → caddy:80
                                                            ├─ Open WebUI
                                                            ├─ FastAPI MCP
                                                            └─ WSL host MLX proxy → Mac
LAN client ────────────────────────────────────────────→ stack Caddy
```

Cloudflare terminates public TLS. The connector reaches Caddy over the
internal Docker bridge; the tunnel does not need an inbound router port.
The Mac's voice routes stay on the LAN.

## 1. Check the existing stack

Run the Compose commands in this guide from the existing checkout on the host
where the main stack runs. The Lima-era scripts `scripts/lan.sh`,
`scripts/prod-up.sh`, and `scripts/prod-down.sh` are not WSL2 deployment commands.

- Verify that the Open WebUI sign-in page loads on `http://<STACK_HOSTNAME>` and
  that an existing account can sign in. The tunnel does not provision accounts.
- Use the same Compose project name as the running stack. If the checkout
  moved or was renamed, set `COMPOSE_PROJECT_NAME` to its existing value
  before running Compose commands.
- Find the actual Docker bridge attached to stack Caddy. The production overlay
  defaults to `alka-homelab_default`; set `ALKA_STACK_NETWORK_NAME` in `.env.prod`
  if your stack uses a different name.
- Allow the connector to reach Cloudflare. The overlay selects QUIC, which
  requires outbound UDP on port `7844`. See Cloudflare's
  [tunnel connectivity checks](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/troubleshoot-tunnels/connectivity-prechecks/).

Use the existing Compose environment for these checks:

```bash
docker compose ps caddy open-webui fastapi
docker inspect alka-homelab-caddy \
  --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name}}{{end}}'
```

If the Caddy container has a custom name, use the name shown by `docker compose ps`.

## 2. Create and route the tunnel

1. Add a domain you control to Cloudflare and wait for its DNS zone to become
   active. `<EXTERNAL_DOMAIN>` in this guide is the exact hostname clients will
   use, including a subdomain if you choose one.
2. Follow Cloudflare's [dashboard guide for a remotely managed tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/).
   Create a tunnel and copy the token after `--token` from the connector
   command. You will run the repository's `cloudflared` service in Step 3
   instead of installing another connector.
3. Add a **Published application** route to the tunnel. Set the hostname to
   `<EXTERNAL_DOMAIN>`, leave the path empty, and set the service URL to
   `http://caddy:80` (type **HTTP**, address `caddy:80`, if shown separately).
   If the dashboard requires a connected tunnel first, start the service in
   Step 3 and then add the route.

`caddy` is the Compose service name as resolved inside the Docker bridge.
`localhost` would point to the connector container itself.

### Optional: require Cloudflare Access

Cloudflare Access can add a browser identity check before Open WebUI's own
sign-in. To use it, create a self-hosted application for the published hostname and
allow the intended users. Browser login policies do not authenticate headless
MCP clients. If an API path is covered by Access, configure a **Service Auth**
policy and supply its service token in `CF-Access-Client-Id` and
`CF-Access-Client-Secret` in addition to the application's usual credentials.
See the [MCP guide](MCP.md) for the application headers.

## 3. Configure and start the connector

Copy the production template once. Then edit `.env.prod`:

```bash
if [ ! -e .env.prod ]; then
  (umask 077; cp .env.prod.example .env.prod)
fi
```

| Variable | Value |
|---|---|
| `CF_TUNNEL_TOKEN` | The full connector token. Keep it in the gitignored `.env.prod`. |
| `EXTERNAL_DOMAIN` | The exact public hostname, without a scheme. |
| `WEBUI_URL` | `https://<EXTERNAL_DOMAIN>`, if this should be Open WebUI's canonical URL. |
| `CORS_ALLOW_ORIGIN` | The intended Open WebUI browser origin. Set the public HTTPS origin if needed. |
| `ALKA_STACK_NETWORK_NAME` | The running stack's Caddy bridge, if it differs from the overlay default. |

Replace placeholders with actual values. The `--env-file` arguments below
provide Compose interpolation. Open WebUI's running container does not pick
up changed Compose values just because the connector starts, and saved Open
WebUI settings can override defaults. FastAPI's container receives its
environment from `.env`; a `CORS_ORIGINS` value in `.env.prod` alone does not
change it. Review and apply application settings separately if needed.

Run a quiet configuration check, then start only the tunnel service:

```bash
prod_compose() {
  docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    --env-file .env --env-file .env.prod "$@"
}

prod_compose config --quiet
prod_compose up -d --no-deps cloudflared
prod_compose ps cloudflared
prod_compose logs --tail=40 cloudflared
```

Do not share rendered Compose output or container inspection output containing
the connector token. If the token leaks, rotate it in Cloudflare, update
`.env.prod`, and run `prod_compose up -d --no-deps --force-recreate cloudflared`
with the function above. Verify the replacement connector registers.

## 4. Verify public and LAN access

1. Look for `Registered tunnel connection` in the connector logs and confirm
   the tunnel is **Healthy** in Cloudflare.
2. From another network, test the public hostname. Set `EXTERNAL_DOMAIN`
   to the published hostname in your shell first:

   ```bash
   : "${EXTERNAL_DOMAIN:?Set the public hostname without a scheme}"
   curl -sS -o /dev/null -w 'HTTP %{http_code}\n' "https://${EXTERNAL_DOMAIN}/"
   ```

3. Open `https://<EXTERNAL_DOMAIN>` in a browser and sign in as an existing
   Open WebUI user. If Access is enabled, complete its sign-in first.
4. Verify LAN sign-in separately. If you publish MCP, check both endpoints
   with the [MCP smoke test](MCP.md#check-the-wire-protocol).
   If you use MLX remotely, verify an authenticated `/llm/mlx/v1/` request
   with your inference client. Its credentials are separate from MCP.

The [stack Caddy configuration](../caddy/Caddyfile.stack) routes Open WebUI,
MCP and `/llm/mlx/v1/*`. For tunnel traffic it blocks `/api/v1/auths/signup`
and `/api/v1/auths/ldap`; it also rejects the retired `/v1/*`,
`/api/v1/translate/*` and `/v2/cli/*` routes. The tunnel rate limits in that
file are per client IP: 60 sign-in requests/minute and 180 requests/minute
for each of the MCP and MLX zones. Application-level limits are separate.

## Stop or restart public access

Using `prod_compose` from Step 3, stop and remove only the connector:

```bash
prod_compose stop cloudflared
prod_compose rm -f cloudflared
```

The DNS route remains in Cloudflare. Check that the connector is no longer
running and that Open WebUI is still available over the LAN. If another
connector is registered to the same tunnel, the public route can stay online.
To restore access, run `prod_compose up -d --no-deps cloudflared` again.
The overlay uses `restart: unless-stopped`; automatic recovery also depends
on Docker and WSL2 starting on the host.

## Troubleshooting

| Symptom | Check |
|---|---|
| Tunnel is inactive or cannot register | Check connector logs, the full `CF_TUNNEL_TOKEN` value, and outbound QUIC connectivity from the stack host. |
| Tunnel is healthy, but the site returns `502` | Check `http://caddy:80` in the published route, the physical bridge in `.env.prod`, and `docker compose ps caddy`. |
| Open WebUI loads, but MLX returns `502` | Check the WSL host MLX proxy on port `18080`, the Mac gateway, and the Mac's MLX service. The tunnel can be healthy while inference is unavailable. |
| Sign-in works on LAN but fails over HTTPS | Check the effective Open WebUI URL and browser origin settings. If Access is active, distinguish its login response from Open WebUI's response. |
| MCP returns `401` | Verify both `Authorization: Bearer …` and `X-Homelab` against the [MCP guide](MCP.md#authentication). A Cloudflare Access denial occurs before the request reaches Caddy. |

For origin logs, use `docker compose logs --tail=50 caddy open-webui fastapi`
on the stack host. The Cloudflare connector's log rotation is set in
[`docker-compose.prod.yml`](../docker-compose.prod.yml).
