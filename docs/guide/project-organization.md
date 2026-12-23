---
title: Project Organization
description: Projects, epics, and directory linking
---

# Project Organization

A **project** holds related work. Inside it, an **epic** groups the **tasks** for one feature. Epics
are optional: a task can sit directly in the project. This page covers creating all three, and
linking a directory to a project so commands know which one you mean.

## Hierarchy Overview

```mermaid
flowchart TD
    O["Organization"]
    P["Project"]
    E1["Epic"]
    E2["Epic"]
    T1["Task"]
    T2["Task"]
    T3["Task"]
    T4["Task"]
    T0["Task · no epic"]
    O --> P
    P --> E1 & E2 & T0
    E1 --> T1 & T2 & T3
    E2 --> T4
```

## Projects

### What is a Project?

A project is a container for related work: a system, a product, or a large initiative. Memories can
belong to a project too, so people and agents working on it can share what they learn.

### Creating Projects

```bash
sibyl project create --name "Auth System" --description "Authentication and authorization"

# With more details
sibyl project create \
  --name "E-commerce API" \
  --description "Backend services for e-commerce platform" \
  --repo "https://github.com/org/ecommerce-api"
```

### Project Status

| Status      | Description        |
| ----------- | ------------------ |
| `planning`  | Not started yet    |
| `active`    | In progress        |
| `on_hold`   | Paused             |
| `completed` | Finished           |
| `archived`  | Kept for reference |

New projects start as `active`. The web UI can archive and restore a project; to set any other
status, use the [REST API](../api/rest-entities.md).

### Listing Projects

```bash
# List all projects
sibyl project list

# JSON for scripting
sibyl project list --json
```

### Project Details

```bash
sibyl show proj_abc123
```

This prints the project's status, description, task counts, epics, and default write scope.

### Where Captures Land

A memory captured in a project is private to you unless you say otherwise. A project owner or
maintainer, or an organization admin, can share a project so that captures naming no scope go to
everyone who can read it:

```bash
sibyl project update proj_abc123 --default-scope project
```

