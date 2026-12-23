---
title: Quick Start
description: Go from nothing to a memory your coding agent finds again, in about ten minutes
---

# Quick Start

In about ten minutes, you connect your machine to Sibyl, save one memory, and see your coding agent
find it again. There are two ways to begin, and both lead to the same three steps:

- **Your team already has a Sibyl server:** [connect to it](#connect-to-your-team-s-server).
- **You have no server yet:** [start one on your machine](#start-a-server-on-your-machine).

## Connect to your team's server

Ask a teammate for the server's address and use it in place of `https://sibyl.example.com`:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

On Windows, or on Linux without [uv](https://docs.astral.sh/uv/), copy the line for your machine
from [Installation](./installation.md#install-the-command-line-tool).

Your browser opens so you can sign in and approve this machine. You do not need any model provider
keys, because the server has its own. If you have no account yet, see [Signing In](./signing-in.md).

You can also hand the whole step to your agent. Paste this sentence, or the one on the web app's
Connect card, which has your server's address filled in:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

When [the setup is complete](#what-setup-prints), go on with
[step 1](#step-1-link-your-code-to-a-project).

## Start a server on your machine

You need two things first:

- **[Docker](https://docs.docker.com/get-docker/), running.** To do without it, see
  [Without Docker](./installation.md#without-docker).
- **Two provider keys:** one from Anthropic, for the language model, and one from OpenAI or Gemini,
  for embeddings, which let Sibyl search by meaning. Sibyl sends them the text you save. The server
  can also use [other models](../deployment/environment.md#llm-configuration), or
  [Amazon Bedrock](../deployment/environment.md#amazon-bedrock) for both.

On macOS or Linux, this installs the command line tool, starts the server and opens the web app:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

On Windows, [install the command line tool](./installation.md#install-the-command-line-tool) and run
`sibyl up`.

Finish the setup page in the browser. It asks for the keys, unless the server already has them, and
creates your account, which owns this server. Then connect the command line tool and your agents:

```bash
sibyl setup
```

If you have used this tool with another server, name the new one:
`sibyl setup http://localhost:3334`.

## What setup prints

Every line has a check mark when the machine is ready:

```console
◈ Sibyl setup http://localhost:3334
  ✓ Server     sibyl 1.6.0
  ✓ Signed in  ada@example.com
  ✓ Context    local (created, active)
  ✓ Skill      installed for Claude Code, Codex, and other agents
  ✓ Hook       Claude Code SessionStart

  Try it: sibyl context "what's in flight" --all
```

If Claude Code or Codex already keeps memories on this machine, setup also offers to import them.
They stay private to you. The last line of a failed setup says what to do, and running the command
again does only what is missing. [Setup](../cli/setup.md) explains each step.

## Step 1: Link your code to a project

A project holds the memories and tasks of one body of work. Create one, and link your repository to
it, so that every `sibyl` command there uses it:

```bash
cd ~/code/my-app
sibyl project create --name "My App"
sibyl project link
```

`link` finds the project by the directory's name. If your team already has a project for this
repository, skip `create`. If the names differ, pass the ID that `sibyl project list` shows.

## Step 2: Save a memory and find it again

Save something that took effort to learn, with its cause and its fix:

```bash
sibyl remember "Refresh fails when the Redis key expires" \
  "The token service does not handle WRONGTYPE. Regenerate the token instead." \
  --kind error_pattern --wait-searchable
```

Saving normally finishes in the background. `--wait-searchable` waits until the memory can be found.
Then ask for it in other words, the way you would weeks later:

```console
$ sibyl context "login fails after the token refresh"
project=project_a1b2c3d4e5f6
error_pattern_3f2a91c48d07 error_pattern as_of=2026-11-02 | Refresh fails when the Redis key expires | The token service does not handle WRONGTYPE. Regenerate the token instead.
```

Each line has an ID, the kind of memory, its title and the start of its text. `sibyl show <id>`
prints the whole memory. Only you can read it, unless you or the project
[share it](./sharing-memory.md).

## Step 3: Check that your agent finds it

Start a new session of your coding agent in the same directory, and ask:

```text
Check Sibyl before you answer: why might login fail after a token refresh?
```

The agent runs `sibyl context` and answers from the memory you saved. If it answers without looking,
see [When an Agent Ignores Sibyl](./working-with-agents.md#when-an-agent-ignores-sibyl).

An agent that cannot run shell commands connects [over MCP](./mcp.md) instead.

## If something fails

| Message                             | What to do                                                                                            |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------- |
| "Docker daemon is not running"      | Start Docker, then run the installer again                                                            |
| "Sibyl did not come up."            | Read `sibyl docker logs`, then run `sibyl up` again                                                   |
| "unreachable:" after `Server`       | Open the server's address in a browser. For your own server, run `sibyl up`                           |
| "sign-in did not complete"          | Run `sibyl setup` again and approve the code in the browser within 10 minutes                         |
| "No project matches this directory" | Pass the project's ID: `sibyl project link <id>`                                                      |
| "No project for this directory"     | Run `sibyl project link` there, or read every project with `sibyl context "..." --all`                |
| "No matching memories."             | Check the linked project with `sibyl project links`; a memory saved a moment ago may not be ready yet |

For anything else, `sibyl doctor` checks the server, your sign-in and the agent setup, and says how
to fix what fails.

## Where to go next

- [Working with Agents](./working-with-agents.md): what to say, and what to expect
- [Capturing Knowledge](./capturing-knowledge.md): what is worth saving
- [Projects and Tasks](./projects-and-tasks.md): share one task list between people and agents
- [Installation](./installation.md): keep your server running, update it, or move to a team server
