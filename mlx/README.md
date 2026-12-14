# Native MLX gateway

The MLX gateway runs on an Apple Silicon Mac. It authenticates OpenAI-compatible
requests and forwards them to a local [`mlx-serve`](https://github.com/ddalcu/mlx-serve)
process. The backend starts on the first inference request. Requests are queued
and served one at a time; switching model aliases unloads the previous model
before loading the next one.

Complete the [macOS prerequisites](../README.md#mlx-prerequisites-on-macos)
first. Run the following commands from the repository root on the Mac.

## 1. Download the models

Choose the aliases you need from `models` in [`mlx.json`](mlx.json) and download
their pinned revisions. Before starting the gateway, remove entries for
models you didn't download. Keep at least one installed model and use only
the remaining aliases in your clients. `/v1/models` lists every configured
alias, even if its model files are missing.

The easiest starting point is [`download-model-template.sh`](download-model-template.sh).
Copy it to a new script for each model and fill in its `CONFIG` block with the
repository ID, pinned revision, destination, and expected files and shard count.
Match the registry link to the model's `path` in `mlx.json`. If `uvx` is installed
outside `/opt/homebrew/bin`, adjust its path in the copy before running it.
The template downloads the files, checks the expected layout, and creates the
registry link. Create the manifest separately in step 2.

For a manual download, set `HF_REPO_ID`, `HF_REVISION`, and `MODEL_PATH`
to the model's `hf_id`, full commit `revision`, and absolute `path`:

```bash
uvx --from huggingface_hub hf download "$HF_REPO_ID" \
  --revision "$HF_REVISION" --local-dir "$MODEL_PATH"
```

For `Qwembedder_3`, rebuild `model.safetensors.index.json` from the two weight
shards and set `tie_word_embeddings` to `true` in its local `config.json` before
creating the manifest.

## 2. Create the model manifest

After verifying the downloaded files, set `HF_REPO_ID`, `HF_REVISION`, and
`MODEL_PATH` as above and run this once for each installed model:

```bash
.venv/bin/python mlx/create-model-install-manifest.py \
  --root "$MODEL_PATH" --hf-id "$HF_REPO_ID" --revision "$HF_REVISION"
```

This writes `.mlx-gateway-install.json` into the model directory. The gateway
requires a matching manifest to load the model. To add a new model later,
register its alias in `mlx.json`, repeat these steps, and restart the gateway.

## Size the SSD cache and resident memory

Before starting the gateway, adjust `backend_runtime` in [`mlx.json`](mlx.json)
to fit your Mac:

- **`prefix_cache_disk_gb`** limits the on-disk prefix cache. Start with the
  shipped value of `500`; lower it on smaller or nearly full SSDs. Use `1500`
  on an SSD of at least 4 TB if enough space remains for model files and macOS.
- **`max_resident_mem_gb`** limits the backend's resident memory. On a Mac
  with 128 GB of unified memory, start with the shipped value of `119`.
  Use `120` only if you can raise the GPU wired-memory limit and still leave
  enough memory for macOS and other services. With the shipped safety margin,
  set `gpu_wired_limit_mb` and `memory_policy.wired_limit_mib` to `123904`,
  and `memory_policy.engine_budget_mib` to `122880`.

## Admin and client credentials

Authentication is enabled in the shipped `mlx.json`. Follow the
[API key guide](API_KEYS.md) to import the admin pair and issue a key per user,
device, or service. Keep authentication enabled behind Caddy: the gateway
validates credentials for `/v1/*`, and Caddy forwards the requests.

## 3. Start the gateway

```bash
./mlx/mlx-start.sh start
./mlx/mlx-start.sh status
```

`start` uses `launchd` so the gateway stays up when the terminal closes. It
asks for `sudo` to set the configured GPU wired-memory limit. If the limit is
already set, use `SET_GPU_LIMIT=0 ./mlx/mlx-start.sh start`. Stop the gateway with
`./mlx/mlx-start.sh stop`; run `start` again to reload `mlx.json`.

`status` checks the local `/health` endpoint. `/ready` returns 503 until the
backend is running. `/v1/models` lists configured aliases; send an inference
request to verify that an installed model actually loads. Gateway and backend
logs are under `~/Library/Logs/alka-homelab/` by default.

## Connect a client

| Where the client runs | Base URL |
|---|---|
| On the Mac | `http://127.0.0.1:1235/v1` |
| On the LAN, through Caddy | `http://<LAN_HOSTNAME>/llm/mlx/v1` |
| Over the production tunnel | `https://<EXTERNAL_DOMAIN>/llm/mlx/v1` |

Use the model alias from `mlx.json` and the [issued client headers](API_KEYS.md#use-the-key).
For client configuration, see the [OpenCode guide](../opencode/README.md) or
the [production setup guide](../documentations/PROD_SETUP.md).

## Model chat templates

- [Inkling 2 Mini](model-templates/inkling-2-mini/README.md)
- [Qwen 3.8 Flash Next](model-templates/qwen3.8-flash-next/README.md)
- [Qwen 4 35B A3B](model-templates/qwen4-35b-a3b/README.md)

## Per-request engine fields: `suppress_cjk`

The gateway forwards engine-specific JSON fields and rewrites only the model
alias to its backend ID. `suppress_cjk: true` masks CJK tokens during generation
on `mlx-serve` v26.11.3 or later (or builds with PR #981). It does not block CJK
input, and characters assembled from byte tokens can still appear.

## Optional macOS jobs

For automatic startup, the watchdog, or log rotation, generate configurations
with absolute paths for your account and checkout. Run this from the repository
root. The output directory must be new:

```bash
MLX_MACOS_CONFIG="$HOME/Library/Application Support/alka-homelab/launchd"
.venv/bin/python mlx/render-macos-config.py "$MLX_MACOS_CONFIG"
```

To switch to automatic startup, stop the manually started gateway first:

```bash
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/alka-homelab"
cp "$MLX_MACOS_CONFIG/net.alkahomelab.mlx-gateway.plist" "$HOME/Library/LaunchAgents/"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/net.alkahomelab.mlx-gateway.plist"
```

Use the same install steps with the corresponding `.plist` for the watchdog
or log rotation. Before loading the rotation job, create
`$HOME/.local/state/logrotate`. Keep the generated `logrotate/` files in place
while that job is installed. Regenerate the configurations if you move the checkout.

To stop the automatic gateway job, run
`launchctl bootout "gui/$(id -u)/net.alkahomelab.mlx-gateway"`.
