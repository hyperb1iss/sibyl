---
title: Task Management
description: Task lifecycle and workflow in Sibyl
---

# Task Management

A task in Sibyl is a work item with a status, a priority, and a place to record what you learned.
Because tasks live in the same graph as memories, `sibyl context` shows an agent the work in
progress next to the decisions behind it.

## Task Workflow

### Status States

| Status     | Meaning                                      |
| ---------- | -------------------------------------------- |
| `backlog`  | Might be done later                          |
| `todo`     | Agreed but not started. New tasks start here |
| `doing`    | Being worked on                              |
| `blocked`  | Waiting on something                         |
| `review`   | In code review                               |
| `done`     | Finished                                     |
| `archived` | Closed without being finished                |

### State Transitions

A typical task goes `todo`, `doing`, `review`, `done`. Sibyl does not enforce that order, except
that an archived task has to be put back first with `sibyl task update <id> --status todo`.

```bash
sibyl task start task_xyz                                  # to doing
sibyl task block task_xyz --reason "Waiting on API keys"   # to blocked
sibyl task unblock task_xyz                                # back to doing
sibyl task review task_xyz                                 # to review
sibyl task complete task_xyz --learnings "..."             # to done
sibyl task archive task_xyz --reason "No longer needed"    # to archived
```

## Creating Tasks

### Via CLI

```bash
# The minimum
sibyl task create --title "Implement OAuth" --project proj_abc

# With more detail
sibyl task create \
  --title "Add rate limiting" \
  --project proj_abc \
  --priority high \
  --description "Add rate limiting to API endpoints" \
  --tags backend,api \
  --depends-on task_oauth
```

