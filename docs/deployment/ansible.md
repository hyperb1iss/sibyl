---
title: One Host With Ansible
description: Set up a Sibyl server with HTTPS for a small team on one Ubuntu machine
---

# One Host With Ansible

Set up a complete Sibyl server with HTTPS on one Ubuntu machine, for yourself or a small team. The
Ansible role in the Sibyl repository installs everything. People reach the server over your
[Tailscale](https://tailscale.com) network, so nothing is open to the internet. To choose between
this and Kubernetes, see [Deployment](./index.md).

::: danger The role closes public SSH

The role's firewall allows SSH, HTTP, and HTTPS only on one interface, by default `tailscale0`, and
removes the `OpenSSH` rule for every other one. Before the first run, join the server to your
Tailscale network and check that you can sign in over SSH on its Tailscale address, on port 22.
Otherwise you lock yourself out.

:::

## What You Need

- **A server** with Ubuntu 24.04 (noble), reachable over SSH, with a user that may use `sudo`.
- **Tailscale on the server,** connected before the role runs. The role runs `tailscale ip -4` and
  stops if there is no answer after ten tries, even when you set `sibyl_bind_ip`.
- **DNS:** your domain at Cloudflare, with a record for `sibyl_domain` that points to the server's
  Tailscale address.
- **Ansible 2.15 or later** on your own machine.
- **Five secrets:** two you generate, two provider keys, and a Cloudflare token. See
  [Secrets](#secrets).
- **The collection,** pinned to a release tag. The tag fixes the role and the image versions
  together, so leave `sibyl_version` at its default.

  ```yaml
  # requirements.yml
  collections:
    - name: https://github.com/hyperb1iss/sibyl.git#/infra/ansible
      type: git
      version: v1.10.0
  ```

  ```bash
  ansible-galaxy collection install -r requirements.yml
  ```

## Set It Up

### 1. Describe the Server

Add the server to your inventory with its Tailscale address or name, because SSH on the public
address stops working after the first run:

```yaml
cloud:
  hosts:
    my-host:
      ansible_host: 100.64.0.10
      ansible_user: deploy
      sibyl_domain: sibyl.example.com
```

Put the five [secrets](#secrets) in an encrypted file beside it:

```bash
ansible-vault create group_vars/cloud/vault.yml
```

### 2. Prepare the Server Once

A new cloud server often allows only `root`. Create your admin user, authorize its SSH key, and
connect the server to Tailscale. The Sibyl role does none of this.

### 3. Run the Role

```yaml
# site.yml
- hosts: cloud
  become: true
  roles:
    - hyperb1iss.sibyl.sibyl
```

```bash
ansible-playbook site.yml --limit my-host --ask-vault-pass
```

Then open `https://<sibyl_domain>` from a device on your Tailscale network and create the first
account, which becomes the owner. Do this right away: until it exists, anyone who can reach the site
can create it.

Run the playbook again to roll out configuration or image changes. A run that changes nothing leaves
the running stack alone.

## Check It

On the server, all containers are up, and the site answers `{"status":"healthy"`:

```bash
systemctl status sibyl
sudo docker compose --env-file /opt/sibyl/.env -f /opt/sibyl/docker-compose.yml ps
curl -sf https://<sibyl_domain>/api/health
```

## People

The first account owns the server. [Invite the others](../admin/inviting-users.md); each person then
connects their machine with [`sibyl setup`](../cli/setup.md), from a device on your Tailscale
network.

## Operations

- **Logs:**
  `sudo docker compose --env-file /opt/sibyl/.env -f /opt/sibyl/docker-compose.yml logs -f`
- **Reboots:** the stack starts by itself. If a start fails, for example because Tailscale has no
  address yet, systemd tries again every 15 seconds. `journalctl -u sibyl` shows why it failed.
- **Upgrade:** set the collection's `version` in `requirements.yml` to the new release tag, install
  it with `ansible-galaxy collection install -r requirements.yml --force`, and run the playbook
  again. [Back up](../admin/backup-restore.md) first. The run fails if the API, the web app, and
  Caddy are not all healthy within about five minutes of the start. Once they are, the role removes
  the API and web images of every version except the new one and the one before it. If an upgrade is
  interrupted, run the playbook again to finish it.
- **Going back:** the role stops when the server runs a newer version than the collection has, so an
  old copy of the collection can't replace it by accident. Collections up to 1.10.0 don't check this
  yet. To go back on purpose, you need a backup from the older version, because an older Sibyl can't
  read every database that a newer one has upgraded. Ask people to stop using the server first: the
  older Sibyl starts on the newer database, and the restore removes what it saves there. Then
  install the older collection, run it once with `sibyl_allow_downgrade: true`, and
  [restore the backup](../admin/backup-restore.md#restore-now) with `--clean`.
- **SurrealDB 4.0:** a server whose data was written by SurrealDB 3.x needs a one-time, one-way
  conversion. Until then the new release refuses to start the database. Either follow the
  [upgrade steps](./surrealdb-4-upgrade.md#ansible), or stay on 3.x by setting both
  `sibyl_surreal_image` to the 3.x image and `sibyl_surreal_path` to `rocksdb:///data/sibyl.db`.
  Never set only one. The role refuses a path that does not match the image, and an image without a
  version tag, because a 3.x server on the wrong path serves an empty database beside your data.
- **Backups:** the backend writes an archive every night at 02:00 UTC and keeps 30 days of them in
  `/opt/sibyl/state/backups` on the server. **That is the same disk as the database,** so copy the
  directory somewhere else on a timer, for example with `rclone copy`.
  [Back Up and Restore](../admin/backup-restore.md#restore-now) covers restoring an archive.
- **Upgrading from before 1.5.2:** those releases kept the backups and the settings key inside the
  backend container. The first run of a newer role copies them to `/opt/sibyl/state` before it
  replaces the container. If the copy fails, the role starts the old backend again and stops; fix
  the cause, often disk space, and run it again.

## What the Role Sets Up

The systemd unit `sibyl.service` runs four containers. A fifth, `surreal-init`, checks and prepares
the database volume before each start and then exits.

| Container   | Source                                                   | Purpose                        |
| ----------- | -------------------------------------------------------- | ------------------------------ |
| `surrealdb` | `surrealdb/surrealdb:v4.0.1`                             | Graph, content, and auth store |
| `backend`   | `ghcr.io/hyperb1iss/sibyl-api`                           | API and MCP server             |
| `frontend`  | `ghcr.io/hyperb1iss/sibyl-web`                           | Web app                        |
| `caddy`     | built from Caddy's image, with the Cloudflare DNS module | TLS + path routing             |

Caddy proves to Let's Encrypt that you own the domain through a DNS record at Cloudflare (the DNS-01
challenge). The server therefore needs no inbound HTTP or HTTPS from the public internet. Only
devices on your Tailscale network reach it, and they still see a certificate that browsers trust.

The `backend` and `frontend` images come from the registry. The role builds the Caddy image on the
server, because the standard image has no Cloudflare module. It does so on the first run and when a
release changes Caddy's version, which each release pins, so those runs take longer. If the build
fails, the role stops before it changes the running stack. A reboot builds and downloads nothing.

The role, `hyperb1iss.sibyl.sibyl`:

- installs Docker Engine and the Compose plugin
- installs the `ufw` firewall: everything inbound is denied except SSH, HTTP, and HTTPS on the proxy
  interface
- writes the Compose file and its `.env` to `sibyl_dir`
- runs the stack through a `sibyl.service` systemd unit

## Variables

The ones most installations look at:

| Variable                        | Default                      | Purpose                                                |
| ------------------------------- | ---------------------------- | ------------------------------------------------------ |
| `sibyl_domain`                  | `sibyl.example.com`          | Hostname Caddy serves                                  |
| `sibyl_version`                 | `1.10.0`                     | ghcr.io image tag                                      |
| `sibyl_allow_downgrade`         | `false`                      | Let one run replace Sibyl with an older version        |
| `sibyl_dir`                     | `/opt/sibyl`                 | Deployment directory                                   |
| `sibyl_proxy_interface`         | `tailscale0`                 | The only interface that accepts SSH, HTTP, and HTTPS   |
| `sibyl_bind_ip`                 | The Tailscale IPv4 address   | Address Caddy listens on                               |
| `sibyl_local_auth_enabled`      | `true`                       | Email and password sign-in                             |
| `sibyl_public_signups_enabled`  | `false`                      | Let anyone who reaches the site create an account      |
| `sibyl_mcp_auth_mode`           | `auto`                       | MCP bearer-token enforcement                           |
| `sibyl_network_prefix`          | `10.47.213`                  | First three octets of the compose network's /24        |
| `sibyl_caddy_ipv4`              | `10.47.213.10`               | Caddy's fixed address on that network                  |
| `sibyl_forwarded_allow_ips`     | `10.47.213.10/32` (Caddy)    | Proxies trusted to name the client                     |
| `sibyl_surreal_username`        | `root`                       | SurrealDB root user                                    |
| `sibyl_surreal_image`           | `surrealdb/surrealdb:v4.0.1` | SurrealDB server image                                 |
| `sibyl_surreal_path`            | `surrealkv:///data/sibyl.db` | Store path; `rocksdb:///data/sibyl.db` for a 3.x image |
| `sibyl_surreal_upgrade_from_3x` | `false`                      | Set `true` for the one run that converts a 3.x store   |

### Secrets

These have no defaults. The role stops before it changes anything if one is missing. Keep them in
ansible-vault:

| Variable                  | Value                                                                    |
| ------------------------- | ------------------------------------------------------------------------ |
| `sibyl_jwt_secret`        | Signing secret, at least 32 characters. Generate: `openssl rand -hex 32` |
| `sibyl_surreal_password`  | SurrealDB root password. Generate it the same way                        |
| `sibyl_openai_api_key`    | OpenAI API key, for embeddings                                           |
| `sibyl_anthropic_api_key` | Anthropic API key, for the language model                                |
| `sibyl_cf_api_token`      | Cloudflare API token that may edit DNS records in your domain's zone     |

The role always uses Anthropic for language models and OpenAI for embeddings. It has no switch for
Gemini or Amazon Bedrock; the [environment reference](./environment.md#llm-configuration) lists what
the server itself supports.

### Mail

Mail is off by default. Sibyl sends only password-reset mail. For SMTP, set `sibyl_smtp_host`,
`sibyl_smtp_port` (`587`), `sibyl_smtp_username`, `sibyl_smtp_password`, `sibyl_smtp_starttls`
(`true`), `sibyl_smtp_ssl` (`false`), `sibyl_smtp_timeout_seconds` (`20`), and `sibyl_email_from`.
For Resend, set `sibyl_resend_api_key` and `sibyl_email_from`. To write a copy of each mail to a
file, with or without a mail server, set `sibyl_email_outbox_path` to a path under
`/home/sibyl/.sibyl`; that directory is `/opt/sibyl/state` on the server.

### Break-Glass

**Leave `sibyl_break_glass_enabled` at `false`.** Break-glass sign-in needs a list of allowed
addresses that this role cannot pass on, so turning it on refuses every password sign-in.

### Single Sign-On

The role has no variables for it. For a server with your company's sign-in, use
[Kubernetes](./kubernetes.md) with [Single Sign-On](./single-sign-on.md).

## Client Addresses Behind Caddy

Every request reaches the backend through Caddy, so the backend has to trust Caddy to say who is
signing in. Without that trust, all users share one sign-in rate limit (five attempts per minute),
and the audit log records Caddy's address for everyone. The defaults handle this. Read on if you
change the network or see one address for every user.

The role fixes the addresses of the Compose network, so Caddy's is known in advance.
`sibyl_network_prefix` names a private /24, `10.47.213.0/24` by default:

- `.1` is the bridge gateway. Every connection from the host itself arrives from this address.
- `.10` is Caddy.
- `.128` and up go to every other container, the frontend included, as Docker assigns them.

`sibyl_forwarded_allow_ips` sets `SIBYL_FORWARDED_ALLOW_IPS` and trusts only Caddy's address. That
is safe for two reasons:

- Caddy replaces any `X-Forwarded-For` header a client sends with the address it saw, so a client
  cannot fake one.
- Nothing else can hold Caddy's address. The backend publishes no host port, the other containers
  draw from `.128` up, and anything running on the host (a local user, a container with
  `network_mode: host`, an `ssh -L` tunnel over the tailnet) reaches the backend from the gateway,
  which stays untrusted.

**Do not widen the list to the network's subnet or to Docker's address pools.** The gateway is
inside both, so every process on the host could claim any client address: a fresh rate limit for
every sign-in attempt, and a pass through the break-glass address list. Password sign-in has no
account lockout, so the per-address limit is the only protection against guessing.

Choose another `sibyl_network_prefix` if `10.47.213.0/24` collides with a host route, a VPN, or
another Docker network; Docker refuses to create the network when the subnet overlaps one it already
manages. The next restart recreates `sibyl-network` with the new plan. Set
`sibyl_forwarded_allow_ips` to an empty string to turn proxy trust off (loopback only). If you add
`trusted_proxies` to Caddy for a proxy in front of it, Caddy appends to `X-Forwarded-For` instead of
replacing it, so list that proxy's address as well. The
[environment reference](./environment.md#trusted-proxies) explains how the address resolves.

**On Tailscale, turn off source rewriting for forwarded traffic on the server:**

```bash
tailscale set --snat-subnet-routes=false
```

Docker forwards each request to Caddy's container, and Tailscale by default rewrites the source of
everything it forwards. Caddy then sees every client as the bridge gateway (`.1`), and all users
share one rate limit again. Replies still find their way back, because they return through the host.
A server that advertises no subnet routes loses nothing by turning this off.