You can still pass `--scope private` on a single `sibyl remember`. The web UI has the same setting
under **Memory sharing** on the project page. See
[Sharing Memory](../users/sharing-memory.md#project-default-scope).

## Epics

### What is an Epic?

An epic groups related tasks within a project, usually one feature or deliverable.

### Creating Epics

```bash
sibyl epic create --title "OAuth Integration" --project proj_abc

# With details
sibyl epic create \
  --title "OAuth Integration" \
  --description "Add OAuth2 login with Google and GitHub" \
  --project proj_abc \
  --priority high
```

### Epic Status

| Status        | Description          |
| ------------- | -------------------- |
| `planning`    | Scoping, not started |
| `in_progress` | Work has started     |
| `blocked`     | Waiting on something |
| `completed`   | All work done        |
| `archived`    | Kept for reference   |

New epics start as `planning`. Starting one of an epic's tasks moves it to `in_progress`, and
finishing or archiving its last open task completes it.

### Listing Epics

```bash
# List epics in a project
sibyl epic list --project proj_abc

# Filter by status
sibyl epic list --project proj_abc --status in_progress
```

## Directory Linking

### Why Link Directories?

Link a directory to a project, and commands you run there use that project without being told:

```bash
# Without a link, name the project every time
sibyl task list --project proj_abc

# With a link
cd ~/projects/auth-system
sibyl project link proj_abc
sibyl task list  # Shows only this project's tasks
```

### Linking a Directory

```bash
# Find the project's ID
sibyl project list

# Link the current directory
sibyl project link proj_abc123

# Link another directory
sibyl project link proj_abc123 --path ~/projects/auth-system
```

The link also covers everything below that directory. Inside a Git worktree, the link is stored on
the main repository, so every worktree of that repository shares it. Pass `--this-worktree` to link
only the one you are in.

### Checking Current Context

```bash
sibyl project links
```

This lists every linked directory with its project, and marks the one that applies where you are.

### Unlinking

```bash
sibyl project unlink
```

To point a directory at a different project, link it again. To clean up links to directories that no
longer exist, preview with `sibyl project links --prune`, then add `--apply`.

### Context Priority

Task and epic commands pick a project in this order:

1. The `--project` flag
2. The linked directory
3. Neither: `list` shows every project you can read, and `create` stops with an error

Commands that read memory, such as `sibyl context`, look in one more place. After the flag and the
linked directory, they use the `default_project` of the active
[CLI context](../cli/setup.md#contexts). If there is none, they stop and ask you to name a project
or pass `--all`.

### Bypassing Context

```bash
# List tasks from every project
sibyl task list --all

# Use another project for one command
sibyl task list --project proj_xyz
```

## Task Organization

### Tasks Within Projects

Every new task needs a project, from the flag or from the linked directory:

```bash
sibyl task create --title "Add login page" --project proj_abc
```

### Tasks Within Epics

Tasks can optionally belong to an epic:

```bash
# Create a task in an epic
sibyl task create --title "OAuth callback handler" --project proj_abc --epic epic_oauth

# Move an existing task into an epic
sibyl task update task_xyz --epic epic_oauth
```

The MCP tools cannot put a task in an epic. Use the CLI, the web UI, or the REST API.

### Finding Orphaned Tasks

Tasks without an epic might be unplanned work:

```bash
# Find tasks without epics
sibyl task list --no-epic
```

## Workflow Patterns

### Project-First Pattern

Link the directory once, then work without naming the project:

```bash
# 1. List projects
sibyl project list

# 2. Link to relevant project
sibyl project link proj_abc

# 3. Now work within project context
sibyl task list --status todo
sibyl task start task_xyz
```

### Epic-Based Planning

Use an epic to track a feature from plan to finish:

```bash
# 1. Create an epic for the feature
sibyl epic create --title "OAuth Integration" --project proj_abc

# 2. Add tasks to it
sibyl task create --title "..." --project proj_abc --epic epic_oauth

# 3. Check progress
sibyl show epic_oauth
```

### Feature Area Pattern

Use the `feature` field for lightweight grouping without epics:

```bash
# Create tasks with feature area
sibyl task create --title "..." --project proj_abc --feature backend
sibyl task create --title "..." --project proj_abc --feature frontend

# Filter by feature
sibyl task list --feature backend
```

## MCP Operations

### Explore Projects

```python
# List all projects
explore(mode="list", types=["project"])

# See what is connected to a project
explore(mode="related", entity_id="proj_abc")
```

### Create with Hierarchy

```python
# Create project
add(
    title="Auth System",
    content="Authentication and authorization",
    entity_type="project",
    repository_url="https://github.com/...",
)

# Create epic in project
add(
    title="OAuth Integration",
    content="Add OAuth2 providers",
    entity_type="epic",
    project="proj_abc",
)

# Create a task in the project
add(
    title="OAuth callback handler",
    content="Handle OAuth callbacks",
    entity_type="task",
    project="proj_abc",
)
```

## Progress Tracking

```bash
sibyl show proj_abc                   # tasks in each status
sibyl epic list --project proj_abc    # each epic and its progress
```

## Graph Relationships

The hierarchy is stored as relationships in the [knowledge graph](./knowledge-graph.md):

```mermaid
flowchart LR
    T["Task"] -->|BELONGS_TO| E["Epic"]
    T -->|BELONGS_TO| P["Project"]
    E -->|BELONGS_TO| P
```

To find the tasks in an epic:

```bash
sibyl task list --epic epic_oauth

# Or follow the relationships
sibyl explore related epic_oauth --rel BELONGS_TO
```

## Best Practices

### 1. One Project Per Repository

Matching projects to repositories makes directory links obvious:

```bash
sibyl project create --name "Auth API" --repo "https://github.com/org/auth-api"
```

### 2. Meaningful Epic Names

Name an epic after what it delivers, such as "OAuth Integration" or "Admin Dashboard". A name like
"Sprint 5" tells a later reader nothing about the work.

### 3. Link Your Directories

Link each project you work on once:

```bash
# Auth API project
cd ~/projects/auth-api
sibyl project link proj_auth

# E-commerce project
cd ~/projects/ecommerce
sibyl project link proj_ecom
```

### 4. Archive What You Won't Do

Complete finished tasks so their learnings are kept, and archive the ones you have dropped:

```bash
sibyl task archive task_old --reason "Superseded by the new login flow"
sibyl epic update epic_old --status archived
```

An archived task leaves the task list. To bring it back, run
`sibyl task update task_old --status todo`.

## Configuration File

Project links are stored in `~/.sibyl/config.toml`, next to the CLI's server and context settings:

```toml
[paths]
"/home/user/auth-api" = "proj_abc123"
"/home/user/ecommerce" = "proj_xyz789"
```

The commands above keep this file up to date, so you rarely need to edit it.

## Next Steps

- [Task Management](./task-management.md): the task lifecycle
- [Capturing Knowledge](./capturing-knowledge.md): recording what you learn
- [Claude Code Integration](./claude-code.md): working with an AI agent
