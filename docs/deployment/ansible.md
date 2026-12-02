# Single-Host Deployment (Ansible)

Deploy the full Sibyl stack to one Linux host with the bundled Ansible role. Suited to a personal
instance on a small cloud VM: one box, no Kubernetes, modest cost.

## Architecture

Four long-running containers plus a one-shot volume initializer (`surreal-init`), managed by a
`sibyl.service` systemd unit:

| Container   | Source                                              | Purpose                        |
| ----------- | --------------------------------------------------- | ------------------------------ |
| `surrealdb` | `surrealdb/surrealdb:v4.0.1`                        | Graph, content, and auth store |
| `backend`   | `ghcr.io/hyperb1iss/sibyl-api`                      | FastAPI + MCP server           |
| `frontend`  | `ghcr.io/hyperb1iss/sibyl-web`                      | Next.js web UI                 |
| `caddy`     | built from `caddy:2` with the Cloudflare DNS module | TLS + path routing             |

Caddy obtains a Let's Encrypt certificate over the Cloudflare DNS-01 challenge, so the host needs no
inbound HTTP or HTTPS from the public internet. Pair it with a private network (Tailscale,
WireGuard) and the instance stays unreachable except to you, while still serving a browser-trusted
certificate on a real domain.

The `backend` and `frontend` images are pulled pre-built from the registry, so nothing heavy
compiles on the host.

## The `sibyl` role

`infra/ansible/roles/sibyl/` ships in the `hyperb1iss.sibyl` collection (`infra/ansible/`) and
provisions a host end to end:

- installs Docker Engine and the Compose plugin
- installs `ufw`: default-deny inbound, SSH allowed, HTTP and HTTPS reachable only on the proxy
  interface
- deploys the compose stack and a rendered `.env`
- runs the stack through a `sibyl.service` systemd unit

### Variables

| Variable                        | Default                      | Purpose                                                |
| ------------------------------- | ---------------------------- | ------------------------------------------------------ |
| `sibyl_domain`                  | `sibyl.example.com`          | Hostname Caddy serves                                  |
| `sibyl_version`                 | `1.5.1`                      | ghcr.io image tag                                      |
| `sibyl_dir`                     | `/opt/sibyl`                 | Deployment directory                                   |
| `sibyl_proxy_interface`         | `tailscale0`                 | Interface HTTP/HTTPS is exposed on                     |
| `sibyl_mcp_auth_mode`           | `auto`                       | MCP bearer-token enforcement                           |
| `sibyl_network_prefix`          | `10.47.213`                  | First three octets of the compose network's /24        |
| `sibyl_forwarded_allow_ips`     | `10.47.213.10/32` (Caddy)    | Proxies trusted to name the client                     |
| `sibyl_surreal_image`           | `surrealdb/surrealdb:v4.0.1` | SurrealDB server image                                 |
| `sibyl_surreal_path`            | `surrealkv:///data/sibyl.db` | Store path; `rocksdb:///data/sibyl.db` for a 3.x image |
| `sibyl_surreal_upgrade_from_3x` | `false`                      | Set `true` for the one run that converts a 3.x store   |

