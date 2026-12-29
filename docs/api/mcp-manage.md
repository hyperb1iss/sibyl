# MCP Tool: manage

Changes things that already exist: moves tasks and epics through their workflow, corrects memories,
crawls documentation, and answers planning questions about a project. To create a task or an epic,
use [`add`](./mcp-add.md).

```json
{
  "name": "manage",
  "arguments": {
    "action": "start_task",
    "entity_id": "task_72ce6db8bb63",
    "data": { "assignee": "ada" }
  }
}
```

| Category                                  | Actions                                                                                                                                                 |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Tasks](#task-workflow-actions)           | `start_task`, `block_task`, `unblock_task`, `submit_review`, `complete_task`, `archive_task`, `update_task`, `add_note`, `assign_task`, `unassign_task` |
| [Epics](#epic-workflow-actions)           | `start_epic`, `complete_epic`, `archive_epic`, `update_epic`                                                                                            |
| [Memory corrections](#memory-corrections) | `correct_memory`                                                                                                                                        |
| [Documentation](#source-operations)       | `crawl`, `sync`, `refresh`, `link_graph`, `link_graph_status`                                                                                           |
| [Analysis](#analysis-actions)             | `estimate`, `prioritize`, `detect_cycles`, `suggest`                                                                                                    |

The four analysis actions need read access to the project. Everything else is a write: you must be
an organization owner, admin, or member, and an API key must be
[allowed to write over MCP](./auth-api-keys.md#scopes).

## Arguments

```typescript
interface ManageInput {
  action: string;
  entity_id?: string; // What to act on. Most actions need it
  data?: Record<string, any>; // Depends on the action

  // Work in data too. Different values in both places are refused
  idempotency_key?: string;
  expected_revision?: number;
}
```

- `idempotency_key`, up to 255 characters, for every action that changes something. Send the same
  key when you retry, and the change happens once. A refused call is not kept, so after
  `is locked by another writer`, retry with the same key. Only a `restore` that found nothing hidden
  is: its retry never brings back what somebody has hidden since.
- `expected_revision`, for the actions that change a task (except `add_note`, `assign_task` and
  `unassign_task`) and for `correct_memory`. If the record has changed since that revision, the call
  is refused. The epic actions and those three ignore it.

## Result

```typescript
interface ManageResponse {
  success: boolean; // false when the action was refused. `message` says why
  action: string;
  entity_id?: string;
  message: string;
  data: Record<string, any>;
  timestamp?: string; // Missing on task moves, epic moves, and corrections
  warnings?: string[]; // Teammates and rooms just assigned that can't open the task
  policy_reason?: string;
}
```

Changes also return `data.mutation_receipt`, which records what was written.

## Task Workflow Actions

These need `project_contributor` on the task's project. `entity_id` is the task.

| Action          | New status | `data`                                                                                                         |
| --------------- | ---------- | -------------------------------------------------------------------------------------------------------------- |
| `start_task`    | `doing`    | `assignee`. Without one, your own handle is added to the task's assignees                                      |
| `block_task`    | `blocked`  | `reason`                                                                                                       |
| `unblock_task`  | `doing`    | -                                                                                                              |
| `submit_review` | `review`   | `pr_url`, `commit_shas`                                                                                        |
| `complete_task` | `done`     | `learnings`, `actual_hours`, `cited_ids`. They work [as over REST](./rest-tasks.md#finish)                     |
| `archive_task`  | `archived` | `reason`. This is final                                                                                        |
| `update_task`   | -          | The fields to change, listed below                                                                             |
| `add_note`      | -          | `content`, `author_type` (`user`, the default, or `agent`), `author_name`                                      |
| `assign_task`   | -          | `to` (an inbox such as `@ada`, or a room), `note`. [They get a message](./mcp-messages.md#handing-over-a-task) |
| `unassign_task` | -          | `assignee`. They get a message too                                                                             |

The result of `complete_task`, for example:

```json
{
  "success": true,
  "action": "complete_task",
  "entity_id": "task_72ce6db8bb63",
  "message": "Task completed with learnings captured",
  "data": {
    "status": "done",
    "revision": 5,
    "learnings": "The state parameter must be random, or the provider rejects the callback.",
    ...
  }
}
```

`update_task` changes these fields, and `status` is one of them:

```text
title, description, status, priority, complexity, feature, sprint,
assignees, due_date, estimated_hours, actual_hours, domain,
technologies, branch_name, pr_url, task_order
```

The change is stored when the call returns. The `title` takes up to 200 characters. To move a task
to another epic, use [`PATCH /api/tasks/{task_id}`](./rest-tasks.md#update-task).

## Epic Workflow Actions

`entity_id` is the epic.

| Action          | New status    | `data`                                                                                                      |
| --------------- | ------------- | ----------------------------------------------------------------------------------------------------------- |
| `start_epic`    | `in_progress` | -                                                                                                           |
| `complete_epic` | `completed`   | `learnings`                                                                                                 |
| `archive_epic`  | `archived`    | `reason`                                                                                                    |
| `update_epic`   | -             | `title`, `description`, `status`, `priority`, `start_date`, `target_date`, `assignees`, `tags`, `learnings` |

## Memory Corrections

`correct_memory` marks a memory wrong or out of date, replaces it, hides it, or brings it back.
`entity_id` is the **raw memory** ID, which `remember` returns as `raw_memory_id`, and `context` and
`search` as `metadata.raw_memory_id`. Here and in `data`, `raw_memory:<uuid>` works as well.

```json
{
  "name": "manage",
  "arguments": {
    "action": "correct_memory",
    "entity_id": "2940ed5c-7a92-4b1e-aa8e-ea0977972510",
    "data": { "action": "stale", "reason": "We moved to tokens" }
  }
}
```

`data.reason` is required. `data.action` is one of these, and
[the REST page](./rest-memory.md#correct-a-memory) says what each does and who may do it:

| `data.action`                                                  | Also needs               |
| -------------------------------------------------------------- | ------------------------ |
| `stale`, `wrong`, `hide`, `mark_sensitive`, `redact`, `delete` | -                        |
| `restore`                                                      | -                        |
| `superseded`                                                   | `replacement_source_id`  |
| `duplicate`                                                    | `duplicate_of_source_id` |
| `revise`                                                       | `revised_content`        |

After a `revise`, the memory is found by its new text and under the same ID. An entry with a text or
readers of its own stays as it is and hidden, and so do copies that were promoted or shared.
`data.outdated_entity_ids` lists the ones you may read, and `message` says what to do. No MCP tool
shares a memory, so it names the fields for
[`POST /api/memory/share`](./rest-memory.md#share-memories). For the memory's own entry they are
filled in with the scope and the key of the memory. For copies, a person decides who can read the
new text, and names `target_scope` and `target_scope_key`.

`restore` brings back a memory that a correction hid, and never changes its text. Copies that were
promoted or shared stay hidden until somebody shares the memory again. To undo a `revise`, `revise`
again with the old text. If no correction hides the memory, `restore` changes nothing and returns
`success: false`, with `nothing_to_restore` in `data.reason`. When search leaves such a memory out,
a newer entry may have replaced it.

A refused correction returns `success: false`, with the reason in `message`. A correction that
changed the memory, but could not change every entry made from it, returns `success: false` too,
with `data.applied` and `data.partially_applied` both `true`. Those entries can still turn up in
search, or be missing from it after a `restore` or a `revise`. The server finishes the correction by
itself, usually within a minute, and tries again every ten minutes if that fails. An entry that you
may not change stays as it is. To see the effect before you apply it, use the preview over REST.

## Source Operations

A source is a documentation site that Sibyl crawls, so that search can quote it. See
[Sources](../guide/sources.md). An API key bound to projects or memory spaces can only run
`link_graph_status`.

| Action              | `entity_id`                         | Does                                                                 |
| ------------------- | ----------------------------------- | -------------------------------------------------------------------- |
| `crawl`             | -                                   | Reads a site, or reads it again                                      |
| `sync`              | The source                          | Recounts its stored pages and corrects its status. Visits no website |
| `refresh`           | -                                   | Runs `sync` for every source                                         |
| `link_graph`        | The source, or none for all sources | Finds the entities that crawled pages mention, and links them        |
| `link_graph_status` | -                                   | Says how many passages are still waiting                             |

```json
{
  "name": "manage",
  "arguments": {
    "action": "crawl",
    "data": {
      "url": "https://docs.example.com",
      "depth": 3,
      "patterns": ["/api/*", "/guides/*"],
      "exclude": ["/api/old/*"],
      "max_pages": 200
    }
  }
}
```

| `data` for `crawl`    | Default                        | Description                                        |
| --------------------- | ------------------------------ | -------------------------------------------------- |
| `url`                 | Required                       | Where to start                                     |
| `depth`               | 2, or the depth the source has | Links to follow from there, 1 to 5                 |
| `max_pages`           | 50                             | Up to 500                                          |
| `patterns`            | -                              | Follow only pages that match at least one of these |
| `exclude`             | -                              | Skip pages that match any of these                 |
| `name`, `description` | From the site                  | How the source is listed                           |
| `generate_embeddings` | true                           | Make the pages searchable by meaning               |

A pattern that starts with `/` is compared with the path of a page, and any other with its whole
address. If the URL is already a source, it is crawled again and keeps the patterns and the depth
from the first time. A `depth` you give then counts for this crawl only. The result has `source_id`,
`status: "queued"`, `job_id`, and `created` in `data`.

`link_graph` takes `max_chunks` (default 1000), the number of passages to process in this call, and
`create_new_entities` (default false), which also creates entities for things the graph does not
have yet.

## Analysis Actions

These read and change nothing.

| Action          | `entity_id` | Returns in `data`                                                                                                                         |
| --------------- | ----------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `estimate`      | A task      | `estimated_hours`, with `confidence` and `similar_tasks`. From similar finished tasks that recorded `actual_hours`                        |
| `prioritize`    | A project   | `tasks`, by priority and then by `task_order`, highest first. It includes every status, so filter by `status` yourself                    |
| `detect_cycles` | A project   | `cycles`, `has_cycles`, and `cycle_count`: tasks that depend on each other in a circle                                                    |
| `suggest`       | A task      | `patterns`, `rules`, `templates`, `procedures`, `past_learnings`, and `error_patterns` that may help, up to five of each, as ID and score |

With nothing to compare, `estimate` answers `Estimated unknown hours`.

## Errors

Most problems come back with `success: false` and one of these in `message`:

| Message                                          | What to do                                                    |
| ------------------------------------------------ | ------------------------------------------------------------- |
| `Unknown action: ... Valid actions: [...]`       | Check the spelling against the list                           |
| `entity_id required for task actions`            | Add `entity_id`                                               |
| `No valid fields to update. Allowed: [...]`      | Use a field that `update_task` accepts                        |
| `Invalid transition: archived -> ...`            | The task is archived. Create a new one                        |
| `Revision conflict for ...: expected 1, found 2` | Read the task again, and send the new revision if still right |
| `... is locked by another writer; retry shortly` | Retry                                                         |
| `Memory correction denied: ...`                  | The rest of the message is the reason                         |

Two others come back as [errors](./index.md#errors-over-mcp), without `success`:

| Reason                         | What to do                                            |
| ------------------------------ | ----------------------------------------------------- |
| `Entity not found: <id>`       | No entry has this `entity_id`, or you may not read it |
| `organization_write_forbidden` | You are a viewer in this organization                 |
