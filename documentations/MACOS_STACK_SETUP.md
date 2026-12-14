# Run the main stack on a second Mac

The [preferred architecture](../README.md#architecture) uses an Apple Silicon
Mac for inference and WSL2 for the main stack. This guide replaces the WSL2
host with a separate Mac running Docker Desktop; the inference Mac still runs
native MLX and [`docker-compose.ai.yml`](../docker-compose.ai.yml).

## 1. Prepare both Macs

- On the **inference Mac**, complete the [MLX setup](../mlx/README.md) and
  start the Mac Caddy service as described in the [quick start](../README.md#start-the-stack).
- On the **stack Mac**, install Docker Desktop with Compose and clone this
  repository. Copy [`.env.example`](../.env.example) to `.env` on a fresh
  checkout, fill in the [required settings](../README.md#environment-variables),
  and set the Open WebUI chat and embedding tokens from the [MLX key guide](../mlx/API_KEYS.md).
  Retain the existing `COMPOSE_PROJECT_NAME` if you are reusing an existing
  Compose installation on this Mac.
- [Connect both hosts](../README.md#connect-the-two-hosts). In the stack Mac's
  `.env`, set `LAN_HOSTNAME` to the inference Mac's private IPv4 address or
  resolvable hostname, and `STACK_HOSTNAME` to the stack Mac's LAN address
  or hostname. From the stack Mac, try `http://<LAN_HOSTNAME>/llm/mlx/v1/models`
  with an [issued MLX key](../mlx/API_KEYS.md#use-the-key) before continuing.

## 2. Start the MLX forwarder on the stack Mac

Open WebUI and stack Caddy connect to `host.docker.internal:18080`. Forward
that port on the stack Mac to port `80` on the inference Mac. Install `socat`
on the stack Mac if needed (for Homebrew users: `brew install socat`). Run the
following in a terminal on the stack Mac, setting the shell variable to the
same value as `LAN_HOSTNAME` in `.env`:

```bash
LAN_HOSTNAME=192.168.50.10  # Replace with the inference Mac's address or hostname
socat TCP4-LISTEN:18080,bind=127.0.0.1,reuseaddr,fork "TCP4:${LAN_HOSTNAME}:80"
```

Keep the forwarder running while the stack uses MLX. The command listens on
loopback on the stack Mac; the inference Mac only needs its existing Caddy port.

## 3. Start `docker-compose.yml` on the stack Mac

Create a local `compose.macos.local.yml` next to [`docker-compose.yml`](../docker-compose.yml).
Use a Compose version that supports [`!reset`](https://docs.docker.com/reference/compose-file/merge/#reset-value).
This override removes the explicit host-gateway entries so both consumers
use [Docker Desktop's built-in `host.docker.internal` hostname](https://docs.docker.com/desktop/features/networking/networking-how-tos/#connect-a-container-to-a-service-on-the-host).

```yaml
services:
  open-webui:
    extra_hosts: !reset []
  caddy:
    extra_hosts: !reset []
```

From the stack Mac's checkout, use the same pair of Compose files for startup
and subsequent commands:

```bash
stack_compose() {
  docker compose -f docker-compose.yml -f compose.macos.local.yml "$@"
}

stack_compose config --quiet
stack_compose up -d --build
stack_compose ps
curl -fsS http://127.0.0.1:8000/health
```

## 4. Verify the LAN and MLX paths

Open `http://<STACK_HOSTNAME>` from a LAN client. On the stack Mac, test both
consumers with no credentials. Each request should return `401 KEY_INVALID`
from the inference Mac's MLX gateway:

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1/llm/mlx/v1/models

stack_compose exec -T open-webui python - <<'PY'
import json
from urllib.error import HTTPError
from urllib.request import urlopen

try:
    with urlopen("http://host.docker.internal:18080/llm/mlx/v1/models", timeout=5):
        raise SystemExit("Expected the MLX gateway to reject an anonymous request")
except HTTPError as exc:
    if exc.code != 401 or json.load(exc)["error"]["code"] != "KEY_INVALID":
        raise
    print("401 KEY_INVALID")
PY
```

If either path fails to reach MLX, verify the `socat` listener, the selected
Docker Desktop context, and reachability of the inference Mac. The setup
depends on Docker Desktop being able to reach the loopback-bound forwarder.
When both checks pass, verify an authenticated chat and an embedding request
through Open WebUI. Existing Open WebUI connections may keep saved settings
that override Compose defaults. If you use voice, verify the
[voice routes](VOICE_ASSISTANT.md) separately; they go directly to `LAN_HOSTNAME`.
