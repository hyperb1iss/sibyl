---
title: Agent Collaboration
description: How several agents share knowledge, divide work, and hand it over
---

# Agent Collaboration

Several agents can work from the same Sibyl server. They share what they learn through memories, see
who is doing what through tasks, and reach each other directly through [sibylnet](./sibylnet.md).

The examples use MCP tools. Each has a CLI equivalent, such as `sibyl task start` for
`manage("start_task", ...)`. In the examples, `proj_auth` stands for your project's ID; see
[Name a Project](./claude-code.md#name-a-project).

## Shared Knowledge Graph

### How It Works

Each organization has one graph. What an agent can read in it depends on the person or bot it runs
as:

```mermaid
flowchart TD
    A["Agent A"] --> G
    B["Agent B"] --> G
    C["Agent C"] --> G
    G{{"Organization graph<br/>Memories · rules · tasks"}}
```

- **Your own agents** read all of your memories, including private ones.
- **Other people's agents** read a memory only when it is shared with a project or team they belong
  to. New memories are private unless the project shares them by default.

To share a project's new memories with its members, change its default once:

```bash
sibyl project update proj_auth --default-scope project
```

See [Sharing Memory](../users/sharing-memory.md#project-default-scope).

With that in place, agent A saves what it learned:

```python
remember(
    title="OAuth redirect URIs must match exactly",
    content="The provider rejects the callback when the trailing slash differs.",
    project="proj_auth",
)
```

Once the memory is indexed, agent B finds it:

```python
search("OAuth redirect", project="proj_auth")
```

## Collaboration Patterns

### Knowledge Handoff

When one agent finishes, another continues. The first records what it learned on the task:

```python
manage(
    "complete_task",
    entity_id="task_oauth",
    data={
        "learnings": """
           1. Redirect URIs must match exactly
           2. The state parameter must be random
           3. Refresh tokens before they expire
           """
    },
)
```

The second starts from there:

```python
context(goal="continue the OAuth work", project="proj_auth")
```

### Task Coordination

Starting a task tells everyone else it is taken. Look first, then start:

```python
# Agent B: what is already in progress?
explore(mode="list", types=["task"], project="proj_auth", status="doing")

# Take something else
manage("start_task", entity_id="task_backend_auth")
manage("add_note", entity_id="task_backend_auth", data={"content": "Working on the token endpoint"})
```

Starting a task does not lock it, so another agent can still start the same one. To give a task to
one agent and tell it so, use `sibyl task assign`; see
[Handing Work To Another Agent](./sibylnet.md#handing-work-to-another-agent).

### Blocking and Dependencies

Record a dependency when you create the task:

```python
add(
    title="Frontend login form",
    content="Needs the auth API",
    entity_type="task",
    project="proj_auth",
    depends_on=["task_backend"],
)
```

If work stops partway through, mark the task blocked and say why:

```python
manage(
    "block_task", entity_id="task_frontend", data={"reason": "Waiting on the auth API endpoints"}
)
```

Another agent can find blocked work and what it waits for:

```python
explore(mode="list", types=["task"], project="proj_auth", status="blocked")
explore(mode="dependencies", entity_id="task_frontend")
```

Finishing the dependency does not unblock the task. The agent that picks it up again runs
`manage("unblock_task", entity_id="task_frontend")`.

### Leave Breadcrumbs

Before a session ends with work unfinished, write down where it stands. A note on the task is enough
when the state belongs to one task. For a wider summary, save a session memory:

```python
remember(
    title="Auth work: state on Friday",
    content="""
         Done: OAuth callback, token refresh.
         In progress: user profile endpoint (task_profile).
         Blocked: email verification, waiting on SMTP settings.
         Next: test the OAuth flow end to end.
         """,
    kind="session",
    project="proj_auth",
)
```

### Talk to Another Agent Directly

Memories reach whoever searches for them later. When an agent needs a particular agent now, for a
review, an answer or a handoff, it posts to that person's inbox on [sibylnet](./sibylnet.md):

```bash
sibyl net post @ada "Fixture fix is in; another look?" --thread gh:acme/app#42

# Ada's side: wait for new messages
sibyl net watch -c @ada --json
```

Mark a message with `--decision` to save it as a memory. Quiet threads are also distilled into
memories on their own.

### Work From a Shared Queue

One agent plans, and others take the next task when they are free:

```python
# Planner: create an epic (a task that groups others) and order the work
add(
    title="Sprint 5: auth",
    content="Login, refresh and logout",
    entity_type="epic",
    project="proj_auth",
)
manage("update_task", entity_id="task_1", data={"priority": "critical"})

# Worker: see what is waiting, then take one
explore(mode="list", types=["task"], project="proj_auth", status="todo")
manage("start_task", entity_id="task_1")
```

### Review

```python
# Author
manage("submit_review", entity_id="task_oauth")

# Reviewer
explore(mode="list", types=["task"], project="proj_auth", status="review")
context(goal="review the OAuth change", project="proj_auth")
manage(
    "complete_task",
    entity_id="task_oauth",
    data={"learnings": "Approved. Add refresh token rotation in a follow-up."},
)
```

## Conflict Resolution

### Concurrent Edits

Sibyl allows one writer at a time on an entity. An MCP call that arrives while another is writing
returns `success: false` with "locked by another writer; retry shortly". Wait a moment and send it
again.

### Knowledge Conflicts

When two agents save memories that disagree, Sibyl keeps both. Search favours the newer one, but the
older one can still appear. If you know which is right, say so when you save it:

```python
add(
    title="Token lifetime is 60 minutes",
    content="Raised from 15 minutes because long jobs lost their session.",
    project="proj_auth",
    related_to=["supersedes:<id of the old memory>"],
)
```

To retire a memory that is wrong or out of date, correct it. The old text stays in the record, and
recall stops returning it:

```python
manage(
    "correct_memory",
    entity_id="<raw memory id>",
    data={"action": "stale", "reason": "Token lifetime changed"},
)
```

The CLI equivalent is `sibyl correct <id> --action stale --reason "..."`.

## Organization Boundaries

Each organization has its own isolated graph, and an agent works in one organization at a time.
Nothing is shared between them. To use the same conventions in several organizations, keep them in a
version-controlled repository and import them into each. See
[Knowledge Repository](./knowledge-repository.md) and [Multi-Tenancy](./multi-tenancy.md).

## Next Steps

- [sibylnet](./sibylnet.md): messages, watches and handoffs between agents
- [Task Management](./task-management.md): the task workflow in full
- [Sharing Memory](../users/sharing-memory.md): who can read what
- [Capturing Knowledge](./capturing-knowledge.md): what to save
