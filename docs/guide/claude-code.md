---
title: Agents & MCP
description: Connect an AI agent to Sibyl over MCP and use the tools it exposes
---

# Agents & MCP

Sibyl is an MCP server. MCP (the Model Context Protocol) is an open standard that lets an AI agent
call tools on a server, so any MCP client can use Sibyl as lasting memory. This page lists the tools
and shows how an agent uses them through a session.

::: tip Most agents should use the CLI instead

An agent that can run shell commands, such as Claude Code or Codex, can use the `sibyl` CLI. It
needs no per-client configuration and takes less of the agent's context than MCP tools.
[`sibyl setup <url>`](../cli/setup.md) signs the CLI in and installs the [skill](./skills.md) that
teaches it. Use MCP when a client has no shell, or works better with structured tool calls. See
[Working with AI Agents](./working-with-agents.md).

:::

## Connecting an Agent

Point the client at the `/mcp` address of a running server. For a remote server, use its address in
place of `http://localhost:3334`:

```bash
# Claude Code: afterwards run /mcp in Claude Code and sign in
claude mcp add --transport http sibyl http://localhost:3334/mcp

# Codex
codex mcp add sibyl --url http://localhost:3334/mcp
```

The client then signs in through the browser, or sends an API key:

```bash
sibyl auth api-key create --name "my-agent" --scopes mcp
```

[MCP Setup](../users/mcp-setup.md) has the configuration for each client, including where the key
goes. [MCP Configuration](./mcp-configuration.md) covers the server side.

## The Tools

Sibyl exposes 13 MCP tools:

| Tool               | Purpose                                                                       |
| ------------------ | ----------------------------------------------------------------------------- |
| `context`          | Gather what is known about a goal into one result                             |
| `search`           | Search the graph and imported documentation by meaning                        |
| `remember`         | Save one memory, such as a decision, plan or claim                            |
| `reflect`          | Extract memories worth keeping from raw notes                                 |
| `add`              | Create any entity, including tasks, epics and patterns                        |
| `explore`          | List entities, or follow the links between them                               |
| `manage`           | Change state: task and epic workflow, crawling, corrections, project analysis |
| `expand_neighbors` | Fetch the entities around ones you already have                               |
| `fetch_slice`      | Read part of one memory, with a citation to the whole                         |
| `synthesis_plan`   | Plan a document from your memories                                            |
| `synthesis_draft`  | Draft and check that document, and optionally save it                         |
| `synthesis_verify` | Check a document's citations, freshness, redactions and gaps                  |
| `logs`             | Recent server logs (server administrators only)                               |

Two resources, `sibyl://health` and `sibyl://stats`, report the server's health and the graph's
size.

`context`, `remember` and `reflect` are three steps of the [memory loop](./memory-loop.md); the
fourth, act, is the work itself. `expand_neighbors` and `fetch_slice` are for an agent that wants to
steer its own retrieval; see [the traversal verbs](../api/mcp-traverse.md).

## Name a Project

Most tools need to know which project to work in. A call without one fails with an error:

| Tools                                                | What to pass                                                           |
| ---------------------------------------------------- | ---------------------------------------------------------------------- |
| `search`, `context`                                  | `project="proj_abc"`, or `all_projects=True` to read every one you can |
| `add`, `remember`, and `reflect` with `persist=True` | `project="proj_abc"`                                                   |
| `explore`                                            | Optional; `project` narrows a list                                     |

Find project IDs with `explore(mode="list", types=["project"])`. Create a project with
`sibyl project create --name "..."` or in the web app. The MCP `add` tool cannot create your first
one, because every `add` call must name an existing project.

