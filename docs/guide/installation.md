---
title: Installation
description: Install the Sibyl CLI, run a server, or set up the monorepo
---

# Installation

Sibyl has a server and a command line client. Most people only need the client, because their team
already runs a server. Pick the section that matches what you want:

| You want to                              | Go to                                                   |
| ---------------------------------------- | ------------------------------------------------------- |
| Connect to a server someone already runs | [Connect to a Sibyl Server](#connect-to-a-sibyl-server) |
| Run a server on your own machine         | [Run a Server](#run-a-server)                           |
| Change Sibyl's code                      | [Monorepo Development](#monorepo-development)           |
| Run a server for a team                  | [Deployment](../deployment/index.md)                    |

## Connect to a Sibyl Server

Install the CLI, then run [`sibyl setup`](../cli/setup.md) with your server's URL. The web app's
Connect card shows the same line with your server's URL filled in:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com

# Windows (PowerShell)
uv tool install --upgrade sibyl-dev; sibyl setup 'https://sibyl.example.com'

# macOS or Linux without uv: the installer adds it, then runs sibyl setup
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh -s -- --remote https://sibyl.example.com
```

[uv](https://docs.astral.sh/uv/) is a Python tool installer. Keep `--upgrade` on the uv line: a
plain `uv tool install` leaves an older CLI in place.

`sibyl setup` signs you in through the browser, installs the Sibyl skill for Claude Code, Codex, and
other agents, and adds the Claude Code SessionStart hook. Connecting needs no provider API keys and
no MCP config; the server's operator configures the models once.

To let an agent do it instead, give it this sentence:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

Copy the exact sentence from the web app's Connect card: `/agent` is served by the web app, so on a
deployment where the web app and API have separate origins the card points at `/api/setup/agent.md`
on the API instead. See [Hand It To An Agent](../cli/setup.md#hand-it-to-an-agent).

## Run a Server

| Option                              | Runs in | Web app | Data directory or bundle  | Choose it for                                     |
| ----------------------------------- | ------- | ------- | ------------------------- | ------------------------------------------------- |
| [`sibyl up`](#local-server)         | Docker  | Yes     | `~/.sibyl/local`          | Trying Sibyl on your own machine                  |
| [`sibyl docker`](#docker-self-host) | Docker  | Yes     | `~/.sibyl/docker`         | A server whose compose file and image you control |
| [Embedded daemon](#local-host-mode) | Host    | No      | `~/.sibyl/data/surreal`   | An API-only server without Docker                 |
| [`moon run dev`](#development-mode) | Host    | Yes     | `.moon/cache/surreal-dev` | Working on Sibyl's code                           |

Every option uses port 3334 for the API unless you change it, so run one at a time. `sibyl up` and
`sibyl docker` are separate installs with separate data, and they use the same container names.

A server needs two model services before it can extract and search knowledge:

- **A language model**: Anthropic, OpenAI, Gemini, or Claude through Amazon Bedrock. It extracts
  entities from what you save and writes synthesis drafts.
- **An embedding provider**: OpenAI, Gemini, or Cohere Embed v4 through Amazon Bedrock. It turns
  text into the vectors that search compares.

You can enter API keys in the web app's setup wizard, or set them in the environment.

### Local Server

Install Docker and start it. The shell installer (macOS and Linux) then installs the CLI, starts the
API, web app and SurrealDB in Docker, and opens the web app when it is ready:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

With Homebrew, install the CLI and start the same server yourself:

```bash
brew install hyperb1iss/tap/sibyl
sibyl up
```

Add `--no-browser` on a machine without a desktop. See [`sibyl local`](../cli/local.md) for the
other commands that manage this server.

When the setup wizard finishes, run `sibyl setup` to connect this machine. Without a URL it connects
the server the CLI already talks to, `http://localhost:3334` on a fresh install.

### Docker Self-Host

`sibyl docker` writes a compose file with pinned image versions, and generated secrets, under
`~/.sibyl/docker`. Your edits to that compose file stay in place across starts and upgrades.

```bash
sibyl docker init
sibyl docker up
sibyl docker logs
```

`sibyl docker init --with-worker` adds a separate worker for background jobs, with Valkey (a
Redis-compatible store) between it and the API.

To move to another release, name its tag:

```bash
sibyl docker upgrade --tag 1.6.0
```

With `--tag`, `upgrade` updates the generated `.env` and the pinned Sibyl image references in
`~/.sibyl/docker/docker-compose.yml`. See [`sibyl docker`](../cli/docker.md) for every command.

### Local Host Mode

The embedded daemon runs `sibyld` directly on your machine with a database in its own process. It
needs no Docker and has no web app. The installer sets it up and starts it:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh -s -- --daemon
```

Afterwards, control it with the CLI:

```bash
sibyl start     # run in the background
sibyl stop
sibyl serve     # run in this terminal instead, until you press Ctrl+C
sibyl doctor    # check the connection, sign-in, skill and hook
```

These commands need a CLI context that points at this machine. The installer creates one named
`local`; `sibyl init --local` creates it by hand. They also need the `sibyld` program, which the
installer adds in `--daemon` mode. Homebrew and `uv tool install sibyl-dev` install only the `sibyl`
client.

`sibyl service install` writes a user-service file for your operating system without starting it.
See [`sibyl service`](../cli/service.md).

### Monorepo Development

Running from source requires:

- **Python 3.13** and **Node.js 24**. [proto](https://moonrepo.dev/proto) installs the versions
  pinned in `.prototools`.
- **Docker or Podman**, for the local SurrealDB.

Clone the repository and run the setup script, which installs the toolchain and dependencies:

```bash
git clone https://github.com/hyperb1iss/sibyl.git
cd sibyl

./setup-dev.sh              # macOS / Linux
pwsh -File .\setup-dev.ps1  # Windows (PowerShell 7+)
```

Or do the same by hand:

```bash
curl -fsSL https://moonrepo.dev/install/proto.sh | bash
proto use
proto install moon
uv sync --all-groups
pnpm install

# Optional: put the repository's own CLIs on your PATH
moon run cli:install-dev
moon run api:install-dev
```

## Development Mode

Start the whole development stack from the repository:

```bash
moon run dev
```

This starts SurrealDB, the API on port 3334 with background jobs in the same process, and the web
app on port 3337.

### Individual Services

```bash
# SurrealDB only
moon run docker-up

# API server only
moon run dev-api

# Web app only
moon run dev-web

# Background worker (only when SIBYL_COORDINATION_BACKEND=redis)
moon run api:worker
```

To develop against Redis and a separate worker, start both data services:

```bash
docker compose --env-file /dev/null --profile redis up -d surrealdb redis
```

## Configuration

A development server needs only provider keys, and it also accepts those in the setup wizard:

```bash
export SIBYL_OPENAI_API_KEY=sk-...
export SIBYL_ANTHROPIC_API_KEY=...
```

These are the settings people change most often:

| Variable                     | Default                  | Description                                        |
| ---------------------------- | ------------------------ | -------------------------------------------------- |
| `SIBYL_OPENAI_API_KEY`       | -                        | OpenAI key, used by the default embedding provider |
| `SIBYL_ANTHROPIC_API_KEY`    | -                        | Anthropic key, for extraction and synthesis        |
| `SIBYL_GEMINI_API_KEY`       | -                        | Gemini key, for embeddings or the language model   |
| `SIBYL_JWT_SECRET`           | generated in development | Signs sessions; set it yourself in production      |
| `SIBYL_SURREAL_URL`          | -                        | Address of a SurrealDB server                      |
| `SIBYL_COORDINATION_BACKEND` | `auto`                   | `local` or `redis`, for jobs and locks             |
| `SIBYL_PUBLIC_URL`           | `http://localhost:3337`  | The address people use to reach the web app        |
| `SIBYL_EMBEDDING_MODEL`      | `text-embedding-3-small` | Embedding model                                    |
| `SIBYL_LOG_LEVEL`            | `INFO`                   | Logging level                                      |

[Environment Variables](../deployment/environment.md) lists every setting, including
[Amazon Bedrock](../deployment/environment.md#amazon-bedrock), which needs no API key. A running
server that already holds data needs care before its embedding model changes; see
[Changing the Embedding Model](../deployment/environment.md#changing-the-embedding-model).

## Verify Installation

```bash
sibyl --version
sibyl health
sibyl doctor
```

`sibyl doctor` prints one row per check. A `FAIL` row names what to fix; a `WARN` row needs no
action if you recognise the reason. Without the CLI, ask the server directly:

```bash
curl http://localhost:3334/api/health
```

Then open the web app at [http://localhost:3337](http://localhost:3337).

## Ports Reference

| Service   | Port |
| --------- | ---- |
| API + MCP | 3334 |
| Web app   | 3337 |
| SurrealDB | 8000 |

## Troubleshooting

### SurrealDB Connection Failed

```bash
# Is SurrealDB running?
docker ps | grep surreal

# Does it answer?
curl http://localhost:8000/health
```

### Provider Errors

If extraction or search reports a provider error, check the key in the web app's settings or in the
server's environment, and check that the provider account has credit.

### Local Graph Reset

Resetting deletes data and cannot be undone. If the graph on a disposable server is damaged, stop
Sibyl and remove its SurrealDB data directory, or remove one organization's namespace with
SurrealQL:

```surql
REMOVE NAMESPACE org_<uuid_hex>;
```

### Archive Restore Errors

Restore accepts only Sibyl's own archives (from `sibyld migrate export`, `merge`, or `consolidate`)
and API backups. Check the archive before restoring it:

```bash
sibyld migrate check <archive>
sibyld migrate import <archive> --source-type surreal-archive --target-mode surreal
```

See [Backup and Restore](../admin/backup-restore.md) for the full procedure.

## Next Steps

- [Quick Start](./quick-start.md): run your first memory loop
- [Run Sibyl for Yourself](./self-hosting.md): the full solo path, including backups and upgrades
- [`sibyl setup`](../cli/setup.md): connect a machine and its agents
- [MCP Setup](../users/mcp-setup.md): connect a client that only speaks MCP
