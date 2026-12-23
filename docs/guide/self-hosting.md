---
title: Run Sibyl for Yourself
description: The solo self-host path - one command to a private memory graph on your own machine
---

# Run Sibyl for Yourself

You can run all of Sibyl on your own computer, for one person: the server, the database, and the web
UI. One command starts it, you create your own account, and your agents talk to it at `localhost`.
This page takes you from installing to daily use.

Your memories are stored on your machine. Sibyl does send text to the AI providers you configure, to
turn it into embeddings and to run a language model over it.

To run Sibyl for a team, read [Installing Sibyl](../admin/installing.md) instead.

## Step 1: Install and Start

Install [Docker](https://docs.docker.com/get-docker/) and start it. Then either use Homebrew:

```bash
brew install hyperb1iss/tap/sibyl
sibyl up
```

or the shell installer, which installs the CLI and starts Sibyl for you:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

On the first run, `sibyl up`:

- reads `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` from your environment, if they are set
- generates its own secrets
- writes its configuration to `~/.sibyl/local`
- opens the web UI at `http://localhost:3337`

Sibyl only listens on `127.0.0.1`, so other computers on your network cannot reach it.

::: tip No Docker?

Sibyl can also run as a plain process with a built-in database. That version has no web UI. See
[Local Host Mode](./installation.md#local-host-mode).

:::

## Step 2: Finish Setup in the Browser

The first time you open the web UI, a short wizard runs:

1. **Welcome.** Shows which AI providers are ready.
2. **API keys.** Appears if a provider that Sibyl needs has no key yet. Sibyl needs a language model
   and an embedding provider, and
   [Environment Variables](../deployment/environment.md#llm-configuration) lists the choices. Keys
   you enter here are stored encrypted in your local database.
3. **Your account.** The first account is the owner. After that, new people can only join by
   invitation, unless you turn on public signup.
4. **Connect.** Shows the command that connects a terminal, and a sentence to give your agent.

## Step 3: Connect This Machine

```bash
sibyl setup
```

This signs the CLI in through the browser, installs the Sibyl skill for Claude Code, Codex, and
other agents, and adds a Claude Code hook that loads context when a session starts. It also offers
to import the memory files that Claude Code and Codex already keep on your machine.

`sibyl setup` connects to the server your CLI is currently pointed at. If you have used the CLI with
another server, point it back at this one first:

```bash
sibyl init --local
sibyl setup
```

## Step 4: Connect Your Agent

An agent that can run shell commands needs nothing more. It uses the `sibyl` CLI, and the skill from
step 3 teaches it when to recall and when to save.

For an agent without skill support, print a prompt to paste into its instructions:

```bash
sibyl local setup --snippet
```

### Prefer MCP tools?

Use MCP for a client that cannot run shell commands. Create a key:

```bash
sibyl auth api-key create --name "my-agent" --scopes mcp
```

and add the server to the client's configuration:

```json
{
  "mcpServers": {
    "sibyl": {
      "type": "http",
      "url": "http://localhost:3334/mcp",
      "headers": {
        "Authorization": "Bearer sk_live_replace_me"
      }
    }
  }
}
```

[MCP Configuration](./mcp-configuration.md) has instructions for each client.

## Step 5: Run the Memory Loop

Create a project for your work and link a repository to it. Sibyl then knows which project you mean
whenever you run it in that directory:

```bash
cd ~/my-project
sibyl project create --name "My Project"
sibyl project link <project_id>
```

Save something worth keeping, then recall it:

```bash
sibyl remember "Run migrations before starting the worker" \
  "The worker caches the schema at startup, so it fails on new columns if it starts first." \
  --kind error_pattern

sibyl context "deploy a schema change"
```

[The Memory Loop](./memory-loop.md) explains the habit, and
[Capturing Knowledge](./capturing-knowledge.md) explains what is worth saving.

## Keeping It Running

```bash
sibyl up            # start, and open the web UI
sibyl down          # stop. Your data stays
sibyl local status  # is it running?
sibyl local logs    # follow the logs
sibyl local upgrade # move to newer server images
```

::: danger Commands that delete your data

`sibyl down --destroy` and `sibyl local reset` remove the database with everything in it.

:::

There are three ways to run a server on your own machine:

| Command                                             | What it is                              | Choose it for                             |
| --------------------------------------------------- | --------------------------------------- | ----------------------------------------- |
| [`sibyl up`](../cli/local.md)                       | Docker, configured for you              | Most people                               |
| [`sibyl docker`](../cli/docker.md)                  | Docker, with a compose file you control | Pinned versions, or a separate job worker |
| [`sibyl serve` or `sibyl start`](../cli/service.md) | One process, no Docker and no web UI    | A small, API-only server                  |

Run one at a time. They use the same ports.

[Backup and Restore](../admin/backup-restore.md) explains how to back up your data.

## Going Remote Later

To reach Sibyl from more than one computer, move it to a small server. The
[single-host Ansible guide](../deployment/ansible.md) sets one up with TLS, and it can stay on a
private network such as Tailscale. Then connect each computer with
`sibyl setup https://sibyl.example.com`.

## Next Steps

- [The Memory Loop](./memory-loop.md): context, act, remember, reflect
- [Working with Agents](./working-with-agents.md): what your agent does with Sibyl
- [Project Organization](./project-organization.md): projects and epics
