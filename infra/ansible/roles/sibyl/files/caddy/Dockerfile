# Caddy with the Cloudflare DNS module compiled in, for ACME DNS-01.
# The stock caddy image ships no DNS providers, so we xcaddy a build.
# Dependabot moves the two images; the module's version is bumped by hand.

FROM caddy:2.11.9-builder@sha256:409a9e515de42fb07fda78ac23b0c37f75d6a039858c399cad3de5c1c97eeeeb AS builder
RUN xcaddy build --with github.com/caddy-dns/cloudflare@v0.2.4

FROM caddy:2.11.9@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
