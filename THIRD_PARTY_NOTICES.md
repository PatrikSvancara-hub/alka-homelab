# Third-Party Notices

This project (Alka-Homelab) integrates third-party software. Each component
below is licensed separately under its own license. This file does not grant
any rights beyond what those licenses grant.

The original Alka-Homelab code and documentation are licensed under the
[Apache License, Version 2.0](LICENSE).

## Open WebUI (v0.11.4)

- License: [Open WebUI License](https://github.com/open-webui/open-webui/blob/main/LICENSE)
  (BSD-3-Clause for code up to and including v0.6.5; custom Open WebUI License
  for v0.6.6 and later)
- Source: https://github.com/open-webui/open-webui
- Image: `ghcr.io/open-webui/open-webui:0.11.4`
- The default stack pulls the official image from upstream.
  [`docker-compose.yml`](docker-compose.yml) applies integration patches inside
  the container at startup and mounts helpers from
  [`openwebui/patches/`](openwebui/patches/).
- The default deployment uses Open WebUI with its original branding, as
  required by the Open WebUI License.
- Open WebUI's custom license is not OSI-approved. It is permissive in code
  but includes a branding protection clause.

## mlx-serve (ddalcu/mlx-serve)

- License: MIT
- Source: https://github.com/ddalcu/mlx-serve
- The mlx-serve binary is downloaded separately by the operator and is not
  part of this repository.

## SearXNG (2026.11.20-1ebea4a07)

- License: GNU Affero General Public License v3.0 (AGPL-3.0)
- Source: https://github.com/searxng/searxng
- Image: `searxng/searxng:2026.11.20-1ebea4a07`
- Alka-Homelab does not modify or bundle SearXNG code. SearXNG runs as a
  separate Docker container.

## OpenCode

- License: MIT
- Source: https://github.com/opencode-ai/opencode
- OpenCode is a separate CLI tool, not part of this repository.

## Graphify (0.9.97)

- Source: [Graphify v0.9.97](https://github.com/Graphify-Labs/graphify/tree/v0.9.97)
- License: [Apache License, Version 2.0](LICENSE). Earlier portions remain
  available under the [original MIT license](.opencode/skills/graphify/LICENSE-MIT).
- Copyright 2026 Safi Shamsi and the Graphify contributors. See the bundled
  [upstream NOTICE](.opencode/skills/graphify/NOTICE).
- This repository includes a modified copy of the Graphify skill and
  reference files under [`.opencode/skills/graphify/`](.opencode/skills/graphify/)
  and the upstream [OpenCode plugin](.opencode/plugins/graphify.js). The
  [`graphifyy` CLI package](https://pypi.org/project/graphifyy/0.9.97/) is
  installed separately.

## Caddy (v2)

- License: Apache License, Version 2.0
- Source: https://github.com/caddyserver/caddy
- The Alka-Homelab Caddy configurations are original work, licensed
  under the Apache License, Version 2.0.
- The Caddy image is built from the official upstream Caddy with a
  third-party rate-limit plugin (mholt/caddy-ratelimit).

## FastAPI

- License: MIT
- Source: https://github.com/fastapi/fastapi
- FastAPI is a Python dependency, not part of this repository.

## PostgreSQL 16 + pgvector

- License: PostgreSQL License
- Source: https://www.postgresql.org/
- pgvector: https://github.com/pgvector/pgvector
- PostgreSQL runs as a separate Docker container.

## Redis (7-alpine)

- License: BSD 3-Clause
- Source: https://github.com/redis/redis
- Redis runs as a separate Docker container.

## cloudflared (2026.10.3)

- License: Apache License, Version 2.0
- Source: https://github.com/cloudflare/cloudflared
- cloudflared runs as a separate Docker container (PROD tunnel only).

## WhisperKit and Piper

- WhisperKit: native macOS host service, not part of this repository.
- Piper (piper1-gpl): native macOS host service, not part of this repository.
