# docker

Run Sibyl on this machine with Docker, with versions, ports and services you choose. `sibyl docker`
writes a compose file and generated secrets to `~/.sibyl/docker`, then starts, stops and upgrades
the containers. It can add a separate worker for background jobs and the web crawler.

If you do not need those choices, use [`sibyl local`](./local.md) and its short forms `sibyl up` and
`sibyl down`. Use one or the other on a machine: both name their containers the same and keep their
data in the same Docker volume, `sibyl_surreal`.

## Commands

| Command                                   | Description                        |
| ----------------------------------------- | ---------------------------------- |
| [`sibyl docker init`](#docker-init)       | Write the compose file and secrets |
| [`sibyl docker up`](#docker-up)           | Start the Docker deployment        |
| [`sibyl docker logs`](#docker-logs)       | Show Docker deployment logs        |
| [`sibyl docker down`](#docker-down)       | Stop the Docker deployment         |
| [`sibyl docker upgrade`](#docker-upgrade) | Move the deployment to new images  |

---

## docker init

Write the compose file and a `.env` file with generated secrets to `~/.sibyl/docker`, and create a
[named context](./setup.md#contexts) for the deployment, or update the one that has that name. It
starts nothing; run `sibyl docker up` next.

```bash
sibyl docker init [options]
```

| Option                         | Short | Default       | Description                                                          |
| ------------------------------ | ----- | ------------- | -------------------------------------------------------------------- |
| `--api-port`                   |       | 3334          | Host API port                                                        |
| `--web-port`                   |       | 3337          | Host web port                                                        |
| `--surreal-port`               |       | 8000          | Host SurrealDB port                                                  |
| `--tag`                        |       | (CLI version) | Sibyl release to run                                                 |
| `--with-worker`                |       | false         | Run background jobs in their own container, with Valkey as the queue |
| `--with-crawler`               |       | false         | Use the images that include the web crawler                          |
| `--context`                    |       | `docker`      | Name of the context                                                  |
| `--activate` / `--no-activate` |       | on            | Make the context the active one                                      |
| `--force`                      | `-f`  | false         | Overwrite existing files                                             |

`SIBYL_IMAGE_TAG` in the environment sets the default for `--tag`.

::: warning

`--force` also replaces the generated secrets: the SurrealDB password, the key that signs logins,
and the key that encrypts provider API keys saved in the web UI. Everyone has to sign in again, and
the saved provider keys can no longer be read. An existing database may keep its old password and
refuse the new one. Back up `~/.sibyl/docker/.env` first, or edit the files by hand.

:::

### Examples

```bash
# Generate the default stack and activate its context
sibyl docker init

# Pin a tag and add the worker + crawler services
sibyl docker init --tag 1.6.0 --with-worker --with-crawler

# Write the files again, with new secrets
sibyl docker init --force
```

---

## docker up

Start the deployment in the background. The command returns when the containers have started, which
is before the API is ready; check with `sibyl health`.

```bash
sibyl docker up [options]
```

| Option   | Default | Description                                           |
| -------- | ------- | ----------------------------------------------------- |
| `--pull` | false   | Pull images before starting; a failed pull is ignored |

---

## docker logs

Show the logs of every service, or of the one you name.

```bash
sibyl docker logs [service] [options]
```

| Argument  | Required | Description                                                                                  |
| --------- | -------- | -------------------------------------------------------------------------------------------- |
| `service` | No       | `api`, `web`, `surrealdb` or `surreal-init`; also `worker` and `valkey` with `--with-worker` |

| Option                     | Short | Default | Description                           |
| -------------------------- | ----- | ------- | ------------------------------------- |
| `--follow` / `--no-follow` | `-f`  | on      | Keep printing new lines               |
| `--tail`                   |       | 100     | Number of earlier lines to show first |

---

## docker down

Stop the deployment. Your data stays, unless you pass `--volumes`.

```bash
sibyl docker down [options]
```

| Option      | Short | Default | Description                                                                      |
| ----------- | ----- | ------- | -------------------------------------------------------------------------------- |
| `--volumes` | `-v`  | false   | Also delete all data, including that of a `sibyl local` instance on this machine |

---

## docker upgrade

Move the deployment to new images. Upgrade the CLI first: the command also moves SurrealDB to the
version this CLI was released with (`v4.0.1`). With `--tag` Sibyl moves to that release. Without it,
the command pulls the version already in the compose file again.

1. It pulls every image. If a pull fails, it exits with code 1 and the deployment stays as it was.
2. It writes the new versions into the compose file.
3. It recreates SurrealDB, waits for it to report healthy, and then starts the new API.

If the start fails, the command exits with code 1 and keeps the new versions in the compose file,
because the new SurrealDB may already have opened the data. Try again with `sibyl docker up`.

SurrealDB stays at its version, with a warning, when `SIBYL_SURREAL_IMAGE` is set in
`~/.sibyl/docker/.env` or the shell, when you wrote its image into the compose file yourself, or
when it is newer than this CLI's.

An upgrade never moves SurrealDB to a new major version. A deployment on `v3` keeps its SurrealDB
service unchanged while the Sibyl images move, and the command says so. To move the database, run
`sibyl docker upgrade --surreal-major`. It converts the data in place and cannot be reversed in
place:

1. It asks first (the default is no; `--yes` skips the question) and runs on its own, without
   `--tag`. It refuses with nothing changed in these cases:
   - The deployment runs a Sibyl API older than 1.4.14, the first release whose API rebuilds a
     converted store's indexes, or one whose tag is not a release (a custom build). Move it first
     with `sibyl docker upgrade --tag <release>`, 1.4.14 or newer; the refusal prints the exact
     command. `SIBYL_IMAGE_TAG` does not change this.
   - SurrealDB keeps its data anywhere but the `sibyl_surreal` volume as `init` writes it: a bind
     mount, another or renamed volume, or a second mount over `/data`. Move such storage by hand
     with the runbook.
   - The SurrealDB command was edited by hand, or `SIBYL_SURREAL_IMAGE` is set.
   - The [`sibyl local`](./local.md) runtime still runs `v3` on the `sibyl_surreal` volume both
     runtimes share.
2. It pulls the new image, stops the API, worker, web, and SurrealDB, copies the `sibyl_surreal`
   volume into `sibyl_surreal_3x_backup` (refusing a backup volume that already holds data), saves
   the compose file as `docker-compose.yml.surreal3x.bak`, and checks that about twice the store's
   size is free. A failure up to here starts the stack again on `v3` with the store untouched.
3. It starts SurrealDB `v4` with the conversion switched on and waits for it to answer, for 30
   seconds per GB of store plus 5 minutes, and at least 10 minutes. Nothing listens while it
   converts.
4. It switches the conversion off, starts the stack, and waits for the API to report ready: the API
   rebuilds the auth and content indexes before it serves. Each organization's graph rebuilds its
   indexes on its first use, so the first requests for each organization can be slow.

When it finishes, it prints how to roll back from the copy, and the commands that delete the `v3`
copies once you have checked your data. If something fails after SurrealDB `v4` starts, the command
stops, says how far it got, and prints the same rollback. It deletes nothing, and the conversion or
the index rebuild may still be running.

::: warning

Never start SurrealDB `v3` on the converted volume. It opens the volume as an empty database.

:::

The [SurrealDB 4 upgrade runbook](../deployment/surrealdb-4-upgrade.md) covers the move in depth.
[`sibyl update`](./setup.md#update) tells you when a deployment is on an older major version, and
never makes this move itself.

```bash
sibyl docker upgrade [options]
```

| Option            | Short | Default | Description                                                 |
| ----------------- | ----- | ------- | ----------------------------------------------------------- |
| `--tag`           |       | (none)  | Sibyl release to move to                                    |
| `--surreal-major` |       | false   | Move SurrealDB to this CLI's major version (one way)        |
| `--yes`           | `-y`  | false   | Skip the `--surreal-major` confirmation (it defaults to no) |

### Examples

```bash
sibyl docker upgrade --tag 1.6.0

# Move SurrealDB from v3 to v4 by converting its data in place
sibyl docker upgrade --surreal-major
```

## Notes

- The services listen on `127.0.0.1` only. To reach them from other machines, put a reverse proxy in
  front; see [Deployment](../deployment/index.md).
- Keep `~/.sibyl/docker/.env` safe and backed up. It holds the database password and the server's
  keys, and only your user can read it.
- Every subcommand except `init` stops if you have not run `sibyl docker init`.

## Related Commands

- [`sibyl local`](./local.md) - Run Sibyl with Docker and the default choices
- [`sibyl service`](./service.md) - Run the server without Docker
- [`sibyl update`](./setup.md#update) - Upgrade the CLI and a running deployment together
