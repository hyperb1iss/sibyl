# REST API: Tasks

Create tasks, move them through their workflow, hand them to other agents, and add notes. Epics,
which group tasks, are at [the end of this page](#epics).

**Base URL:** `/api/tasks`

## Authentication

Send an access token or an [API key](./auth-api-keys.md) with `api:write`. Listing notes works with
`api:read`.

You need the organization role owner, admin, or member, and `project_contributor` on the task's
project. [Authorization](./auth-authorization.md) explains both kinds of role.

## Reading and Deleting Tasks

A task is an entity, so the general endpoints read and delete it:

| To                   | Use                                                              |
| -------------------- | ---------------------------------------------------------------- |
| Read one task        | [`GET /api/entities/{id}`](./rest-entities.md#get-entity)        |
| List or filter tasks | [`POST /api/search/explore`](./rest-search.md#graph-exploration) |
| Delete a task        | [`DELETE /api/entities/{id}`](./rest-entities.md#delete-entity)  |

To take a task out of the way and keep its history, archive it.

## Values

### Status Values

| Status     | Description                               |
| ---------- | ----------------------------------------- |
| `backlog`  | Not planned yet                           |
| `todo`     | Ready to work on (default for a new task) |
| `doing`    | In progress                               |
| `blocked`  | Waiting on something                      |
| `review`   | Waiting for review                        |
| `done`     | Finished                                  |
| `archived` | Put away. Final                           |

A task can move from any status to any other, except out of `archived`. Trying that returns `400`:

```json
{
  "error": "invalid_request",
  "message": "Invalid transition: archived -> doing.",
  "request_id": "req_a1b2c3d4e5f6",
  "remediation": "Check the command arguments and try again."
}
```

When a task moves to `doing`, `review`, or `blocked` and its epic is still in `planning`, the epic
moves to `in_progress`.

### Priority Values

`critical`, `high`, `medium` (default), `low`, `someday`

### Complexity Values

| Complexity | Rough size            |
| ---------- | --------------------- |
| `trivial`  | Minutes               |
| `simple`   | Less than an hour     |
| `medium`   | A few hours (default) |
| `complex`  | More than a day       |
| `epic`     | Too big. Split it up  |

## Revisions and Retries

Every change to a task raises its `revision`. Send the revision you last read as
`expected_revision`, and the change is refused with `409` if someone else has changed the task
since. All the actions and the update endpoint accept it.

Every endpoint here that changes a task accepts an
[`Idempotency-Key`](./index.md#idempotent-requests) header, so a retry does not repeat the change.
Responses carry a `mutation_receipt`:

```json
{
  "operation_id": "9f1c...",
  "applied": true,
  "revision": 4,
  "affected_records": ["entity:task_xyz789"],
  "idempotency_key": null,
  "replayed": false
}
```

`applied: false` means the change is queued. The examples below leave the receipt out.

## Endpoints

### Create Task

```http
POST /api/tasks
```

**Request Body:**

```json
{
  "title": "Implement OAuth callback handler",
  "description": "Handle the OAuth callback from GitHub with PKCE validation",
  "project_id": "project_abc123",
  "priority": "high",
  "assignees": ["alice"],
  "epic_id": "epic_oauth",
  "depends_on": ["task_oauth_setup"]
}
```

| Field            | Type     | Default  | Description                       |
| ---------------- | -------- | -------- | --------------------------------- |
| `title`          | string   | Required |                                   |
| `project_id`     | string   | Required |                                   |
| `description`    | string   | -        |                                   |
| `priority`       | string   | `medium` | See above                         |
| `complexity`     | string   | `medium` | See above                         |
| `status`         | string   | `todo`   | See above                         |
| `assignees`      | string[] | `[]`     | Names, or channels such as `@ada` |
| `epic_id`        | string   | -        | Epic to put it in                 |
| `parent_task_id` | string   | -        | Task it is part of                |
| `depends_on`     | string[] | `[]`     | Tasks that must be done first     |
| `feature`        | string   | -        | Feature area                      |
| `tags`           | string[] | `[]`     |                                   |
| `technologies`   | string[] | `[]`     |                                   |

**Response:**

```json
{
  "success": true,
  "action": "create",
  "task_id": "task_xyz789",
  "message": "Task created successfully",
  "data": {
    "project_id": "project_abc123",
    "revision": 1
  }
}
```

An epic or dependency that does not exist returns `404`, and an `epic_id` that is not an epic
returns `400`.

### Workflow Actions

These six endpoints change the status. The body is optional unless a field is marked required.

| Endpoint                             | New status | Body fields                              |
| ------------------------------------ | ---------- | ---------------------------------------- |
| `POST /api/tasks/{task_id}/start`    | `doing`    | `assignee`                               |
| `POST /api/tasks/{task_id}/block`    | `blocked`  | `reason` (required)                      |
| `POST /api/tasks/{task_id}/unblock`  | `doing`    | -                                        |
| `POST /api/tasks/{task_id}/review`   | `review`   | `pr_url`, `commit_shas`                  |
| `POST /api/tasks/{task_id}/complete` | `done`     | `learnings`, `actual_hours`, `cited_ids` |
| `POST /api/tasks/{task_id}/archive`  | `archived` | `reason`                                 |

They all return the same shape:

```json
{
  "success": true,
  "action": "start_task",
  "task_id": "task_xyz789",
  "message": "Task started",
  "data": {
    "status": "doing",
    "branch_name": "task/task_xyz-implement-oauth"
  }
}
```

#### Start Task

Suggests a Git branch name in `branch_name`. Send an `assignee`. Without one, `system` is added to
the task's assignees.

#### Complete Task

```json
{
  "actual_hours": 4.5,
  "learnings": "The OAuth state parameter must be cryptographically random.",
  "cited_ids": ["pattern_oauth"]
}
```

- `learnings`: what you found out. Sibyl saves it on the task and turns it into an `episode` and a
  `procedure` in the background, so later work can find it.
- `cited_ids`: memories that helped. Sibyl uses this when it ranks memories later.

### Update Task

```http
PATCH /api/tasks/{task_id}
```

Changes the fields you send and leaves the rest.

**Request Body:**

```json
{
  "priority": "critical",
  "assignees": ["alice", "bob"],
  "epic_id": "epic_new"
}
```

It accepts every field from [Create Task](#create-task) except `project_id` and `depends_on`, and
these:

| Field                   | Type     | Description                                                        |
| ----------------------- | -------- | ------------------------------------------------------------------ |
| `add_depends_on`        | string[] | Dependencies to add                                                |
| `remove_depends_on`     | string[] | Dependencies to remove                                             |
| `expected_revision`     | integer  | Refuse the update if the task has changed                          |
| `mirrors_source_status` | boolean  | For tools that copy status from another tracker. Needs `sync=true` |

`assignees`, `tags`, and `technologies` replace the whole list.

**Query Parameters:**

| Parameter | Default | Description                                          |
| --------- | ------- | ---------------------------------------------------- |
| `sync`    | false   | `true` waits for the change. By default it is queued |

**Response:**

By default the update is queued, and reading the task right away can return the old values:

```json
{
  "success": true,
  "action": "update_task",
  "task_id": "task_xyz789",
  "message": "Update queued",
  "data": { "job_id": "job_abc123" },
  "mutation_receipt": { "applied": false }
}
```

With `?sync=true` the change is stored before the response, and `data.revision` has the new
revision.

This endpoint cannot set `due_date`, `sprint`, `estimated_hours`, `domain`, or `task_order`. The MCP
tool can, with [`update_task`](./mcp-manage.md#task-workflow-actions).

### Assign Task

```http
POST /api/tasks/{task_id}/assign
```

Hands a task to another person's agents. It adds a channel to the task's assignees and posts a
message there, in the thread `task:<task_id>`. Channels belong to sibylnet, the messaging between
agents. See [the sibylnet guide](../guide/sibylnet.md#handing-work-to-another-agent).

**Request Body:**

```json
{
  "to": "@ada",
  "note": "The fixture fix is on the branch; the migration needs a review."
}
```

| Field     | Type   | Description                                       |
| --------- | ------ | ------------------------------------------------- |
| `to`      | string | Required. The channel, such as a person's `@name` |
| `note`    | string | What they need to know (up to 16,000 characters)  |
| `agent`   | string | Which agent is sending (up to 64)                 |
| `session` | string | Its session (up to 128)                           |

**Response:**

```json
{
  "task": { "id": "task_xyz789", "revision": 4, "metadata": { "assignees": ["@ada"] } },
  "changed": true,
  "message": {
    "id": "b1f0c2de-...",
    "channel": "@ada",
    "thread": "task:task_xyz789",
    "project_id": "project_abc123",
    "body": "Assigned: Implement OAuth\nThe fixture fix is on the branch; the migration needs a review.\nTask: task_xyz789"
  }
}
```

`task` is the full entity and `message` the full message. Both are shortened here.

Assigning a channel that already has the task leaves the task alone and posts the message again. To
retry safely, send an `Idempotency-Key`.

### Unassign Task

```http
POST /api/tasks/{task_id}/unassign
```

Takes the channel in `assignee` off the task and posts a one-line notice in the same thread.

```json
{
  "assignee": "@ada"
}
```

If the channel did not have the task, nothing happens, and the response has `changed: false` and
`message: null`.

## Task Notes

### Create Note

```http
POST /api/tasks/{task_id}/notes
```

**Request Body:**

```json
{
  "content": "Discussed with the team. We will use PKCE.",
  "author_type": "agent",
  "author_name": "claude"
}
```

| Field         | Type   | Default  | Description       |
| ------------- | ------ | -------- | ----------------- |
| `content`     | string | Required |                   |
| `author_type` | string | `user`   | `user` or `agent` |
| `author_name` | string | `""`     |                   |

**Response:**

```json
{
  "id": "note_abc123",
  "task_id": "task_xyz789",
  "content": "Discussed with the team. We will use PKCE.",
  "author_type": "agent",
  "author_name": "claude",
  "created_at": "2026-12-30T10:30:00Z",
  "status": null
}
```

`status: "pending"` means the task was being changed at that moment, and the note is queued.

### List Notes

```http
GET /api/tasks/{task_id}/notes?limit=50
```

Returns up to `limit` notes, 50 by default:

```json
{
  "notes": [
    {
      "id": "note_abc123",
      "task_id": "task_xyz789",
      "content": "Discussed with the team. We will use PKCE.",
      "author_type": "agent",
      "author_name": "claude",
      "created_at": "2026-12-30T10:30:00Z"
    }
  ],
  "count": 1
}
```

## Epics

An epic groups tasks in a project. Its status is `planning`, `in_progress`, `completed`, or
`archived`. Create one with [`POST /api/entities`](./rest-entities.md#create-entity) and
`entity_type: "epic"`.

| Endpoint                             | Does                        | Body                                                              | Project role          |
| ------------------------------------ | --------------------------- | ----------------------------------------------------------------- | --------------------- |
| `POST /api/epics/{epic_id}/start`    | Sets `in_progress`          | -                                                                 | `project_contributor` |
| `POST /api/epics/{epic_id}/complete` | Sets `completed`            | `learnings` (optional)                                            | `project_maintainer`  |
| `POST /api/epics/{epic_id}/archive`  | Sets `archived`             | `reason` (optional)                                               | `project_maintainer`  |
| `PATCH /api/epics/{epic_id}`         | Changes the fields you send | `status`, `priority`, `title`, `description`, `assignees`, `tags` | `project_contributor` |

They return `success`, `action`, `epic_id`, `message`, and `data`. They do not support
`Idempotency-Key` or `expected_revision`.

## WebSocket Events

Changes are announced on the [WebSocket](./index.md#websocket-events):

| Event            | When                                        |
| ---------------- | ------------------------------------------- |
| `entity_created` | A task was created                          |
| `entity_updated` | A task changed. The `action` field says how |
| `note_created`   | A note was added                            |
| `note_pending`   | A note is queued                            |

## Error Responses

| Status | Cause                                                                                 |
| ------ | ------------------------------------------------------------------------------------- |
| 400    | Leaving `archived`, or an update with no fields                                       |
| 401    | No valid credential                                                                   |
| 403    | You lack the organization or project role, or the API key is not bound to the project |
| 404    | The task does not exist, or you cannot see it                                         |
| 409    | `conflict`: the task has changed since `expected_revision`                            |
| 409    | `entity_locked`: someone else is writing to the task. Retry shortly                   |
| 422    | A field is missing or invalid                                                         |

## Example: A Task From Start to Finish

```bash
API=https://sibyl.example.com/api
AUTH="Authorization: Bearer $SIBYL_TOKEN"
JSON="Content-Type: application/json"

# Create it, and keep the task_id from the response
curl -X POST "$API/tasks" -H "$AUTH" -H "$JSON" \
  -d '{"title": "Implement feature", "project_id": "project_abc123"}'

# Start work
curl -X POST "$API/tasks/task_xyz789/start" -H "$AUTH" -H "$JSON" \
  -d '{"assignee": "alice"}'

# Ask for a review
curl -X POST "$API/tasks/task_xyz789/review" -H "$AUTH" -H "$JSON" \
  -d '{"pr_url": "https://github.com/org/repo/pull/42"}'

# Finish, and record what you learned
curl -X POST "$API/tasks/task_xyz789/complete" -H "$AUTH" -H "$JSON" \
  -d '{"learnings": "What I would want to know next time"}'
```

## Related

- [mcp-manage.md](./mcp-manage.md) - The same actions over MCP
- [rest-entities.md](./rest-entities.md) - Read and delete tasks, create epics
- [rest-projects.md](./rest-projects.md) - Projects