Secrets have no defaults and must be supplied, ideally through ansible-vault: `sibyl_jwt_secret`,
`sibyl_surreal_password`, `sibyl_openai_api_key`, `sibyl_anthropic_api_key`, `sibyl_cf_api_token`.
The role asserts each one is set before doing any work. It wires Anthropic for language models and
OpenAI for embeddings and has no switch for Gemini or Amazon Bedrock yet; the
[environment reference](./environment.md#llm-configuration) lists every provider the server itself
supports.

### Client addresses behind Caddy

Every request reaches the backend from Caddy, so the backend has to trust Caddy to learn who is
actually signing in. Without that trust, all users share one login rate-limit budget (five attempts
per minute) and audit logs record Caddy's address for everyone.

The role pins the compose network's address plan so that Caddy's address is known ahead of time.
`sibyl_network_prefix` names a private /24, `10.47.213.0/24` by default, laid out like this:

- `.1` is the bridge gateway. Every connection from the host itself arrives from this address.
- `.10` is Caddy, pinned.
- `.128` and up go to every other container, the frontend included, as Docker assigns them.

`sibyl_forwarded_allow_ips` renders into `SIBYL_FORWARDED_ALLOW_IPS` and defaults to Caddy's address
alone (`10.47.213.10/32`). Two properties of the stack make that safe:

- Caddy replaces any `X-Forwarded-For` a client sends with the address it saw, so a client cannot
  spoof its way past it.
- Nothing else can hold Caddy's address. The backend publishes no host port, the other containers
  draw from `.128` up, and anything running on the host (a local user, a container with
  `network_mode: host`, an `ssh -L` tunnel over the tailnet) reaches the backend from the gateway,
  which stays untrusted.

Do not widen the list to the network's subnet or to Docker's address pools. The gateway sits inside
both, so every process on the host would be trusted and could name any client address it liked: a
fresh rate-limit bucket for every login attempt, and a pass through the break-glass allowlist. Local
login has no account lockout, so the per-address limit is the only brute-force control.

Choose another `sibyl_network_prefix` if `10.47.213.0/24` collides with a host route, a VPN, or
another Docker network; Docker refuses to create the network when the subnet overlaps one it already
manages. The next restart recreates `sibyl-network` with the new plan. Set
`sibyl_forwarded_allow_ips` to an empty string to turn proxy trust off (loopback only). If you add
`trusted_proxies` to Caddy for a proxy in front of it, Caddy appends to `X-Forwarded-For` instead of
replacing it, so list that proxy's address as well. The
[environment reference](./environment.md#trusted-proxies) explains how the address resolves.

When Caddy listens on a Tailscale address, turn off Tailscale's subnet-router SNAT on that node
(`tailscale set --snat-subnet-routes=false`). Docker publishes the port by rewriting the destination
to Caddy's container address, so a tailnet request is forwarded through the kernel rather than
delivered locally. Tailscale's netfilter rules mark every packet forwarded in from `tailscale0`, not
only traffic for advertised routes, and masquerade it on the way out, so Caddy sees every client as
the bridge gateway (`.1`) and the per-address limit collapses back into one shared bucket. Replies
need no extra route, because they return through the host, which already routes `100.64.0.0/10` over
Tailscale. A node that advertises no subnet routes loses nothing by turning it off.

## Deploying

The role is provider-agnostic: any Ubuntu host reachable over SSH works.

### Prerequisites

Two things must be in place before the playbook runs end to end:

- **The collection**: install `hyperb1iss.sibyl` straight from this repository, pinned to a release
  tag. The tag fixes the role and the image versions it deploys together, so leave `sibyl_version`
  at its default unless you mean to run images from a different release than the role.

  ```yaml
  # requirements.yml
  collections:
    - name: https://github.com/hyperb1iss/sibyl.git#/infra/ansible
      type: git
      version: v1.5.1
  ```

  ```bash
  ansible-galaxy collection install -r requirements.yml
  ```

- **Secrets**: the five vault variables listed under [Variables](#variables) have no defaults. The
  role asserts each one before it touches the host, so an unset secret aborts the run cleanly
  instead of leaving a half-built stack.

### 1. Inventory

Add the host to an inventory group:

```yaml
cloud:
  hosts:
    my-host:
      ansible_host: 203.0.113.10
      ansible_user: deploy
```

### 2. Bootstrap (once)

A fresh cloud host usually permits only `root`. Run a one-time play that creates your admin user and
authorizes its SSH key, so later runs connect as that user and host hardening can disable root SSH.

### 3. Provision

Apply `hyperb1iss.sibyl.sibyl`, alongside a base-hardening role and optionally a Tailscale role,
from your playbook:

```bash
ansible-playbook site.yml --limit my-host
```

The role is idempotent; re-run it to roll out config or image changes.

## Verifying

```bash
# on the host
systemctl status sibyl
docker compose --env-file /opt/sibyl/.env -f /opt/sibyl/docker-compose.yml ps
curl -sf https://<sibyl_domain>/api/health
```

## Operations

- **Logs:** `docker compose --env-file /opt/sibyl/.env -f /opt/sibyl/docker-compose.yml logs -f`
- **Update:** bump the collection's `version` in `requirements.yml` to the new release tag,
  reinstall it with `ansible-galaxy collection install -r requirements.yml --force`, and re-run the
  role
- **SurrealDB 4.0:** a host whose store a 3.x server wrote stays refused by 4.0 until it is
  converted once, and the conversion is one-way. Either follow the
  [SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md#ansible) runbook, or hold the host on 3.x by
  setting both `sibyl_surreal_image` to the 3.x image and `sibyl_surreal_path` to
  `rocksdb:///data/sibyl.db`. The role refuses a path that does not match the image's major, and an
  image reference without a version tag, because a 3.x server opened with `surrealkv://` serves an
  empty database beside the data; the stack's `surreal-init` checks the same pairing on every start.
- **Backups:** the backend writes a nightly archive of auth, content and graph at 02:00 UTC and
  keeps 30 days of them in `/opt/sibyl/state/backups` on the host. That is the same disk as the
  store, so copy the directory off the host on a timer (`rclone copy` to any remote works); the
  graph is your memory. [Backup and restore](../admin/backup-restore.md) covers restoring an
  archive. Releases before 1.5.2 kept the archives inside the backend container, and the upgrade
  recreates it without them. To keep them, copy them out before re-running the role:
  `sudo docker cp sibyl-backend:/home/sibyl/.sibyl/. /opt/sibyl/state/` then
  `sudo chown -R 10001:10001 /opt/sibyl/state`.

## Reference

This project is deployed from a separate homelab Ansible repository that supplies the inventory, the
bootstrap play, ansible-vault secrets, and a Tailscale role. It is a worked example of the layout
above.
