# MCP Tool: manage

Changes things that already exist: moves tasks and epics through their workflow, corrects memories,
crawls documentation, and answers planning questions about a project.

## Overview

| Category                                  | Actions                                                                                                                 |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| [Tasks](#task-workflow-actions)           | `start_task`, `block_task`, `unblock_task`, `submit_review`, `complete_task`, `archive_task`, `update_task`, `add_note` |
| [Epics](#epic-workflow-actions)           | `start_epic`, `complete_epic`, `archive_epic`, `update_epic`                                                            |
| [Memory corrections](#memory-corrections) | `correct_memory`                                                                                                        |
| [Documentation](#source-operations)       | `crawl`, `sync`, `refresh`, `link_graph`, `link_graph_status`                                                           |
| [Analysis](#analysis-actions)             | `estimate`, `prioritize`, `detect_cycles`, `suggest`                                                                    |

To create a task or an epic, use [`add`](./mcp-add.md).

## Input Schema

```typescript
interface ManageInput {
  action: string;
  entity_id?: string; // What to act on. Most actions need it
  data?: Record<string, any>; // Depends on the action
}
```

Every action that changes something also accepts these in `data`:

- `idempotency_key`: up to 255 characters. Send the same key when you retry, and the change happens
  once.
- `expected_revision`: the revision you last read. If the record has changed since, the call is
  refused. Works for tasks, epics, notes, and memory corrections.

## Response Schema

```typescript
interface ManageResponse {
  success: boolean;
  action: string;
  entity_id?: string;
  message: string;
  data: Record<string, any>;
  timestamp?: string; // Missing on task moves, epic moves, and corrections
  policy_reason?: string;
}
```

Changes also return `data.mutation_receipt`, which records what was written and at which revision.

Task and epic actions return `data.deprecation`, which names the REST route that does the same
thing. The actions work, and the note does not affect the result. New integrations that can call
REST should use [the REST routes](./rest-tasks.md).

## Task Status Rules

A task can move from any status to any other, with one exception: `archived` is final.

```
backlog, todo, doing, blocked, review, done, archived
```

Moving out of `archived` fails with `Invalid transition: archived -> doing.`

When a task starts while its epic is still in `planning`, the epic starts too.

## Task Workflow Actions

These need `project_contributor` on the task's project.

### start_task

Sets the status to `doing` and suggests a branch name.

```json
{
  "name": "manage",
  "arguments": {
    "action": "start_task",
    "entity_id": "task_abc123",
    "data": { "assignee": "alice" }
  }
}
```

**Response:**

```json
{
  "success": true,
  "action": "start_task",
  "entity_id": "task_abc123",
  "message": "Task started",
  "data": {
    "status": "doing",
    "branch_name": "task/task_abc-implement-oauth"
  }
}
```

Name an `assignee`. Without one, `system` is added to the task's assignees.

### block_task

Sets the status to `blocked`. `data.reason` says why.

```json
{
  "name": "manage",
  "arguments": {
    "action": "block_task",
    "entity_id": "task_abc123",
    "data": { "reason": "Waiting on API credentials from the vendor" }
  }
}
```

### unblock_task

Sets the status back to `doing`. It takes no data.

### submit_review

Sets the status to `review`.

```json
{
  "name": "manage",
  "arguments": {
    "action": "submit_review",
    "entity_id": "task_abc123",
    "data": {
      "pr_url": "https://github.com/org/repo/pull/42",
      "commit_shas": ["abc123", "def456"]
    }
  }
}
```

### complete_task

Sets the status to `done`.

```json
{
  "name": "manage",
  "arguments": {
    "action": "complete_task",
    "entity_id": "task_abc123",
    "data": {
      "learnings": "The OAuth state parameter must be cryptographically random. Used secrets.token_urlsafe(32).",
      "actual_hours": 4.5,
      "cited_ids": ["pattern_oauth"]
    }
  }
}
```

- `learnings`: what you found out. Sibyl saves it on the task and queues two memories from it, an
  `episode` and a `procedure`, so later work can find it.
- `cited_ids`: memories that helped. Sibyl uses this when it ranks memories later.

**Response:**

```json
{
  "success": true,
  "action": "complete_task",
  "entity_id": "task_abc123",
  "message": "Task completed with learnings captured",
  "data": {
    "status": "done",
    "learnings": "The OAuth state parameter must be cryptographically random...",
    "learning_episode_job_id": "job_1",
    "learning_procedure_job_id": "job_2"
  }
}
```

### archive_task

Sets the status to `archived`, which takes the task out of the task list. `data.reason` is optional.

### update_task

Changes fields directly.

```json
{
  "name": "manage",
  "arguments": {
    "action": "update_task",
    "entity_id": "task_abc123",
    "data": {
      "priority": "high",
      "assignees": ["alice", "bob"],
      "estimated_hours": 8
    }
  }
}
```

**Allowed fields:**

```
title, description, status, priority, complexity, feature, sprint,
assignees, due_date, estimated_hours, actual_hours, domain,
technologies, branch_name, pr_url, task_order
```

The call waits for the write. Set `data.sync` to `false` to queue it and return at once with a
`job_id`.

To move a task to another epic, use [`PATCH /api/tasks/{task_id}`](./rest-tasks.md#update-task).

### add_note

```json
{
  "name": "manage",
  "arguments": {
    "action": "add_note",
    "entity_id": "task_abc123",
    "data": {
      "content": "Discussed with the team. We will use PKCE.",
      "author_type": "agent",
      "author_name": "claude"
    }
  }
}
```

`author_type` is `user` (default) or `agent`.

**Response:**

```json
{
  "success": true,
  "action": "add_note",
  "entity_id": "note_xyz789",
  "message": "Note added to task",
  "data": {
    "note_id": "note_xyz789",
    "task_id": "task_abc123",
    "author_type": "agent",
    "author_name": "claude",
    "created_at": "2026-12-30T10:30:00Z"
  }
}
```

## Epic Workflow Actions

| Action          | Result                   | `data`                 |
| --------------- | ------------------------ | ---------------------- |
| `start_epic`    | Status `in_progress`     | -                      |
| `complete_epic` | Status `completed`       | `learnings` (optional) |
| `archive_epic`  | Status `archived`        | `reason` (optional)    |
| `update_epic`   | Changes the fields given | See below              |

```json
{
  "name": "manage",
  "arguments": {
    "action": "update_epic",
    "entity_id": "epic_abc123",
    "data": {
      "priority": "critical",
      "target_date": "2027-03-01"
    }
  }
}
```

**Allowed fields for `update_epic`:**

```
title, description, status, priority, start_date, target_date,
assignees, tags, learnings
```

## Memory Corrections

### correct_memory

Marks a memory wrong or out of date, replaces it, hides it, or brings it back. `entity_id` is the
**raw memory** ID, which `remember` returns as `raw_memory_id`.

```json
{
  "name": "manage",
  "arguments": {
    "action": "correct_memory",
    "entity_id": "5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11",
    "data": {
      "action": "stale",
      "reason": "We moved to PKCE in December"
    }
  }
}
```

`data.reason` is required. `data.action` is one of:

| `data.action`    | Effect                                                                                       |
| ---------------- | -------------------------------------------------------------------------------------------- |
| `stale`          | It was true once and is not any more                                                         |
| `wrong`          | It was never right                                                                           |
| `superseded`     | Another memory replaces it. Name that one in `replacement_source_id`                         |
| `duplicate`      | It repeats another memory. Name that one in `duplicate_of_source_id`                         |
| `revise`         | Replaces the text with `revised_content`                                                     |
| `hide`           | Keeps it out of searches                                                                     |
| `mark_sensitive` | Flags it as sensitive                                                                        |
| `restore`        | Brings back a memory that an earlier correction retired                                      |
| `redact`         | Hides the text from everyone. The server keeps it, and `restore` brings it back              |
| `delete`         | Takes it out of recall and hides the text. The server keeps it, and `restore` brings it back |

You can correct your own private memories. For project memory you need `project_contributor`, and
`project_maintainer` to correct one that someone else saved.

A refused correction returns `applied: false` in `data`, with the reason. To see the effect before
you apply it, use the REST [preview endpoint](./rest-memory.md#correct-a-memory).

## Source Operations

A source is a documentation site that Sibyl crawls, so that search can quote it. See
[Sources](../guide/sources.md).

### crawl

```json
{
  "name": "manage",
  "arguments": {
    "action": "crawl",
    "data": {
      "url": "https://docs.example.com",
      "depth": 3,
      "patterns": ["/api/*"],
      "max_pages": 200
    }
  }
}
```

| `data`                | Default  | Description                                           |
| --------------------- | -------- | ----------------------------------------------------- |
| `url`                 | Required | Where to start                                        |
| `depth`               | 2        | Links to follow from there, 1 to 5                    |
| `max_pages`           | 50       | Up to 500                                             |
| `patterns`            | -        | Crawl only pages whose path matches, such as `/api/*` |
| `generate_embeddings` | true     | Make the pages searchable by meaning                  |

::: warning Give one pattern

A page must match every pattern in the list, so `["/api/*", "/guides/*"]` matches nothing beyond the
first page. The `exclude` option has no effect on websites.

:::

If the URL is already a source, this crawls it again. It keeps the patterns from the first time.

**Response:**

```json
{
  "success": true,
  "action": "crawl",
  "entity_id": "source_abc123",
  "message": "Crawl queued for https://docs.example.com",
  "data": {
    "source_id": "source_abc123",
    "url": "https://docs.example.com",
    "depth": 3,
    "status": "queued",
    "job_id": "job_abc123"
  }
}
```

### sync

Recounts a source's stored pages and corrects its status. It does not visit the website again. To do
that, call `crawl` with the same `url`. `entity_id` is the source ID.

### refresh

Runs `sync` for every source.

### link_graph

Finds the entities that crawled pages mention and links them. `entity_id` is a source ID. Leave it
out to process every source.

```json
{
  "name": "manage",
  "arguments": {
    "action": "link_graph",
    "entity_id": "source_abc123",
    "data": { "max_chunks": 500 }
  }
}
```

| `data`                | Default | Description                                            |
| --------------------- | ------- | ------------------------------------------------------ |
| `max_chunks`          | 1000    | Passages to process in this call                       |
| `create_new_entities` | false   | Create entities for things the graph does not have yet |

**Response:**

```json
{
  "success": true,
  "action": "link_graph",
  "entity_id": "source_abc123",
  "message": "Linked 42 entities from 150 chunks",
  "data": {
    "chunks_processed": 150,
    "entities_extracted": 58,
    "entities_linked": 42,
    "new_entities_created": 0,
    "errors": 0
  }
}
```

### link_graph_status

Says how many passages are still waiting. It takes no ID and no data.

```json
{
  "success": true,
  "action": "link_graph_status",
  "message": "350 chunks pending linking",
  "data": {
    "total_chunks": 1200,
    "chunks_with_entities": 850,
    "chunks_pending": 350,
    "sources": [
      { "name": "next-docs", "pending": 200 },
      { "name": "react-docs", "pending": 150 }
    ]
  }
}
```

## Analysis Actions

These read and change nothing.

### estimate

Estimates a task's hours from similar finished tasks that recorded `actual_hours`. `entity_id` is
the task.

```json
{
  "success": true,
  "action": "estimate",
  "entity_id": "task_abc123",
  "message": "Estimated 6 hours",
  "data": {
    "estimated_hours": 6,
    "confidence": 0.75,
    "based_on_tasks": 1,
    "similar_tasks": [
      {
        "task_id": "task_xyz",
        "title": "Add Google sign-in",
        "similarity_score": 0.82,
        "actual_hours": 6
      }
    ],
    "reason": "Estimated from 1 similar task(s)"
  }
}
```

With nothing to compare, the message is `Estimated unknown hours`.

### prioritize

Lists a project's tasks by priority, then by `task_order`. It includes tasks in every status, so
filter by `status` yourself. `entity_id` is the project.

```json
{
  "success": true,
  "action": "prioritize",
  "entity_id": "project_abc123",
  "message": "Prioritized 2 tasks",
  "data": {
    "tasks": [
      { "id": "task_1", "name": "Set up database", "priority": "critical", "status": "todo" },
      { "id": "task_2", "name": "Create models", "priority": "high", "status": "todo" }
    ]
  }
}
```

### detect_cycles

Finds tasks that depend on each other in a circle. `entity_id` is the project.

```json
{
  "success": true,
  "action": "detect_cycles",
  "entity_id": "project_abc123",
  "message": "No cycles detected",
  "data": {
    "cycles": [],
    "has_cycles": false,
    "cycle_count": 0
  }
}
```

### suggest

Finds knowledge that may help with a task, up to five of each kind. `entity_id` is the task. Each
entry is an ID and a score.

```json
{
  "success": true,
  "action": "suggest",
  "entity_id": "task_abc123",
  "message": "Knowledge suggestions retrieved",
  "data": {
    "patterns": [["pattern_oauth", 0.92]],
    "rules": [["rule_token", 0.85]],
    "procedures": [],
    "templates": [],
    "past_learnings": [["episode_xyz", 0.78]],
    "error_patterns": []
  }
}
```

## Permissions

The four analysis actions need read access to the project. Everything else is a write: the caller
must be an organization owner, admin, or member, and an API key must be
[allowed to write over MCP](./auth-api-keys.md#mcp-scope).

## Errors

| Message                                           | What to do                                                |
| ------------------------------------------------- | --------------------------------------------------------- |
| `Unknown action: ... Valid actions: [...]`        | Check the spelling against the list                       |
| `entity_id required for task actions`             | Add `entity_id`                                           |
| `Work item not found: ...`, `Epic not found: ...` | Check the ID. You also see this for items you cannot read |
| `Invalid transition: archived -> ...`             | The task is archived. Create a new one                    |
| `... is locked by another writer; retry shortly`  | Retry                                                     |

## Related

- [rest-tasks.md](./rest-tasks.md) - Tasks and epics over REST
- [mcp-add.md](./mcp-add.md) - Create tasks and epics
- [mcp-explore.md](./mcp-explore.md) - List tasks
- [mcp-remember.md](./mcp-remember.md) - Save memories
