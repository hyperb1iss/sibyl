---
title: CLI Setup
description: Installing and authenticating the Sibyl CLI
---

# CLI Setup

The `sibyl` CLI is how people and agents use Sibyl from a terminal. This page connects a machine to
a server and creates API keys for clients that need one.

## Connect To Your Server

Install the CLI and run [`sibyl setup`](../cli/setup.md) with your server's URL. It creates the
context (a saved server address and sign-in), signs you in, and installs the skill and, if you use
Claude Code, a hook:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com

# Windows (PowerShell)
uv tool install --upgrade sibyl-dev; sibyl setup 'https://sibyl.example.com'
```

Keep `--upgrade` on the uv line: a plain `uv tool install` leaves an older CLI in place. When the
server needs a newer CLI, `sibyl setup` stops and prints the upgrade command. No uv yet? The shell
installer bootstraps it, then runs `sibyl setup`:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh -s -- --remote https://sibyl.example.com
```

To let your agent do all of this, give it one sentence:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

Copy the exact sentence from the web app's Connect card: `/agent` is served by the web app, so on a
deployment where the web app and API have separate origins the card points at `/api/setup/agent.md`
on the API instead. See [Hand It To An Agent](../cli/setup.md#hand-it-to-an-agent).

The sign-in opens the browser. On a team server behind corporate SSO, that browser flow uses the
same OIDC provider as the web app. You never enter provider API keys to connect; the server's
operator configures models once. To do the steps by hand, run `sibyl init --remote <url>` and then
`sibyl auth login`.

### A Local Server

A fresh Sibyl CLI defaults to `http://localhost:3334`, so if you run Sibyl locally with `sibyl up`,
`sibyl setup` with no URL connects it. `sibyl up` does not change your CLI's active context, so if
the CLI already points at another server, switch it first:

```bash
sibyl config context use local    # if you already have a context named local
sibyl init --local                # if you do not
sibyl setup
```

### Signing In By Hand

On a machine without a browser, print the address and open it on another device. The command waits
until you approve:

```bash
sibyl auth login --no-browser
```

After login, confirm the active context:

```bash
sibyl auth status
```

## Create An API Key

You only need a key for an MCP-only client or for automation; `sibyl setup` signs the CLI in without
one. Use API keys there, not copied browser cookies. In the web UI, open Settings, Security, API
Keys and create a key there; it gets the `mcp` scope. From the CLI:

```bash
sibyl auth api-key create --name "claude-code" --scopes mcp
```

The `mcp` scope on its own lets the key use every MCP tool, for reading and writing. A script that
uses the CLI needs two other [scopes](../cli/organizations.md#api-keys):

```bash
sibyl auth api-key create --name "ci" \
  --scopes api:read,api:write \
  --expires-days 90
```

The full key is shown once. Store it in your password manager or client secret store immediately.

## Daily Checks

```bash
sibyl context "current project context"
sibyl remember "Deployment gotcha" "The restore drill needs the export PVC mounted"
sibyl task list --status doing
```

Run these from a directory linked to a project, because `sibyl context` reads the linked project;
add `--all` to read every project you can access. See
[Quick Start](../guide/quick-start.md#step-3-run-the-memory-loop).

If a command says auth is required, run `sibyl auth login` again. If an API key fails, revoke it in
Settings and create a new one. `sibyl doctor` checks the connection, sign-in, skill and hook
together.
