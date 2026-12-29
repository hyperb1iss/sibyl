# MCP Tools: change_task and analyze_tasks

`change_task` moves a task or an epic through its workflow, edits it, writes a note on it, or hands
it to somebody. `analyze_tasks` answers a planning question and changes nothing. To create a task or
an epic, use [`add`](./mcp-add.md).

```json
{
  "name": "change_task",
  "arguments": {
    "action": "complete",
    "task_id": "task_72ce6db8bb63",
    "learnings": "The state parameter must be random, or the provider rejects the callback."
  }
}
```

## change_task

You need `project_contributor` on the task's project, and an API key must be
[allowed to write over MCP](./auth-api-keys.md#scopes).

```typescript
interface ChangeTaskInput {
  action:
    | "start"
    | "block"
    | "unblock"
    | "submit_review"
    | "complete"
    | "archive"
    | "assign"
    | "unassign"
    | "add_note"
    | "update";
  task_id: string; // A task or an epic
  // What an action takes is in the tables below
  note?: string;
  reason?: string;
  learnings?: string;
  cited_ids?: string[];
  actual_hours?: number;
  to?: string;
  assignee?: string;
  pr_url?: string;
  commit_shas?: string[];
  fields?: Record<string, any>;
  author_type?: "agent" | "user"; // Default: agent
  expected_revision?: number;
  idempotency_key?: string;
}
```

An argument that the action does not take is an error, and nothing is done. A lesson sent with
`start` would otherwise be lost without a word. So is one that looks like a mistake, such as
`learning`. [Other arguments](./index.md#errors-over-mcp) that the tool does not have are ignored,
because some clients add their own to every call.

- `idempotency_key`, up to 255 characters, works with every action. Send the same key when you
  retry, and the change happens once. A refused call is not kept, so after
  `is locked by another writer`, retry with the same key.
- `expected_revision` is the revision that you read. If the task has changed since then, the call is
  refused. Epics, `add_note`, `assign` and `unassign` don't take it.

### Tasks {#task-workflow-actions}

| `action`        | New status | Takes                                                                                                              |
| --------------- | ---------- | ------------------------------------------------------------------------------------------------------------------ |
| `start`         | `doing`    | `assignee`. Without one, your own handle is added to the task's assignees                                          |
| `block`         | `blocked`  | `reason`                                                                                                           |
| `unblock`       | `doing`    | -                                                                                                                  |
| `submit_review` | `review`   | `pr_url`, `commit_shas`                                                                                            |
| `complete`      | `done`     | `learnings`, `actual_hours`, `cited_ids`. They work [as over REST](./rest-tasks.md#finish)                         |
| `archive`       | `archived` | `reason`                                                                                                           |
| `update`        | -          | `fields`, listed below                                                                                             |
| `add_note`      | -          | `note`, and `author_type`: `user` for a note that the person dictated                                              |
| `assign`        | -          | `to` (an inbox such as `@ada`, or a room), and `note`. [They get a message](./mcp-messages.md#handing-over-a-task) |
| `unassign`      | -          | `assignee`. They get a message too                                                                                 |

`update` changes these fields, and `status` is one of them:

```text
title, description, status, priority, complexity, feature, sprint,
assignees, due_date, estimated_hours, actual_hours, domain,
technologies, branch_name, pr_url, task_order
```

The change is stored when the call returns. The `title` takes up to 200 characters. A name that is
not in the list is an error, and nothing is changed. To move a task to another epic, use
[`PATCH /api/tasks/{task_id}`](./rest-tasks.md#update-task).

A note shows the name of the account that wrote it, and whether an agent did.

### Epics {#epic-workflow-actions}

| `action`   | New status    | Takes                                                                                                                 |
| ---------- | ------------- | --------------------------------------------------------------------------------------------------------------------- |
| `start`    | `in_progress` | -                                                                                                                     |
| `complete` | `completed`   | `learnings`                                                                                                           |
| `archive`  | `archived`    | `reason`                                                                                                              |
| `add_note` | -             | `note`, `author_type`                                                                                                 |
| `update`   | -             | `fields`: `title`, `description`, `status`, `priority`, `start_date`, `target_date`, `assignees`, `tags`, `learnings` |

### Result

```typescript
interface ChangeResult {
  success: boolean; // false when the change was refused. `message` says why
  action: string; // The server's name for the change, such as "complete_task"
  entity_id?: string;
  message: string;
  data: Record<string, any>;
  timestamp?: string; // Missing on task moves, epic moves, and corrections
  warnings?: string[]; // Teammates and rooms just assigned that can't open the task
  policy_reason?: string;
}
```

`data.mutation_receipt` records what was written.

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

## analyze_tasks {#analysis-actions}

```json
{
  "name": "analyze_tasks",
  "arguments": { "question": "prioritize", "entity_id": "project_ff36e7926972" }
}
```

```typescript
interface AnalyzeTasksInput {
  question: "estimate" | "suggest" | "prioritize" | "detect_cycles";
  entity_id: string; // A task for estimate and suggest, a project otherwise
}
```

You need to be able to read the project. The answer is in `data`.

| `question`      | `entity_id` | Returns                                                                                                                                   |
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
| `Invalid transition: archived -> ...`            | The task is archived. Create a new one                        |
| `Revision conflict for ...: expected 1, found 2` | Read the task again, and send the new revision if still right |
| `... is locked by another writer; retry shortly` | Retry                                                         |

The others come back as [errors](./index.md#errors-over-mcp), without `success`:

| Reason                                     | What to do                                          |
| ------------------------------------------ | --------------------------------------------------- |
| `Nothing was done: ... takes ..., not ...` | Leave out what the action does not take             |
| `Nothing was done: ... needs ...`          | Add it                                              |
| `An epic has no ...`                       | Use one of the actions that it has                  |
| `Entity not found: <id>`                   | No entry has this `task_id`, or you may not read it |
| `Entity is not a task: <id>`               | Use the ID of a task or an epic                     |
| `organization_write_forbidden`             | You are a viewer in this organization               |
