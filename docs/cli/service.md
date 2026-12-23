# service

Run a Sibyl server on this machine without Docker, and have the system start it for you. `sibyld` is
the server program; the commands here run it with its own built-in database.

For a server in containers, use [`sibyl local`](./local.md) or [`sibyl docker`](./docker.md).

## Running the Daemon

Three top-level commands start and stop the server:

| Command       | What it does                                     |
| ------------- | ------------------------------------------------ |
| `sibyl serve` | Run the server in this terminal (Ctrl+C to stop) |
| `sibyl start` | Start the server in the background               |
| `sibyl stop`  | Stop the background server                       |

```bash
# Set up the local context, then run in this terminal
sibyl init --local
sibyl serve

# Or run it in the background and check that it works
sibyl start
sibyl doctor
sibyl stop
```

They need `sibyld` on your PATH and an active [context](./setup.md#contexts) whose server is this
machine (`localhost`, `127.0.0.1`, or `::1`). [`sibyl init --local`](./setup.md#contexts) creates
one.

`serve` and `start` take these options:

| Option         | Short | Default           | Description                                              |
| -------------- | ----- | ----------------- | -------------------------------------------------------- |
| `--host`       |       | `127.0.0.1`       | Address to listen on                                     |
| `--port`       | `-p`  | 3334              | Port to listen on                                        |
| `--transport`  | `-t`  | `streamable-http` | How MCP clients connect                                  |
| `--background` | `-d`  | false             | `serve` only: run in the background, as `start` does     |
| `--web`        |       | false             | Not available: this server has no web app, so it exits 1 |

For the web app, use [`sibyl docker up`](./docker.md).

`stop` waits five seconds for the server to exit. Change that with `--timeout <seconds>`.

The background server logs to `~/.sibyl/run/sibyld.log`, and its process ID is in
`~/.sibyl/run/sibyld.pid`.

To start the server again after a reboot, install a service file with
[`sibyl service install`](#service-install).

## Commands

| Command                                     | Description                                                 |
| ------------------------------------------- | ----------------------------------------------------------- |
| [`sibyl service install`](#service-install) | Write a service file that starts the server when you log in |
| [`sibyl service path`](#service-path)       | Print where that file goes on this system                   |

---

## service install

Write a service file for your user account: a launchd agent on macOS, a systemd user unit on Linux.
The command does not start the server. It prints the command that does.

```bash
sibyl service install [options]
```

| Option        | Short | Default           | Description                        |
| ------------- | ----- | ----------------- | ---------------------------------- |
| `--host`      |       | `127.0.0.1`       | Address to listen on               |
| `--port`      | `-p`  | 3334              | Port to listen on                  |
| `--transport` | `-t`  | `streamable-http` | How MCP clients connect            |
| `--force`     | `-f`  | false             | Overwrite an existing service file |

### Examples

```bash
# Install the service file for the active local context
sibyl service install

# Use another port and overwrite an existing file
sibyl service install --port 3344 --force
```

Then start the service with the command it printed:

```bash
# macOS
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/tech.hyperbliss.sibyl.plist

# Linux
systemctl --user enable --now sibyl.service
```

---

## service path

Print where the service file goes on this system.

```bash
sibyl service path
```

The path is `~/Library/LaunchAgents/tech.hyperbliss.sibyl.plist` on macOS and
`~/.config/systemd/user/sibyl.service` on Linux.

## Notes

- `service install` needs an active context for this machine, like the commands above. Switch to an
  existing one with `sibyl config context use local`.
- The service runs `sibyld serve --embedded` and logs to `~/.sibyl/run/sibyld.service.log`.
- Service files work on macOS and Linux only.

## Related Commands

- [Contexts](./setup.md#contexts) - Create the local context the service runs against
- [`sibyl doctor`](./setup.md#doctor) - Check that the server answers
- [`sibyl local`](./local.md) - Run the server in Docker instead
