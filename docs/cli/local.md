# local

Run Sibyl on this machine with Docker: the API server, the web UI, and the SurrealDB database. The
first start generates secrets, writes a compose file under `~/.sibyl/local`, and opens the web UI.

To choose the image version, change ports, or add a separate job worker, use
[`sibyl docker`](./docker.md) instead. Use one or the other on a machine: both name their containers
the same and keep their data in the same Docker volume, `sibyl_surreal`.

## Commands

| Command                                 | Description                                  |
| --------------------------------------- | -------------------------------------------- |
| [`sibyl up`](#up)                       | Start the local instance                     |
| [`sibyl down`](#down)                   | Stop the local instance                      |
| [`sibyl local upgrade`](#local-upgrade) | Move a running instance to new server images |
| [`sibyl local status`](#local-status)   | Show status of local services                |
| [`sibyl local logs`](#local-logs)       | Show logs from local services                |
| [`sibyl local reset`](#local-reset)     | Reset the instance (removes all data)        |
| [`sibyl local setup`](#local-setup)     | Set up Claude/Codex integration              |

---

## up

Start the instance, wait up to two minutes for the API to answer, and open the web UI. The command
exits with code 1 if the API is not healthy by then. Later starts reuse the saved configuration. If
Sibyl is already running, it changes nothing and prints the addresses.

Sibyl needs an API key for a model provider to extract entities and build embeddings. The first
start copies `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` from your environment when they are set.
Otherwise it prints a warning, and you add the keys in the web UI.

```bash
sibyl up [options]
```

| Option         | Default | Description                           |
| -------------- | ------- | ------------------------------------- |
| `--no-browser` | false   | Don't open the browser after starting |
| `--pull`       | false   | Pull the images before starting       |

### Examples

```bash
# Start and open the web UI
sibyl up

# Pull the images first, and leave the browser closed
sibyl up --no-browser --pull
```

Set `SIBYL_IMAGE_TAG` to start a version other than this CLI's own.

---

## down

Stop the instance. Your data stays, unless you pass `--destroy`.

```bash
sibyl down [options]
```

| Option      | Default | Description          |
| ----------- | ------- | -------------------- |
| `--destroy` | false   | Also delete all data |

---

## local upgrade

Move a running instance to newer images. The command pulls the images while the current containers
keep serving, so a failed pull changes nothing. Then it updates the compose file and recreates the
containers. [`sibyl update`](./setup.md#update) runs this for you after it upgrades the CLI.

**Which version it moves to.** Without `--tag`, the version of this CLI. If the instance runs a
newer release than that, the command stops and changes nothing, because an older API must not run
against a database a newer one has changed. Pass `--tag` to choose another version, older ones
included.

**When it stops without changing anything:**

- The instance is not running. It is never started for you.
- Docker cannot report the state of the containers, or the current tag cannot be read.
- Another `sibyl local upgrade` is running.
- The running Sibyl was started by [`sibyl docker`](./docker.md). Use `sibyl docker upgrade` for it.

**If the new version does not start.** There is no rollback once the new services start, because the
new version may already have changed the data. If they fail, or are not healthy within two minutes,
the command keeps the new version in the compose file and says so. A slow migration may still
finish: check with `sibyl local status` and `sibyl local logs`. To try the start again, run the same
`sibyl local upgrade --tag <tag>`, or `SIBYL_IMAGE_TAG=<tag> sibyl up` if nothing is running.

**SurrealDB.** The database image moves up with Sibyl within the same major version. An image that
is newer than this CLI's, that you wrote into the compose file yourself, or that is on an older
major version stays as it is. `sibyl up` follows the same rule.

To move the database from SurrealDB 3 to 4, run `sibyl local upgrade --surreal-major` on its own. It
converts the data in place and cannot be reversed in place, so it asks first and keeps a copy of the
old data in the `sibyl_surreal_3x_backup` volume. The steps, the cases it refuses, and the rollback
are the same as for [`sibyl docker upgrade --surreal-major`](./docker.md#docker-upgrade). The
[SurrealDB 4 upgrade runbook](../deployment/surrealdb-4-upgrade.md) covers the move in depth.

```bash
sibyl local upgrade [options]
```

| Option            | Short | Default            | Description                                                 |
| ----------------- | ----- | ------------------ | ----------------------------------------------------------- |
| `--tag`           |       | this CLI's version | Version to move to; required to move to an older one        |
| `--surreal-major` |       | false              | Move SurrealDB to this CLI's major version (one way)        |
| `--yes`           | `-y`  | false              | Skip the `--surreal-major` confirmation (it defaults to no) |

---

## local status

Show the status of local Sibyl services.

```bash
sibyl local status
```

---

## local logs

Show the logs of every service, or of the one you name, and keep printing new lines until you press
Ctrl+C.

```bash
sibyl local logs [service] [options]
```

| Argument  | Required | Description                               |
| --------- | -------- | ----------------------------------------- |
| `service` | No       | Service name: `api`, `web` or `surrealdb` |

| Option     | Short | Default | Description                                   |
| ---------- | ----- | ------- | --------------------------------------------- |
| `--follow` | `-f`  | on      | Keep printing new lines; cannot be turned off |
| `--tail`   |       | 100     | Number of earlier lines to show first         |

---

## local reset

Stop the containers, delete all data, and remove `~/.sibyl/local` with its configuration and
secrets. It asks first, unless you pass `--force`.

::: warning

The data is in the volume that [`sibyl docker`](./docker.md) also uses. `local reset` and
`down --destroy` delete a `sibyl docker` deployment's data on this machine too.

:::

```bash
sibyl local reset [options]
```

| Option    | Short | Default | Description       |
| --------- | ----- | ------- | ----------------- |
| `--force` | `-f`  | false   | Skip confirmation |

---

## local setup

Install the Sibyl skill for Claude Code and Codex, and the Claude Code hook that loads Sibyl context
when a session starts or resumes. Codex gets the skill only. The command then prints the block of
instructions to add to your `CLAUDE.md` or `AGENTS.md`. It exits with code 1 if the hook could not
be installed.

[`sibyl setup`](./setup.md) does the same and also connects this machine to a server.

```bash
sibyl local setup [options]
```

| Option      | Short | Default | Description                                |
| ----------- | ----- | ------- | ------------------------------------------ |
| `--status`  | `-s`  | false   | Only show what is installed                |
| `--snippet` |       | false   | Only print the block of agent instructions |

## Notes

- The services listen on `127.0.0.1` only: the web UI on port `3337`, the API on `3334`, and
  SurrealDB on `8000`.

## Related Commands

- [`sibyl docker`](./docker.md) - A Docker deployment with chosen versions and ports
- [`sibyl service`](./service.md) - Run the server without Docker
- [`sibyl doctor`](./setup.md#doctor) - Check the connection after starting
- [`sibyl skill`](./setup.md#skill) - Install the skill without the hook
