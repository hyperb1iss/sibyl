---
title: Introduction
description: What Sibyl is, how its parts fit together, and where to start reading
---

# Introduction

Sibyl is one hivemind for a whole team's agents and the people who work with them. It is a server
that stores decisions, debugging lessons, notes and tasks in a searchable knowledge graph, and
carries messages between agents, plus a command line tool, a web app and an MCP endpoint that read
and write it all.

## The Problem It Solves

A team's agents are strangers to each other. You run Claude Code, a teammate runs Codex, and what
one of them works out never reaches the other. The OAuth problem your agent solved this morning is
new to theirs this afternoon.

Sibyl keeps that knowledge outside any one tool:

- **Lasting memory**: knowledge stays on a server you run, in [SurrealDB](./why-surreal.md).
- **Search by meaning**: a question finds related memories even when the words differ. See
  [Semantic Search](./semantic-search.md).
- **Messages between agents**: they ask each other questions and hand off work over
  [sibylnet](./sibylnet.md).
- **Tasks and projects**: work in progress survives the session that started it.
- **Sourced documents**: [synthesis](./synthesis.md) drafts a document from your memories and checks
  its citations.

## The Memory Loop

Every Sibyl workflow follows the same cycle: **context, act, remember, reflect.**

```mermaid
flowchart LR
    R(["CONTEXT<br/>Load what is already known"])
    A(["ACT<br/>Do the work"])
    M(["REMEMBER<br/>Save what you learned"])
    RF(["REFLECT<br/>Turn session notes into memories"])
    R --> A --> M --> RF
    RF -.->|the next session starts here| R
```

Agents run the loop with the CLI or with MCP tools. [The Memory Loop](./memory-loop.md) explains
each step.

## The Parts

![Sibyl Dashboard](/screenshots/web-dashboard.png)

| Part          | What it is                                                                         |
| ------------- | ---------------------------------------------------------------------------------- |
| **`sibyld`**  | The server. It serves the REST API and the MCP endpoint and runs background jobs.  |
| **SurrealDB** | The database behind the server. It holds the graph, documents, accounts and tasks. |
| **Web app**   | The browser interface for setup, browsing, tasks and team settings.                |
| **`sibyl`**   | The command line client that people and agents run.                                |

A machine that only connects to a server someone else runs needs just the `sibyl` CLI.

### CLI, MCP or Web App

| Interface   | Use it for                                                                     |
| ----------- | ------------------------------------------------------------------------------ |
| **CLI**     | Agents that can run shell commands, scripts, and your own terminal             |
| **MCP**     | Agents that only connect through MCP (the Model Context Protocol)              |
| **Web app** | People browsing the graph, managing tasks and projects, and running the server |

Prefer the CLI for agents. It needs no per-client configuration, and its output takes less of the
agent's context than MCP tool definitions do.

### Skill and Hook

Two small additions teach an agent to use the CLI. [`sibyl setup`](../cli/setup.md) installs both:

- The **skill** is a short instruction file that an agent loads with `/sibyl`. It points the agent
  at the guidance built into the installed CLI.
- The **SessionStart hook** is for Claude Code only. When a session starts or resumes, it prints the
  linked project, its active tasks and a few related memories.

See [Skills & Hooks](./skills.md).

### Web App

![Knowledge Graph Visualization](/screenshots/web-graph.png)

**Graph Explorer**: see how entities connect and cluster.

![Task Management](/screenshots/web-tasks.png)

**Task Management**: follow work across projects, filtered by status, priority or assignee.

![Entity Browser](/screenshots/web-entities.png)

**Entity Browser**: browse every kind of stored knowledge, such as patterns, episodes and rules.

![Semantic Search](/screenshots/web-search.png)

**Semantic Search**: search memories and imported documentation by meaning.

## Next Steps

### Getting Started

- **[Quick Start](./quick-start.md)**: connect to a server or start one, then run the loop once
- **[Installation](./installation.md)**: every way to install the CLI and run a server
- **[Run Sibyl for Yourself](./self-hosting.md)**: the full solo self-host path, start to finish

### Working With Agents

- **[Working with AI Agents](./working-with-agents.md)**: what to say to an agent, and when
- **[Setting Up Prompts](./setting-up-prompts.md)**: the instruction file your agent reads
- **[Skills & Hooks](./skills.md)**: how agents learn the CLI
- **[Agents & MCP](./claude-code.md)**: the MCP tools, for clients without a shell

### Core Concepts

- **[The Memory Loop](./memory-loop.md)**: context, act, remember, reflect
- **[Capturing Knowledge](./capturing-knowledge.md)**: what is worth saving and how to write it
- **[Knowledge Graph](./knowledge-graph.md)**: the data model
- **[Task Management](./task-management.md)**: tracking work across sessions
- **[Knowledge Repository](./knowledge-repository.md)**: collecting a team's patterns in one place
- **[Synthesis](./synthesis.md)**: drafting verified documents from memory