Memories saved through MCP follow the project's default scope, which starts as private to you. See
[Project Default Scope](../users/sharing-memory.md#project-default-scope).

## The Agent Workflow

The steps are the same as in [the memory loop](./memory-loop.md): context, act, remember, reflect.

### Before Implementing

```python
# Everything relevant to the goal, from one project
context(goal="implement OAuth refresh", intent="build", project="proj_abc")

# The same, across every project you can read
context(goal="find prior art for OAuth refresh", all_projects=True)

# Or search for one kind of thing
search("error handling patterns", types=["pattern"], project="proj_abc")
```

### During Implementation

```python
# What is already in progress?
explore(mode="list", types=["task"], project="proj_abc", status="doing")

# Take a task and record progress on it
manage("start_task", entity_id="task_xyz")
manage("add_note", entity_id="task_xyz", data={"content": "OAuth callback works; refresh is next"})
```

### After Completing

```python
# Complete the task with what you learned
manage(
    "complete_task",
    entity_id="task_xyz",
    data={"learnings": "OAuth redirect URIs must match exactly, including the trailing slash"},
)

# Save knowledge that does not belong to a task
remember(
    title="OAuth redirect URIs must match exactly",
    content="Google rejects the callback when the trailing slash differs. Copy the "
    "registered URI into the config instead of building it.",
    kind="episode",
    project="proj_abc",
)

# Turn session notes into memories
reflect(content="Long session notes...", persist=True, project="proj_abc")
```

[Capturing Knowledge](./capturing-knowledge.md) explains what is worth saving and how to write it.

## Tool Reference

These are the arguments agents use most. The [API reference](../api/index.md) has a page for each
tool with every argument and the response.

### search

```python
search(
    query="OAuth implementation patterns",
    project="proj_abc",  # or all_projects=True, never both
    types=["pattern", "episode"],  # filter by entity type
    language="python",
    status="todo",  # filter tasks by status
    limit=10,
)
```

Search returns previews. Read a whole record with `fetch_slice(entity_id="...")`, or with
`sibyl show <id>` in a terminal.

### context

```python
context(
    goal="implement OAuth refresh",
    project="proj_abc",  # or all_projects=True
    intent="build",  # build, plan, ideate, research, debug, decide, learn, general
    layer="recall",  # wake (smallest), recall (default), deep_search (widest)
)
```

### remember

```python
remember(
    title="Chose SurrealDB for the runtime",
    content="One engine replaces three backends...",
    kind="decision",  # episode, decision, plan, idea, claim, artifact, procedure,
    # domain, session, pattern or rule
    project="proj_abc",
)
```

### reflect

```python
reflect(
    content="Long session notes to distill...",
    persist=True,  # save the results; without it, only show them
    persist_review=True,  # save them to the review queue for a person to check
    project="proj_abc",
)
```

### explore

```python
# List entities
explore(mode="list", types=["project"])
explore(mode="list", types=["task"], project="proj_abc", status="todo")

# Entities linked to this one
explore(mode="related", entity_id="pattern_abc")

# What a task depends on
explore(mode="dependencies", entity_id="task_xyz")

# Follow links for more than one step
explore(mode="traverse", entity_id="proj_abc", depth=2)
```

### add

```python
# A task
add(
    title="Implement OAuth",
    content="Add OAuth2 login flow",
    entity_type="task",
    project="proj_abc",
    priority="high",
)

# A pattern
add(
    title="Retry with backoff",
    content="When to use it, and the implementation...",
    entity_type="pattern",
    project="proj_abc",
    languages=["python"],
)
```

### manage

```python
# Task workflow
manage("start_task", entity_id="task_xyz")
manage("block_task", entity_id="task_xyz", data={"reason": "Waiting on the API"})
manage("submit_review", entity_id="task_xyz")
manage("complete_task", entity_id="task_xyz", data={"learnings": "..."})

# Import a documentation site
manage("crawl", data={"url": "https://docs.example.com", "depth": 3})

# Mark a memory as wrong or out of date
manage(
    "correct_memory",
    entity_id="<raw memory id>",
    data={"action": "stale", "reason": "Replaced in the new release"},
)
```

See [the `manage` reference](../api/mcp-manage.md) for every action.

### synthesis_plan / synthesis_draft / synthesis_verify

```python
# Outline a document from memories you can read
synthesis_plan(goal="How our auth system handles token refresh", project="proj_abc")

# Draft it and check it
synthesis_draft(goal="Release runbook", project="proj_abc")

# Check citations, freshness, redactions and gaps
synthesis_verify(goal="How our auth system handles token refresh", project="proj_abc")
```

See [Synthesis](./synthesis.md) for how the three stages fit together.

## Example Session

```python
# 1. Find the project and any work in progress
explore(mode="list", types=["project"])
explore(mode="list", types=["task"], project="proj_auth", status="doing")

# 2. Load context for the task
context(goal="finish the OAuth callback", project="proj_auth")

# 3. Do the work, then save what was not obvious
remember(
    title="OAuth state must be random",
    content="A predictable state parameter allows CSRF. Generate it with the secrets module.",
    kind="rule",
    project="proj_auth",
)

# 4. Close the task
manage(
    "complete_task",
    entity_id="task_oauth",
    data={"learnings": "OAuth state must be cryptographically random"},
)
```

## Troubleshooting

### Connection Failed

1. Check that the server answers: `curl http://localhost:3334/api/health`
2. Check the address in the client's MCP configuration; it ends in `/mcp`
3. Check firewall and proxy settings

### Authentication Errors

1. Check that the API key has the `mcp` scope and is not revoked or expired
2. Check that the client sends it as `Authorization: Bearer <key>`
3. "Organization context required" means the request carried no usable credential

### Project Errors

"Project is required" and similar messages mean the call named no project. See
[Name a Project](#name-a-project).

### No Results from Search

1. Check the project, or search with `all_projects=True`
2. Remove the `types` filter
3. Ask as someone with access: private memories are visible only to their owner

### Tools Not Available

Restart the client or reconnect the server from its MCP settings, then check that the configuration
is valid JSON.

## Next Steps

- [The Memory Loop](./memory-loop.md): the cycle agents follow
- [MCP Configuration](./mcp-configuration.md): the server side
- [Agent Collaboration](./agent-collaboration.md): several agents on one graph
