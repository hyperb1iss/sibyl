---
title: What Sibyl Is
description: What Sibyl does, what it is made of, and what it needs, to help you decide on it
---

# What Sibyl Is

Sibyl is cross-agent memory: one knowledge graph, on a server you run, shared by every coding agent
you use. This page helps you decide whether to try it. If you already have, go to the
[Quick Start](./quick-start.md).

## What it does for you

Say you work on a shop called Storefront. On Monday, Claude Code spends an hour finding out why
sign-in fails after a token refresh, and saves the answer:

```bash
sibyl remember "Refresh fails when the Redis key expires" \
  "The token service does not handle WRONGTYPE. Regenerate the token instead." --kind error_pattern
```

On Thursday, Codex starts on a related bug, on another machine. It asks for what is known, in its
own words, and gets that answer:

```bash
sibyl context "login fails after the token refresh"
```

- **It works across tools.** Any agent that can run a shell command can use it, and [MCP](./mcp.md)
  covers the ones that cannot.
- **It keeps work next to memory.** One session starts a [task](./projects-and-tasks.md), another
  finishes it, and what they learned is saved with it.
- **It is private until you share.** A memory is yours alone, until you or your project's settings
  [share it](./sharing-memory.md) with a project or a team.
- **It lets agents talk.** Your agent can ask a teammate's agent a question, or hand over a task, on
  [sibylnet](./sibylnet.md).

You do little of this by hand. The agent looks things up before it works and saves what it learns, a
habit called [the memory loop](./memory-loop.md): context, act, remember, reflect.

## The parts

![The web app's home page: a lane for each project and conversation, with what happened in it](/screenshots/web-dashboard.png)

| Part                        | What it is                                                                             | Where it runs      |
| --------------------------- | -------------------------------------------------------------------------------------- | ------------------ |
| **`sibyl`**                 | The command line tool that you and your agents use                                     | On every machine   |
| **Skill and hook**          | Files that [teach an agent](./skills.md) to use the tool                               | On every machine   |
| **`sibyld`**                | The server: REST API, MCP endpoint and background jobs                                 | Once, for everyone |
| **SurrealDB**               | The [database](../deployment/storage.md) with the graph, documents, accounts and tasks | Next to the server |
| **[Web app](./web-app.md)** | Setup, browsing, tasks and team settings in the browser                                | Next to the server |

If someone else runs the server, all you install is the `sibyl` command line tool.

## What it needs

- **A server.** One command starts it on your own computer. For a team, it runs on
  [one host or on Kubernetes](../deployment/index.md).
- **A language model and an embedding model.** The model finds the people, tools and problems in
  what you save, and embeddings make search work by meaning. You bring the keys: Anthropic, OpenAI
  or Gemini for the first, OpenAI or Gemini for the second, or Amazon Bedrock for both.
- **Text you may send to those providers.** The database stays on your server, but the providers you
  choose receive what you save.

Sibyl is Apache-2.0 and free to run yourself, with every feature included.

## Start here

- [Quick Start](./quick-start.md): connect or start a server, and see an agent find a memory
- [Working with Agents](./working-with-agents.md): what to say to an agent, and what to expect
- [Knowledge Graph](./knowledge-graph.md): what Sibyl stores, and how it is linked
