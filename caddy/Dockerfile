# Build Caddy with rate limiting, which the stock image does not include.

# Pin Caddy and the plugin for repeatable builds; both stages use the same Caddy version.
ARG CADDY_VERSION=2.11.7
ARG RATELIMIT_VERSION=v0.1.0
FROM caddy:${CADDY_VERSION}-builder AS builder
ARG CADDY_VERSION
ARG RATELIMIT_VERSION
RUN xcaddy build v${CADDY_VERSION} \
    --with github.com/mholt/caddy-ratelimit@${RATELIMIT_VERSION}

ARG CADDY_VERSION
FROM caddy:${CADDY_VERSION}-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
