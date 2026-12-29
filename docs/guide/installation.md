---
title: Installation
description: Install, run, update, move and remove Sibyl on macOS, Linux and Windows
---

# Installation

Use this page to install Sibyl on any system it supports, and later to update it, move it to a team
server or remove it. For your first ten minutes, the [Quick Start](./quick-start.md) is shorter.

| You want to                       | Go to                                                                      |
| --------------------------------- | -------------------------------------------------------------------------- |
| Use a server someone else runs    | [Install the command line tool](#install-the-command-line-tool)            |
| Run a server on your own computer | [Run a server](#run-a-server)                                              |
| Run a server for a team           | [Deployment](../deployment/index.md)                                       |
| Update, move or remove Sibyl      | [Update](#update), [move](#move-to-a-team-server), [remove](#remove-sibyl) |

## Install the command line tool

The `sibyl` command line tool (CLI) is all you need to use a server that already exists. Each line
installs it and connects this machine. Put your server's address in place of
`https://sibyl.example.com`:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com

# Windows (PowerShell)
uv tool install --upgrade sibyl-dev; sibyl setup 'https://sibyl.example.com'
```

[uv](https://docs.astral.sh/uv/) installs Python tools, and brings the Python they need. Keep
`--upgrade`: without it, uv leaves an older version in place. If you have no uv, macOS and Linux can
use Sibyl's installer, which adds it first:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh -s -- --remote https://sibyl.example.com
```

On Windows, install uv with `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`, then open
a new terminal.

Check the result:

```console
$ sibyl health
✓ sibyl is healthy
  Server:  1.6.0
  Client:  1.6.0
  Entities: 0
  Relationships: 0
```

`sibyl doctor` goes further, and checks your sign-in and the [agent setup](./skills.md) too.

## Run a server

There are two ways to run one on your own computer. Both listen only on this computer, use port 3334
for the API, and keep their data apart, so run one at a time.

|              | [With Docker](#with-docker)   | [Without Docker](#without-docker) |
| ------------ | ----------------------------- | --------------------------------- |
| **Systems**  | macOS, Linux, Windows         | macOS, Linux                      |
| **Web app**  | Yes, on port 3337             | No                                |
| **Database** | SurrealDB, on port 8000       | Built in                          |
| **Data**     | Docker volume `sibyl_surreal` | `~/.sibyl/data/surreal`           |
| **Backups**  | Docker volume `sibyl_files`   | `~/.sibyl/backups`                |
| **Settings** | `~/.sibyl/docker`             | Environment variables             |

A server needs access to two kinds of model. A **language model** finds the people, tools and
problems in what you save. An **embedding model** lets Sibyl search by meaning. By default these are
Anthropic and OpenAI. [Environment Variables](../deployment/environment.md#llm-configuration) lists
the other choices, including Gemini and Amazon Bedrock.

### With Docker

Install [Docker](https://docs.docker.com/get-docker/), start it, and run:

```bash
sibyl up
```

On macOS and Linux, the installer does the same and installs the CLI first:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

The first start takes your `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `GEMINI_API_KEY` from the shell
when they are set. It ends like this, and opens the web app:

```console
✓ Sibyl 1.6.0 is running
  Web app:  http://localhost:3337
  API:      http://localhost:3334
→ Connect this machine's CLI and agents: sibyl setup http://localhost:3334
```

Finish the setup page. It asks for keys the server does not have, and creates your account, which
owns the server. After that, others can join only by [invitation](../admin/inviting-users.md). Then
run the `sibyl setup` line, while the browser is still signed in.

Docker starts Sibyl again whenever Docker itself starts. [Run a Server](../cli/server.md) has every
option, such as other ports, `--no-browser` for a machine without a desktop, and `--with-worker` to
run background jobs in their own container.

### Without Docker

This runs the API and a built-in database as one process on macOS or Linux. There is no web app to
enter keys in, so set them in the shell first:

```bash
export SIBYL_ANTHROPIC_API_KEY=...
export SIBYL_OPENAI_API_KEY=...

uv tool install --upgrade sibyl-dev
uv tool install --upgrade sibyld
sibyl serve --background
```

On a new server, create the first account from the terminal, then connect. Your shell may keep the
password in its history:

```bash
sibyl auth local-signup --email ada@example.com --name Ada --password 'a long password'
sibyl setup http://localhost:3334
```

`sibyl down` stops it. To start it whenever you log in, run `sibyl serve --install`. That writes a
launchd or systemd file and prints the command that starts it.

**A service does not see your shell's variables.** Add the provider keys to that file before you
start it: under `EnvironmentVariables` for launchd, or as `Environment=` lines in the `[Service]`
section for systemd. [Run a Server](../cli/server.md#serve) says where the logs are.

### From source

To change Sibyl itself, clone the repository and run the setup script. You need Docker or Podman for
the database; the script installs the rest:

```bash
git clone https://github.com/hyperb1iss/sibyl.git
cd sibyl
./setup-dev.sh              # macOS or Linux
pwsh -File .\setup-dev.ps1  # Windows, with PowerShell 7 or later
moon run dev
```

The development server uses the same ports and keeps its data in `.moon/cache/surreal-dev`.
[CONTRIBUTING.md](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md) covers the rest of
the workflow, and [Docker Compose](../deployment/docker-compose.md) the individual services.

## Look after your server

```bash
sibyl docker status   # is it running?
sibyl docker logs     # what it logged
sibyl down            # stop it. Your data stays
sibyl up              # start it again
```

The server backs up its database every night and keeps the archives for 30 days, on the same disk.
Two things need a copy somewhere else:

- **An archive of the database.** Download one in the web app, under Settings, Backups.
- **`~/.sibyl/docker/.env`.** It holds the database password and the key that protects your saved
  provider keys, and cannot be recreated.

[Back Up and Restore](../admin/backup-restore.md) explains how to bring them back.

## Update

```bash
sibyl update --check   # show what would change
sibyl update           # change it, after asking
```

This updates the CLI, a running Docker server on this machine, and the skill and hook of your
agents. With Homebrew, run `brew upgrade hyperb1iss/tap/sibyl` first.
[Setup](../cli/setup.md#update) explains what `sibyl update` leaves alone, such as a new major
version of the database.

For a server without Docker, run `sibyl down` and `uv tool install --upgrade sibyld`. Then start it
again with `sibyl serve --background`. After Sibyl 1.10.0 or an earlier version, that start converts
the database, once, and [needs the network for it](../deployment/storage.md#first-start). If you
come from Sibyl 1.7.2 or earlier, also
[give your old memories their readers](./sharing-memory.md#old-memories-upgrade).

## Move to a team server

When your team gets a server, or you want yours on more than one computer, your projects can move
along:

1. Set up the server. [Ansible](../deployment/ansible.md) prepares one Ubuntu host with TLS, and can
   keep it on a private Tailscale network. [Kubernetes](../deployment/kubernetes.md) suits larger
   teams.
2. Connect each computer with `sibyl setup https://sibyl.example.com`.
3. Copy your projects over, one at a time, with [`sibyl migrate to-team`](../cli/migrate.md). It
   reads the database that `sibyl up` runs, so leave that server on. Your own server keeps its copy,
   and private memories stay private.

## Remove Sibyl

::: danger The first command deletes your memories

`sibyl down --destroy` removes the database, its backups and its settings for good. It asks first.
Download a backup before you confirm, or skip this command to keep the data.

:::

```bash
sibyl down --destroy                       # the Docker server, with its data
brew uninstall hyperb1iss/tap/sibyl        # the CLI, from Homebrew
uv tool uninstall sibyl-dev                # the CLI, from uv
uv tool uninstall sibyld                   # the server without Docker
```

Then delete what is left, if you want it gone:

- **`~/.sibyl`:** your sign-in, settings and links, and the data of a server without Docker
- **`~/.config/sibyl`:** writes that never reached a server; look with `sibyl pending-writes list`
  before you uninstall
- **The skill, the hook and the instruction block:** see
  [Remove them](./skills.md#change-or-remove-them)
- **The service file** from `sibyl serve --install`, after you stop the service

## If something fails

| Message                                                                       | What to do                                                                                                                                    |
| ----------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| "Unsupported OS"                                                              | The installer runs on macOS and Linux. On Windows, use the PowerShell line above                                                              |
| "Docker is not installed" or "The Docker daemon is not running"               | Install or start Docker, then run the command again                                                                                           |
| "Sibyl did not come up."                                                      | Read `sibyl docker logs`. If another program uses port 3334, 3337 or 8000, stop it or change the port in `~/.sibyl/docker/docker-compose.yml` |
| "A sibyl-api container that `sibyl up` did not start is already running."     | Stop it with the Compose file that started it                                                                                                 |
| "The Docker volume sibyl_surreal holds a database, but its password is gone." | Put your copy of `~/.sibyl/docker` back. The message also shows how to delete the data and start over                                         |
| "Sibyl is already set up in ..., so those options do nothing."                | Edit the `docker-compose.yml` in that folder and run `sibyl up`                                                                               |
| "The server program, sibyld, is not installed."                               | `uv tool install sibyld`                                                                                                                      |
| "needs sibyl ...+, this CLI is ..."                                           | Run the upgrade command that `sibyl setup` prints                                                                                             |
| "Local sign-in is disabled for this instance."                                | Update the CLI, then run `sibyl docker upgrade`. See [Signing In](./signing-in.md)                                                            |

When extraction or search reports a provider error, check the key in the web app's settings and the
credit on your provider account. For a server with other trouble, see
[Troubleshooting](../deployment/troubleshooting.md).
