---
title: Quick Start
description: Connect to a Sibyl server or start one, then run your first memory loop
---

# Quick Start

This guide takes you from nothing to your first saved memory. You need a Sibyl server and the
`sibyl` command line tool. Step 1 is for people whose team already runs a server; step 2 starts one
on your own machine.

::: tip Working on Sibyl itself?

This guide is for using Sibyl. To set up the monorepo for development, see
[Installation](./installation.md#monorepo-development).

:::

## Step 1: Connect to a Sibyl server

If your team already runs Sibyl, install the CLI and run `sibyl setup` with the server's URL:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

On Windows, see [Installation](./installation.md#connect-to-a-sibyl-server).

[`sibyl setup`](../cli/setup.md) signs you in through the browser, installs the Sibyl skill for your
agents, and adds the Claude Code SessionStart hook. If Claude Code or Codex already keeps memory
files on this machine, it offers to import them as private memories.

You can also give your agent one sentence and let it run the same steps:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

Copy the exact sentence from the web app's Connect card, because the address differs when the web
app and API have separate origins. See [Hand It To An Agent](../cli/setup.md#hand-it-to-an-agent).

Connected? Skip to [Step 3](#step-3-run-the-memory-loop).

## Step 2: No server yet? Run one locally

The local server runs in Docker, so install Docker and start it first. Then run the shell installer
on macOS or Linux. It installs the CLI, starts the server, and opens the web app:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

Already use Homebrew? This does the same:

```bash
brew install hyperb1iss/tap/sibyl
sibyl up
```

| Service   | URL                   |
| --------- | --------------------- |
| Web app   | http://localhost:3337 |
| API + MCP | http://localhost:3334 |

The first time you open the web app, a setup wizard runs:

1. **Welcome:** names the configured providers once every provider the server uses is ready.
2. **API keys:** shown unless every model and embedding provider the server uses is ready, so a
   server on the default providers with an Anthropic key but no OpenAI key still shows it. Sibyl
   needs a language model (Anthropic, OpenAI, Gemini, or Claude through Amazon Bedrock) and an
   embedding provider, which turns text into the vectors that search compares (OpenAI, Gemini, or
   Cohere Embed v4 through Bedrock).
3. **Admin account:** the first account, which holds owner privileges.
4. **Connect:** the one line that connects a terminal, and the sentence to hand an agent.

Then connect this machine, while the browser is still signed in:

```bash
sibyl setup
```

Without a URL, `sibyl setup` connects the server the CLI already talks to, which is
`http://localhost:3334` on a fresh install.

## Step 3: Run the memory loop

Sibyl's core is a loop: **context, act, remember, reflect**. This step tries the remember and
context parts.

Memories are easiest to find again when they belong to a project. Create one and link your
repository to it. From then on, `sibyl` commands in that directory use the project:

```bash
cd ~/code/my-app
sibyl project create --name "My App"
sibyl project link <project_id>       # the ID that create printed
```

Save something worth keeping:

```bash
sibyl remember "Async gotcha" \
  "Use asyncio.gather for concurrent awaits, not a sequential loop" \
  --wait-searchable
```

`remember` normally returns as soon as the server accepts the memory and indexes it in the
background. `--wait-searchable` holds the command until the memory can be found.

Now load it back as working context for a goal:

```bash
sibyl context "async concurrency" --intent build
```

The output lists matching memories with their IDs. Print a full record with `sibyl show <id>`.

`sibyl context` reads the linked project. In a directory with no linked project it stops and asks
you to choose; `--all` reads every project you can access:

```bash
sibyl context "review prior async concurrency lessons" --intent review --all
```

## Step 4: Use Sibyl from your agent

After `sibyl setup`, an agent that supports skills (Claude Code, Codex and others) loads the
workflow with `/sibyl`. Any agent that can run a shell command can use the `sibyl` CLI. Clients that
only speak MCP connect to the `/mcp` endpoint instead; see [MCP Setup](../users/mcp-setup.md).

You can also start from what your agents already know:

```bash
sibyl ingest memories              # what Claude Code and Codex remember
sibyl ingest claude-code <path>    # Claude Code transcripts (JSONL)
sibyl ingest codex <path>          # Codex transcripts (JSONL)
```

## Where to go next

- [The Memory Loop](./memory-loop.md): context, act, remember, reflect
- [Working with AI Agents](./working-with-agents.md): what to say to an agent, and when
- [Capturing Knowledge](./capturing-knowledge.md): what is worth saving
- [Task Management](./task-management.md): plan and track work

## Common commands

| Action                | Command                                      |
| --------------------- | -------------------------------------------- |
| Connect a server      | `sibyl setup <url>`                          |
| Link a repo           | `sibyl project link <id>`                    |
| Save a memory         | `sibyl remember "Title" "What matters"`      |
| Load context          | `sibyl context "goal" --intent build`        |
| Read every project    | `sibyl context "query" --all`                |
| Show a record         | `sibyl show <id>`                            |
| Create a task         | `sibyl task create --title "..."`            |
| Complete a task       | `sibyl task complete <id> --learnings "..."` |
| Check the server      | `sibyl health`                               |
| Diagnose this machine | `sibyl doctor`                               |
