# Docker Compose for Development

The repository has three Docker Compose files for people who work on Sibyl itself. This page says
what each one runs, and how to use two of them side by side. To run a server for yourself or your
team, [choose a setup](./index.md) instead.

| File                                                     | What it runs                                            | Sibyl runs from                 |
| -------------------------------------------------------- | ------------------------------------------------------- | ------------------------------- |
| [`docker-compose.yml`](#the-development-database)        | SurrealDB, and optionally Redis. You run Sibyl natively | Your checkout, with reload      |
| [`docker-compose.quickstart.yml`](#the-published-images) | Everything, without any setup                           | The published images            |
| [`docker-compose.prod.yml`](#images-from-your-checkout)  | Everything, with production settings                    | Images built from your checkout |

The commands need a checkout of the repository.
[Contributing](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md) sets one up.

## The Development Database

`moon run dev` starts the database, the API, and the web app together. To start parts of it:

```bash
moon run docker-up     # only SurrealDB
moon run dev-api       # SurrealDB and the API, with jobs inside it
moon run dev-web       # only the web app
moon run stop          # stop everything
```

**Check:** the database answers without an error, and so does the API when you started it:

```bash
curl -f http://localhost:8000/health
curl -s http://localhost:3334/api/health
```

| Service   | Port on your machine            | Data                                             |
| --------- | ------------------------------- | ------------------------------------------------ |
| SurrealDB | `8000`, or `SIBYL_SURREAL_PORT` | `.moon/cache/surreal-dev`, or `SURREAL_DATA_DIR` |
| Redis     | `6381`, or `SIBYL_REDIS_PORT`   | None. It starts empty every time                 |
| API       | `3334`, or `SIBYL_SERVER_PORT`  | In SurrealDB                                     |
| Web app   | `3337`, or `SIBYL_WEB_PORT`     | None                                             |

**Redis** is only for work on the separate worker. Start it with its profile, and run the API and
the worker with `SIBYL_COORDINATION_BACKEND=redis`:

```bash
docker compose --env-file /dev/null --profile redis up -d surrealdb redis
moon run api:worker
```

**The `surreal-init` container** runs before every start. It checks that the image, the store path,
and the data fit together, stops with the reason when they do not, and gives the data directory to
the user SurrealDB runs as (65532). Do not copy the `surrealdb` service into another file without
it: SurrealDB can open existing data as an empty database.

**Data from SurrealDB 3.x** is refused until you convert it, one way. Follow the
[SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md#compose). To stay on 3.x, set both
`SIBYL_SURREAL_IMAGE` to a 3.x image and `SIBYL_SURREAL_PATH=rocksdb:///data/sibyl.db`, never only
one.

To start over with an empty database, stop the services and move its directory aside.
`docker compose down -v` does not clear it, because it is not a Docker volume:

```bash
moon run stop
mv .moon/cache/surreal-dev .moon/cache/surreal-dev.old
```

The `eval` profile adds `surrealdb-eval`, a separate database for benchmarks on `127.0.0.1:8018`,
with its data under `.moon/cache/surreal-eval`.

## A Second Instance Beside the First

Give the second one its own project name, ports, and database, for example to test a change while
your other instance keeps running:

```bash
export COMPOSE_PROJECT_NAME=sibyl-test
export SIBYL_SERVER_PORT=3344
export SIBYL_WEB_PORT=3347
export SIBYL_SURREAL_PORT=8010
export SURREAL_DATA_DIR=./.moon/cache/surreal-test
export SIBYL_SURREAL_URL=ws://127.0.0.1:8010/rpc
export SIBYL_SURREAL_USERNAME=root
export SIBYL_SURREAL_PASSWORD=root

docker compose --env-file /dev/null up -d surrealdb
uv run --directory apps/api sibyld serve

# In another terminal, with the same variables
SIBYL_BACKEND_URL=http://localhost:3344 pnpm -C apps/web dev
```

`SIBYL_BACKEND_URL` tells the development web server where the API is. In the published web image it
is fixed when the image is built.

To use the CLI with it, save it once with `sibyl auth login http://localhost:3344 -c test`, and add
`-C test` to your commands.

## The Published Images

`docker-compose.quickstart.yml` runs the published images with generated secrets. Use it to see a
release the way a new user does:

```bash
docker compose --env-file /dev/null -f docker-compose.quickstart.yml up -d
```

Open `http://localhost:3337`. To run it beside your development instance, add the file that moves
its ports:

```bash
docker compose --env-file /dev/null \
  -f docker-compose.quickstart.yml -f docker-compose.quickstart.test.yml up -d
```

- **Do not expose it to a network you do not trust.** It runs in `development` mode with a password
  that everyone knows, and publishes its ports on every interface.
- **It shares the volume `sibyl_surreal` with `sibyl up`,** so do not run both on one machine.
- **Its secrets are in the volume `sibyl_secrets`.** The `secrets-init` container writes the
  settings key before the API and the worker start, and gives the volume to the API's user
  (`10001`). To run an old API image whose user is `1000`, set `SIBYL_API_UID=1000` and
  `SIBYL_API_GID=1000`.
- **The services are called `api` and `web`.** In the other files, the API is `backend`.

## Images From Your Checkout

`docker-compose.prod.yml` builds the API and the web app from your checkout and runs them with
production settings.

```bash
# 1. Keep the settings outside the repository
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
docker compose --env-file ~/.sibyl/prod.env -f docker-compose.prod.yml up -d
```

- **Password sign-in is off** unless `SIBYL_LOCAL_AUTH_ENABLED=true`. `.env.example` sets it.
- **Only the variables that the file names reach the containers.** `SIBYL_PUBLIC_URL`,
  `SIBYL_FRONTEND_URL`, `SIBYL_OIDC`, the mail settings, the
  [Bedrock settings](./environment.md#amazon-bedrock), and `SIBYL_METRICS_SCRAPE_TOKEN` are not
  among them. Add those you need to the `environment` block of `backend`, and of `worker` if you run
  it.
- **Anthropic is the language model.** The file sets the provider and the model itself.
- **The ports of SurrealDB (8000) and the API (3334) are open on every interface.** Block them in
  your firewall, or remove the `ports` entries.
- **Behind a reverse proxy,** run the proxy as a container on the same network, set
  `SIBYL_FORWARDED_ALLOW_IPS` to its address, and stop publishing port 3334. A Docker bridge range
  is never safe to trust; see [Trusted Proxies](./environment.md#trusted-proxies).
- **`SIBYL_SERVER_URL` is also the address the browser uses for live updates.**
- **Data** is in the volumes `<project>_surreal_data` and `<project>_validation_receipts`. The
  second one also holds backups and the settings key, so keep them together.

Jobs run inside the API. To run them in the `worker` container, set the backend and the profile
together:

```bash
SIBYL_COORDINATION_BACKEND=redis docker compose --env-file ~/.sibyl/prod.env \
  -f docker-compose.prod.yml --profile redis up -d
```

A worker without Redis coordination exits with an error. Never use `auto` in this file: it always
sets a Redis address, so `auto` chooses `redis` even when no Redis runs. The worker's health check
(`sibyld worker --check`) passes while any worker reports to Redis, so it does not tell you which
one.

## If the Database Does Not Start

`surreal-init` names the reason when it refuses the image, the path, or the data:

```bash
docker compose --env-file /dev/null logs surreal-init surrealdb
```

If the log says that a port is in use, find the program with `lsof -i :8000`, or choose another port
with `SIBYL_SURREAL_PORT`.