Every new task needs a project. Leave out `--project` if the current directory is
[linked to one](#linking-directories). Run `sibyl project list` to see your projects.

### Via MCP

```python
add(
    title="Implement OAuth",
    content="Add OAuth2 login flow with Google and GitHub providers",
    entity_type="task",
    project="proj_abc",
    priority="high",
    technologies=["python", "fastapi"],
    assignees=["alice"],
)
```

## Priority Levels

| Priority   | When to Use                                           |
| ---------- | ----------------------------------------------------- |
| `critical` | Production bugs, security issues, blocking everything |
| `high`     | Important features, blocking other work               |
| `medium`   | Normal priority (default)                             |
| `low`      | Nice to have                                          |
| `someday`  | An idea to keep for later                             |

```bash
# Set it when creating
sibyl task create --title "..." --priority high

# Change it later
sibyl task update task_xyz --priority critical
```

## Task Complexity

Set a rough size with `--complexity`. The default is `medium`:

| Complexity | Time Estimate                    |
| ---------- | -------------------------------- |
| `trivial`  | < 30 minutes                     |
| `simple`   | 30m - 2 hours                    |
| `medium`   | 2 - 8 hours                      |
| `complex`  | 1 - 3 days                       |
| `epic`     | > 3 days (should be broken down) |

## Listing Tasks

### Basic Listing

```bash
# Tasks in the linked project, or in every project if there is no link
sibyl task list

# Filter by status (comma-separated)
sibyl task list --status todo,doing,blocked

# Filter by priority
sibyl task list --priority critical,high

# Filter by tags
sibyl task list --tags bug,urgent
```

The list shows 50 tasks unless you raise `--limit`, up to 200.

### Project and Epic Filtering

```bash
# Tasks in specific project
sibyl task list --project proj_abc

# Tasks in specific epic
sibyl task list --epic epic_xyz

# Tasks without an epic
sibyl task list --no-epic
```

### Semantic Search Within Tasks

```bash
# Search by meaning
sibyl task list -q "authentication"
```

Other filters combined with `-q` apply to the search results, so a narrow filter can leave you with
few matches. Look at the next page with `--page 2` if you expect more.

## Task Lifecycle Commands

### Starting Work

```bash
sibyl task start task_xyz

# With assignee
sibyl task start task_xyz --assignee alice
```

This:

- Sets the status to `doing`
- Records when work started
- Suggests a Git branch name, if the task does not have one
- Moves the task's epic to `in_progress` if it was still `planning`

### Blocking

```bash
sibyl task block task_xyz --reason "Waiting on API access from vendor"
```

The reason is required, and stays on the task's record after it is unblocked.

### Unblocking

```bash
sibyl task unblock task_xyz
```

Returns to `doing` status.

### Review

```bash
sibyl task review task_xyz --pr "https://github.com/org/repo/pull/123"
```

Sets the status to `review` and stores the pull request URL. Add `--commits` to record commit
hashes.

### Completing

```bash
sibyl task complete task_xyz --learnings "OAuth redirect URIs must match exactly"

# With hours spent
sibyl task complete task_xyz --hours 4.5 --learnings "..."

# With longer learnings from a file
sibyl task complete task_xyz --learnings-file ./learnings.md
```

Learnings are saved as a separate memory that later searches can find. If they describe repeatable
steps, Sibyl may save a procedure as well. See [Learning Capture](#learning-capture). Completing an
epic's last open task also completes the epic.

### Archiving

```bash
sibyl task archive task_xyz --reason "Superseded by new approach"
```

Use this for tasks nobody will finish. An archived task leaves the task list. To bring it back, run
`sibyl task update task_xyz --status todo`.

## Direct Updates

Change fields without going through a lifecycle command:

```bash
sibyl task update task_xyz --priority high
sibyl task update task_xyz --description "Updated task details..."
sibyl task update task_xyz --epic epic_oauth
```

`--tags` and `--tech` replace the existing values. `--status` works too, but prefer the lifecycle
commands, which also record reasons, pull requests, and learnings. See `sibyl task update --help`
for every field.

## Task Notes

Keep a dated log on a task as you work:

```bash
# A note from a person
sibyl task note task_xyz "Found the root cause of the bug"

# A note from an agent
sibyl task note task_xyz "Implemented fix" --assistant --author claude

# Read them back (20 by default)
sibyl task notes task_xyz
sibyl task notes task_xyz -n 10
```

## Dependencies

Record which tasks must finish first:

```bash
# When creating the task
sibyl task create --title "Deploy auth service" --depends-on task_oauth,task_jwt

# On an existing task
sibyl task update task_deploy --add-dep task_oauth
sibyl task update task_deploy --remove-dep task_oauth
```

Agents using MCP pass `depends_on=["task_oauth", "task_jwt"]` to `add`.

### Viewing Dependencies

```bash
sibyl explore dependencies task_xyz
```

The tasks it waits for are listed in the order they can be done.

## Project Context

### Linking Directories

Link your working directory to a project, and task commands you run there use it:

```bash
sibyl project link proj_abc
sibyl task list --status todo  # Only this project's tasks
```

A `--project` flag overrides the link, and `sibyl task list --all` lists tasks from every project.
[Project Organization](./project-organization.md#directory-linking) covers links in full.

## Auto-Tagging

Tasks created with the MCP `add` tool get extra tags worked out from:

- Keywords in the title and description
- The technologies and category you pass
- Tags already used in the same project

Tasks created with `sibyl task create` get only the tags you pass with `--tags`.

## Git Integration

A task can record the Git work behind it. Sibyl stores these values but does not contact Git or
GitHub:

| Field         | Set by                                    |
| ------------- | ----------------------------------------- |
| `branch_name` | `sibyl task start`, which suggests a name |
| `commit_shas` | `sibyl task review --commits`             |
| `pr_url`      | `sibyl task review --pr`                  |

## Learning Capture

Learnings are what the next person or agent gets from a finished task:

```bash
sibyl task complete task_xyz --learnings "OAuth tokens must be refreshed
before they expire. The 'exp' claim is in seconds."
```

### What Makes Good Learnings

**Bad:**

```
"Fixed the bug"
```

**Good:**

```
"JWT refresh fails when Redis TTL expires. Root cause: token service doesn't
handle WRONGTYPE error. Fix: Add try/except with token regeneration fallback."
```

### Learning Guidelines

Cover four things: what happened, why it happened, how you fixed it, and any edge cases to watch
for. [Capturing Knowledge](./capturing-knowledge.md) has more examples.

## MCP Task Operations

### Using `manage` Tool

```python
# Start task
manage("start_task", entity_id="task_xyz")

# Complete with learnings
manage("complete_task", entity_id="task_xyz", data={"learnings": "Key insight..."})

# Block task
manage("block_task", entity_id="task_xyz", data={"reason": "Waiting on API access"})

# Unblock
manage("unblock_task", entity_id="task_xyz")

# Submit for review
manage("submit_review", entity_id="task_xyz", data={"pr_url": "https://github.com/..."})

# Update fields
manage("update_task", entity_id="task_xyz", data={"priority": "high", "assignees": ["alice"]})
```

`update_task` cannot change a task's tags or epic. Use `sibyl task update` for those.

### Using `explore` Tool

```python
# List project tasks
explore(mode="list", types=["task"], project="proj_abc", status="todo")

# Task dependencies
explore(mode="dependencies", entity_id="task_xyz")
```

## Concurrency

Two people or agents can update the same task at once. The second update waits for the first to
finish, for up to 45 seconds, then gets a `409 Conflict` response and should be retried.

To avoid overwriting a change you have not seen, pass the revision you last read with
`--expected-revision`. If the task has changed since, the update is refused. `sibyl task update`
returns before that check runs, so read the task again to be sure.

## Best Practices

- **Start a task before significant work.** It gives your memories something to attach to and shows
  others what is in progress.
- **Keep tasks small enough to finish.** Split anything larger and group the parts under an
  [epic](./project-organization.md#epics).
- **Always record learnings.** "Fixed" helps nobody later.
- **Record dependencies** so it is clear what can start now.
- **Review blocked tasks regularly**, and make sure each one says what it is waiting for.

## Next Steps

- [The Memory Loop](./memory-loop.md): how tasks fit into daily work
- [Project Organization](./project-organization.md): projects, epics, and directory links
- [Capturing Knowledge](./capturing-knowledge.md): writing learnings that are easy to find
- [Claude Code Integration](./claude-code.md): how an agent works with tasks
