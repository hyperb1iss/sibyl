# Docker Compose Deployment

Sibyl has four ways to run on Docker Compose. Pick the one that matches what you are doing:

| You want to                                | Use                                                                | Sibyl runs                                |
| ------------------------------------------ | ------------------------------------------------------------------ | ----------------------------------------- |
| Try Sibyl on one machine                   | [`docker-compose.quickstart.yml`](#quickstart-compose-zero-config) | From published images                     |
| Host it on one machine, managed by the CLI | [`sibyl docker init`](#managed-by-the-cli)                         | From published images                     |
| Host it from a checkout you build yourself | [`docker-compose.prod.yml`](#full-stack-compose)                   | From images built on the machine          |
| Work on Sibyl's code                       | [`docker-compose.yml`](#architecture)                              | Natively; Compose runs only the databases |

For a server other people use, also read [Installing Sibyl](../admin/installing.md) and the
[Ansible](./ansible.md) page, which sets up the same stack with TLS.

## Architecture

For work on Sibyl's code, Docker Compose runs the databases and the applications run natively, so
they reload when you edit them:

```
+------------------+     +------------------+
|   Native Apps    |     |   Docker Compose |
|------------------|     |------------------|
| Backend (:3334)  |---->| SurrealDB (:8000)|
| Frontend (:3337) |     | Redis* (:6381)   |
| Jobs + Schedules |     |                  |
+------------------+     +------------------+
```

Redis is optional. You need it only to run jobs in a separate worker process.

## Prerequisites

- Docker and Docker Compose
- Python 3.13+
- Node.js 24 and pnpm
- uv (Python package manager)

## Quick Start

```bash
# 1. Install dependencies
uv sync                           # Python packages
(cd apps/web && pnpm install)     # Frontend packages

# 2. Configure your shell
export SIBYL_OPENAI_API_KEY=sk-...
# SIBYL_JWT_SECRET is generated for you in development.

# 3. Start SurrealDB, the API, and the web app
moon run dev
```

To start only the databases, with Redis:

```bash
docker compose --env-file /dev/null --profile redis up -d surrealdb redis
```

## Service Definitions

The root [`docker-compose.yml`](https://github.com/hyperb1iss/sibyl/blob/main/docker-compose.yml)
defines SurrealDB, with optional `redis` and `eval` profiles. Start from that file rather than a
copy of its parts: its `surreal-init` container runs the checks described below, and a SurrealDB
service started without it can open existing data as an empty database.

- `surreal-init` checks the image and store path, then hands the data directory to uid 65532.
  `surrealdb` starts only after it exits cleanly.
- `surrealdb` runs `${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v4.0.1}` on
  `${SIBYL_SURREAL_PATH:-surrealkv:///data/sibyl.db}`, published on `${SIBYL_SURREAL_PORT:-8000}`,
  with its data in `${SURREAL_DATA_DIR:-./.moon/cache/surreal-dev}`.
- `surrealdb-eval` (the `eval` profile) is a separate database for benchmark runs, on
  `127.0.0.1:8018`, with data under `${SIBYL_RELEASE_ROOT:-./.moon/cache/surreal-eval}`.
- `redis` (the `redis` profile) runs Valkey 8 on `${SIBYL_REDIS_PORT:-6381}` without persistence.

The data lives in a bind mount under `.moon/cache/surreal-dev`, so it survives when the containers
are recreated and is easy to inspect. The SurrealDB image runs as uid and gid 65532, and
`surreal-init` hands the directory to that user before the server starts. On Linux this means a
plain `docker compose up` works with a directory your own user created.

**Data from SurrealDB 3.x:** SurrealDB 4.0 refuses it until it is converted, and the conversion is
one-way. Follow the [SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md). To stay on 3.x for now, set
both `SIBYL_SURREAL_IMAGE` to the 3.x image and `SIBYL_SURREAL_PATH=rocksdb:///data/sibyl.db`. Never
set only one: a 3.x server opened with `surrealkv://` serves an empty database beside your data.

`surreal-init` checks the image, the path, and the store before every start, and stops with the
reason instead of opening the data wrong. The [Compose section](./surrealdb-4-upgrade.md#compose) of
the upgrade page lists what it refuses.

## Port Mappings

| Service   | Host Port | Container Port | Purpose                       |
| --------- | --------- | -------------- | ----------------------------- |
| SurrealDB | 8000      | 8000           | Default local graph runtime   |
| Redis     | 6381      | 6379           | Optional coordination backend |

Redis uses 6381 on the host so that it does not collide with a Redis you already run.

## Moonrepo Commands

```bash
# Start SurrealDB only
moon run docker-up

# Stop databases
moon run docker-down

# Start SurrealDB, the API with in-process jobs, and the web app
moon run dev

# Start API only with in-process jobs (no frontend)
moon run dev-api

# Start frontend only
moon run dev-web

# Start a standalone worker process (used with SIBYL_COORDINATION_BACKEND=redis)
moon run api:worker

# Stop all services
moon run stop
```

## Full Stack Compose

`docker-compose.prod.yml` builds and runs everything in containers: the API (`backend`), the web app
(`frontend`), SurrealDB, and optionally Redis with a separate `worker`.

::: warning The frontend does not build as shipped

The `frontend` service builds from `./apps/web`, but its Dockerfile needs the repository root, so
the build stops at the first `COPY`. The image also sends browser requests to a host named `api`,
while this file names the service `backend`. Until the file is fixed, add this second file next to
it:

```yaml
# docker-compose.prod.fix.yml
services:
  backend:
    networks:
      default:
        aliases: [api]
  frontend:
    build:
      context: .
      dockerfile: apps/web/Dockerfile
```

:::

```bash
# 1. Copy the example settings outside the repository
mkdir -p ~/.sibyl
cp .env.example ~/.sibyl/prod.env
chmod 600 ~/.sibyl/prod.env

# 2. Edit ~/.sibyl/prod.env. All of these are required:
#   SIBYL_JWT_SECRET=<openssl rand -hex 32>
#   SIBYL_SURREAL_USERNAME=<a name for the database root user>
#   SIBYL_SURREAL_PASSWORD=<openssl rand -hex 32>
#   SIBYL_OPENAI_API_KEY=sk-...
#   SIBYL_ANTHROPIC_API_KEY=sk-ant-...

# 3. Start
docker compose --env-file ~/.sibyl/prod.env \
  -f docker-compose.prod.yml -f docker-compose.prod.fix.yml up -d
```

What to know before you use it:

- **Password sign-in is off** unless `SIBYL_LOCAL_AUTH_ENABLED=true`. `.env.example` sets it.
- **Only the variables the file names reach the containers.** `SIBYL_PUBLIC_URL`,
  `SIBYL_FRONTEND_URL`, `SIBYL_OIDC`, the mail settings, and `SIBYL_METRICS_SCRAPE_TOKEN` are not
  among them. Add those you need to the `environment` block of `backend`, and of `worker` if you run
  it.
- **Anthropic is the language model.** The file sets the provider and model itself, so another
  provider means editing the file.
- **SurrealDB's port is published** on every interface of the host, on
  `${SIBYL_SURREAL_PORT:-8000}`, and so is the API on 3334. Block both in your firewall or remove
  the `ports` entries if only a reverse proxy should reach Sibyl.
- **Data** is in the `surreal_data` volume. Backups, the settings key, and other server files are in
  `validation_receipts`. Compose puts the project name in front of both. Keep them together.

### Separate worker

Jobs run inside the backend by default. To run them in the `worker` container instead, set the
coordination backend and start the `redis` profile:

```bash
SIBYL_COORDINATION_BACKEND=redis docker compose --env-file ~/.sibyl/prod.env \
  -f docker-compose.prod.yml -f docker-compose.prod.fix.yml --profile redis up -d
```

Set both together. A worker without Redis coordination exits with an error, because the backend
would run every job itself. Use `local` or `redis` in this file, never `auto`: the file always sets
a Redis address, so `auto` picks `redis` even when no Redis runs.

The worker's health check, `sibyld worker --check`, passes while any worker is reporting to Redis.
With several workers it does not tell you which one.

### Behind a reverse proxy

Set `SIBYL_FORWARDED_ALLOW_IPS` to the proxy's own address, so sign-in rate limits count per client
address instead of counting the proxy as one client. Run the proxy as a container on the same
network and stop publishing port 3334. The
[trusted proxy reference](./environment.md#trusted-proxies) explains why a Docker bridge range is
never safe to list.

The browser connects to `NEXT_PUBLIC_API_URL` for live updates only, and this file takes it from
`SIBYL_SERVER_URL`. `SIBYL_API_URL` is the address the web server itself uses inside the network.

### Amazon Bedrock

Bedrock takes its Region, inference scope, API choice, and optional API key only from the
environment; the settings page has no field for them. AWS credentials come from the standard AWS
chain: environment keys, a shared profile (`SIBYL_BEDROCK_PROFILE` or `AWS_PROFILE`), AWS SSO, or an
instance role. Each container reads these for itself, so add the
[Bedrock variables](./environment.md#amazon-bedrock) and the credentials to the API container and to
the worker if you run one. The [Helm chart](./helm-chart.md#amazon-bedrock) shares them for you.

## Managed by the CLI

`sibyl docker` writes a Compose file and an env file with generated secrets to `~/.sibyl/docker`,
and runs the published images. Ports are published on `127.0.0.1` only.

```bash
sibyl docker init          # add --with-worker for a separate worker with Valkey
sibyl docker up
sibyl docker logs
sibyl docker down
```

Open `http://localhost:3337` and create the first account. An admin enters the provider keys in the
setup wizard or later in the AI settings; the generated files hold none.

::: danger Do not run `init --force` on an installation with data

`--force` writes a new SurrealDB password, signing secret, and settings key, but the `sibyl_surreal`
volume keeps the old password. Sibyl then cannot open its database, and provider keys saved in the
web app cannot be decrypted. Decide on `--with-worker` before the first start. If you must run
`--force` later, save `~/.sibyl/docker/.env` first and put it back afterwards.

:::

**Backups:** the generated file has no volume for backup archives, so they are lost when the API
container is recreated, for example by an upgrade. Mount one at `/home/sibyl/.sibyl`, or download
each archive. With `--with-worker`, scheduled backups are off until the API and the worker share a
directory named in `SIBYL_BACKUP_DIR`. See [Backup and Restore](../admin/backup-restore.md).

**Bundles from before 1.5** with a worker: `sibyl docker upgrade` corrects the Redis address and
moves the settings key from the API container into `.env`. If a key exists but cannot be read, the
upgrade stops and changes nothing.

## Quickstart Compose (Zero-Config)

To try Sibyl on one machine with published images, use `docker-compose.quickstart.yml`. It needs no
env file. You enter the API keys in the web app, which stores them encrypted in the database.

```bash
# Start with pre-built images from ghcr.io
docker compose --env-file /dev/null -f docker-compose.quickstart.yml up -d

# Open http://localhost:3337 and complete onboarding

# Run alongside an existing dev setup on offset ports
docker compose --env-file /dev/null \
  -f docker-compose.quickstart.yml \
  -f docker-compose.quickstart.test.yml up -d
```

Differences from the production compose:

- It pulls the published `sibyl-api` and `sibyl-web` images instead of building.
- `SIBYL_JWT_SECRET` and `SIBYL_SETTINGS_KEY` are generated when you do not set them, and kept in
  the `sibyl_secrets` volume. The `secrets-init` container writes the settings key before the API
  and worker start, because both must use the same one.
- It runs with `SIBYL_ENVIRONMENT=development` and a default SurrealDB password, `sibyl_quickstart`,
  and publishes its ports on every interface. Do not expose it to a network you do not trust.
- The backend service is named `api` and the frontend `web`.

**Upgrading a file from before 1.0 by hand:** keep the `secrets-init` service from the current file.
It gives the `sibyl_secrets` volume to the user the API runs as (uid `10001`; older images used
`1000`). To run an older API image on purpose, set `SIBYL_API_UID=1000` and `SIBYL_API_GID=1000`
while you do.

## Volume Persistence

| Setup                           | SurrealDB data                                           |
| ------------------------------- | -------------------------------------------------------- |
| `docker-compose.yml`            | `SURREAL_DATA_DIR`, by default `.moon/cache/surreal-dev` |
| `docker-compose.prod.yml`       | Volume `<project>_surreal_data`                          |
| `docker-compose.quickstart.yml` | Volume `sibyl_surreal`                                   |
| `sibyl docker` and `sibyl up`   | Volume `sibyl_surreal`                                   |

The quickstart file and the CLI share one volume name, so do not run both on one machine.

To delete the data of a `sibyl docker` installation for good:

```bash
# DESTROYS ALL DATA
sibyl docker down --volumes
```

## Connecting to Databases

### SurrealDB Health

```bash
curl http://localhost:8000/health
```

### Redis CLI

```bash
# Only when the redis profile is running
docker exec -it sibyl-redis redis-cli
```

## Troubleshooting

### Port Conflicts

If ports 8000 or 6381 are in use:

```bash
# Check what's using the port
lsof -i :8000
lsof -i :6381

# Stop conflicting services or modify docker-compose.yml ports
```

### Database Not Starting

```bash
# Check container logs
docker compose --env-file /dev/null logs surrealdb
docker compose --env-file /dev/null logs redis

# Try again
docker compose --env-file /dev/null up -d surrealdb
```

If `surrealdb` never starts, read `docker compose --env-file /dev/null logs surreal-init`. It names
the reason when it refuses the image, the path, or the data.

To start over with an empty development database, stop the services and move the data directory
aside. `docker compose down -v` does not clear it, because it is a bind mount:

```bash
moon run stop
mv .moon/cache/surreal-dev .moon/cache/surreal-dev.old
```

### Connection Refused

Ensure your shell environment uses the correct ports:

```bash
SIBYL_SURREAL_URL=ws://127.0.0.1:8000/rpc
SIBYL_REDIS_PORT=6381        # Only when coordination backend is redis
```

## Next Steps

- [Environment Variables](environment.md) - Full configuration options
- [Troubleshooting](troubleshooting.md) - Common issues
