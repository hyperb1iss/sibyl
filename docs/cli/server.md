---
title: Run a Server
description: Start, stop, upgrade and convert a Sibyl server on your own machine
---

# Run a Server

There are two ways to run a Sibyl server on your own machine:

| Command                 | What runs                                             | Choose it for            |
| ----------------------- | ----------------------------------------------------- | ------------------------ |
| [`sibyl up`](#up)       | The API, the web app and the database, in Docker      | Most people              |
| [`sibyl serve`](#serve) | The API alone, with a built-in database and no Docker | A small, API-only server |

[`sibyl down`](#down) stops either one. Run one at a time: they keep separate data and use the same
port. Both listen on `127.0.0.1` only; to reach a server from other machines, see
[Deployment](../deployment/index.md).

After the first start, connect this machine's CLI and agents with [`sibyl setup`](./setup.md):
`sibyl setup http://localhost:3334`.

## up

```bash
sibyl up
```

The first start writes a compose file and new secrets to `~/.sibyl/docker`, starts the containers,
waits until the API is ready, and opens the web app. Later starts use the same files and change
nothing in them, so you can edit the compose file yourself.

The first start copies `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GEMINI_API_KEY` from your shell
when they are set. You can also enter keys in the web app.

| Option           | Description                                                 |
| ---------------- | ----------------------------------------------------------- |
| `--no-browser`   | Don't open the web app afterwards                           |
| `--pull`         | Pull the images first                                       |
| `--tag`          | First start: the Sibyl release to run (default: this CLI's) |
| `--api-port`     | First start: the API port (default: 3334)                   |
| `--web-port`     | First start: the web app port (default: 3337)               |
| `--surreal-port` | First start: the database port (default: 8000)              |
| `--with-worker`  | First start: run background jobs in their own container     |

To change a first-start choice later, edit `~/.sibyl/docker/docker-compose.yml` and run `sibyl up`
again. A new port also goes into the `http://localhost` addresses in that file.

::: warning Back up `~/.sibyl/docker/.env`

It holds the database password and the key that encrypts provider keys saved in the web app. Neither
can be recovered from the server.

:::

An older CLI may have written this folder as `~/.sibyl/local`. Every command here finds it and keeps
using it.

## down

```bash
sibyl down
```

Stops the Docker server, or one started with `sibyl serve --background`. Your data and its nightly
backups stay.

`sibyl down --destroy` also deletes the Docker database, the backups, and the folder with the
settings and secrets. It asks first, unless you pass `--yes`.

::: warning Update the CLI before you stop a server from 1.6 or earlier

Those releases kept the nightly backups inside the API container, and their `sibyl down` deletes
them with it. From 1.7 on, the CLI copies such backups to a `backups` folder beside the server's
settings before it stops or replaces a container, and prints the path: `~/.sibyl/local/backups` for
most servers from 1.6, otherwise `~/.sibyl/docker/backups`. The web app still lists these backups
but can no longer download them, so take the files from the folder. New ones are in the Docker
volume `sibyl_files`.

:::

## docker

These commands manage the server that `sibyl up` started.

| Command                | Description                                                        |
| ---------------------- | ------------------------------------------------------------------ |
| `sibyl docker status`  | Show the containers and their health                               |
| `sibyl docker logs`    | Show the last 100 lines of each service, or of the one you name    |
| `sibyl docker upgrade` | Move the server to this CLI's version, or to `--tag`, and start it |

`logs` takes `--tail <n>` for more lines, and `--follow` to keep printing new ones.

### docker upgrade

```bash
sibyl docker upgrade
sibyl docker upgrade --tag 1.10.0
```

[`sibyl update`](./setup.md#update) runs this for you after it upgrades the CLI. The new images are
pulled while the old server keeps running, and a failed pull leaves it running as it was. What you
edited in the compose file stays. A server whose API image is your own is not upgraded: set the
image in the compose file and run `sibyl up`.

**Older versions.** Without `--tag`, a server that is newer than this CLI is left alone, because an
older API must not open data a newer one may have changed.

**If the new version does not start.** The compose file keeps the new version, for the same reason.
See why with `sibyl docker logs`, then try again with `sibyl up`. A long migration can take longer
than the two minutes the command waits.

**SurrealDB.** The database image moves up with Sibyl within its major version. An image you wrote
into the compose file, set with `SIBYL_SURREAL_IMAGE`, or that is newer than this CLI's stays.

### Move from SurrealDB 3 to 4

```bash
sibyl docker upgrade --surreal-major
```

An ordinary upgrade never crosses a SurrealDB major version. This one converts the data in place,
one way. It asks first, and keeps a copy of the old data in the `sibyl_surreal_3x_backup` volume, so
about four times the size of the database must be free.

It refuses, with nothing changed, when:

- the server runs a Sibyl older than 1.5.0, or an image whose tag is not a release. Move it first
  with `sibyl docker upgrade --tag <release>`.
- the database is anywhere but the `sibyl_surreal` volume.
- an older CLI left a second setup in `~/.sibyl`, which could still open the data with SurrealDB 3.
- the command that starts SurrealDB was changed to open another path, or `SIBYL_SURREAL_IMAGE` is
  set.

When it finishes, or fails after the conversion began, it prints how to go back to the copy. The
[SurrealDB 4 upgrade runbook](../deployment/surrealdb-4-upgrade.md) covers the move in depth.

::: warning

Never start SurrealDB 3 on the converted volume. It opens the volume as an empty database.

:::

## serve

```bash
uv tool install sibyld   # the server program, once
sibyl serve
```

Runs the server in this terminal until you press Ctrl+C. Its data is in `~/.sibyl/data/surreal`. It
needs macOS or Linux. On Windows, use [`sibyl up`](#up).

There is no web app to enter provider keys in. Set `SIBYL_ANTHROPIC_API_KEY` and
`SIBYL_OPENAI_API_KEY`, or
[the ones for your provider](../deployment/environment.md#llm-configuration), in the shell before
you start it.

| Option               | Description                                         |
| -------------------- | --------------------------------------------------- |
| `--background`, `-d` | Run in the background; stop it with `sibyl down`    |
| `--install`          | Write a service file that starts it when you log in |
| `--force`            | With `--install`, replace an existing service file  |
| `--port`, `-p`       | Port to listen on (default: 3334)                   |
| `--host`             | Address to listen on (default: `127.0.0.1`)         |

`--install` writes one of these files, and prints the command that starts the service. It does not
start it.

| System | File                                                 | Where provider keys go                          |
| ------ | ---------------------------------------------------- | ----------------------------------------------- |
| macOS  | `~/Library/LaunchAgents/tech.hyperbliss.sibyl.plist` | A dictionary named `EnvironmentVariables`       |
| Linux  | `~/.config/systemd/user/sibyl.service`               | `Environment=` lines in the `[Service]` section |

::: warning A service does not get your shell's provider keys

Add them to the service file before you start it. `--install --force` writes the file again without
them.

:::

A background server logs to `~/.sibyl/run/sibyld.log`, and the service to
`~/.sibyl/run/sibyld.service.log`.

After an upgrade from Sibyl 1.9.0 or an earlier version, the first start can take about two minutes,
because the server
[builds the search indexes again](../deployment/storage.md#repair-the-search-indexes) before it
answers. A database with more than 2,000 entries needs a command for that, and until then saving can
fail.
