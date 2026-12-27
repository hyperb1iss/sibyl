# Tasks

Create tasks, move them through their workflow, hand them to other agents, and add notes. Epics,
which group tasks, are at [the end of this page](#epics).

A task from start to finish:

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me
AUTH="Authorization: Bearer $TOKEN"
JSON="Content-Type: application/json"

# Every task needs a project. This creates one, or finds it if it is already yours
PROJECT=$(curl -s "$SERVER/api/entities" -H "$AUTH" -H "$JSON" \
  -d '{"name": "Storefront", "entity_type": "project"}' | jq -r .id)

# Create the task, and keep its ID
TASK=$(curl -s "$SERVER/api/tasks" -H "$AUTH" -H "$JSON" \
  -d "{\"title\": \"Handle the OAuth callback\", \"project_id\": \"$PROJECT\"}" | jq -r .task_id)

# Start work
curl -s "$SERVER/api/tasks/$TASK/start" -H "$AUTH" -H "$JSON" \
  -d '{"assignee": "ada"}'

# Ask for a review
curl -s "$SERVER/api/tasks/$TASK/review" -H "$AUTH" -H "$JSON" \
  -d '{"pr_url": "https://github.com/example/storefront/pull/42"}'

# Finish, and record what you learned
curl -s "$SERVER/api/tasks/$TASK/complete" -H "$AUTH" -H "$JSON" \
  -d '{"learnings": "The state parameter must be random, or the provider rejects the callback."}'
```

Everything here needs an access token or an [API key](./auth-api-keys.md) with `api:write`, the
organization role owner, admin, or member, and `project_contributor` on the task's project. Listing
notes needs only `api:read` and `project_viewer`. Under `/api/tasks`, the ID of anything but a task
gets `404`, except that an epic can have notes too.

A task is also an entity, and you read and delete it as one:

| To                   | Use                                                              |
| -------------------- | ---------------------------------------------------------------- |
| Read one task        | [`GET /api/entities/{id}`](./rest-entities.md#get-entity)        |
| List or filter tasks | [`POST /api/search/explore`](./rest-search.md#graph-exploration) |
| Delete a task        | [`DELETE /api/entities/{id}`](./rest-entities.md#delete-entity)  |

To take a task out of the way and keep its history, archive it.

## Create Task

```http
POST /api/tasks
```

```json
{
  "title": "Handle the OAuth callback",
  "description": "Exchange the code for a token, with PKCE.",
  "project_id": "project_ff36e7926972",
  "priority": "high",
  "assignees": ["ada"],
  "epic_id": "epic_23af556f5ca3",
  "depends_on": ["8239a5f3-59b8-4a73-ac11-fd2c0a6f1b7e"]
}
```

| Field            | Type     | Default  | Description                                                                                                |
| ---------------- | -------- | -------- | ---------------------------------------------------------------------------------------------------------- |
| `title`          | string   | Required | Up to 200 characters                                                                                       |
| `project_id`     | string   | Required |                                                                                                            |
| `description`    | string   | -        |                                                                                                            |
| `status`         | string   | `todo`   | A [status](#status)                                                                                        |
| `priority`       | string   | `medium` | `critical`, `high`, `medium`, `low`, or `someday`                                                          |
| `complexity`     | string   | `medium` | `trivial` (minutes), `simple` (under an hour), `medium` (hours), `complex` (over a day), `epic` (split it) |
| `assignees`      | string[] | `[]`     | Names, or channels such as `@ada`                                                                          |
| `epic_id`        | string   | -        | Epic to put it in                                                                                          |
| `parent_task_id` | string   | -        | Task it is part of                                                                                         |
| `depends_on`     | string[] | `[]`     | Tasks that must be done first                                                                              |
| `feature`        | string   | -        | Feature area                                                                                               |
| `tags`           | string[] | `[]`     |                                                                                                            |
| `technologies`   | string[] | `[]`     |                                                                                                            |

**Response** (`200`):

```json
{
  "success": true,
  "action": "create",
  "task_id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
  "message": "Task created successfully",
  "data": {
    "project_id": "project_ff36e7926972",
    "revision": 1
  },
  "warnings": [],
  "mutation_receipt": {
    "operation_id": "ba4728c0-8704-43c8-9585-e5d0a8ea34a5",
    "applied": true,
    "revision": 1,
    "affected_records": ["entity:f0a44d09-f9a3-4f98-8bda-808447ff060e"],
    "idempotency_key": null,
    "replayed": false
  }
}
```

Every change on this page returns a `mutation_receipt` like this one. The other examples leave it
out. `warnings` has a line for each `@inbox` or `#room` in `assignees` that can't open the task, and
for each inbox that nobody reads, and says what to do about it. [Start](#change-the-status) and
[update](#update-task) return it too.

A project, epic, or dependency that does not exist gets `404`, and so does an epic that you may not
read. An `epic_id` that is not an epic, or is an epic of another project, gets `400`. Nothing is
saved in either case.

## Change the Status

| Endpoint                             | New status | Body fields                                         |
| ------------------------------------ | ---------- | --------------------------------------------------- |
| `POST /api/tasks/{task_id}/start`    | `doing`    | `assignee`                                          |
| `POST /api/tasks/{task_id}/block`    | `blocked`  | `reason` (required)                                 |
| `POST /api/tasks/{task_id}/unblock`  | `doing`    | -                                                   |
| `POST /api/tasks/{task_id}/review`   | `review`   | `pr_url`, `commit_shas`                             |
| `POST /api/tasks/{task_id}/complete` | `done`     | [`learnings`, `actual_hours`, `cited_ids`](#finish) |
| `POST /api/tasks/{task_id}/archive`  | `archived` | `reason`                                            |

All of them also take [`expected_revision`](#changes-at-the-same-time). For example:

```http
POST /api/tasks/{task_id}/start
```

```json
{
  "assignee": "ada"
}
```

**Response** (`200`):

```json
{
  "success": true,
  "action": "start_task",
  "task_id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
  "message": "Task started",
  "data": {
    "status": "doing",
    "revision": 2,
    "branch_name": "task/f0a44d09-handle-the-oauth-callback"
  },
  ...
}
```

`start` suggests a Git branch in `branch_name` and adds the `assignee` to the task's assignees.
Without one, it adds your own handle. The other actions return the field you sent in `data`.

If the task is assigned to a [sibylnet](../guide/sibylnet.md#handing-work-to-another-agent) channel
that can open it, each of these calls also posts a line in its thread there. A status changed with
`PATCH` or over MCP posts nothing.

### Finish

```http
POST /api/tasks/{task_id}/complete
```

```json
{
  "learnings": "The state parameter must be random, or the provider rejects the callback.",
  "actual_hours": 4.5,
  "cited_ids": ["pattern_ba58fa50370f"]
}
```

- `learnings`: what you found out. Sibyl saves it on the task and turns it into an `episode` and a
  `procedure` in the background, so later work can find it. The procedure also draws on the task's
  notes, but only on those that everyone who can read the project may read. An API key bound to
  memory spaces needs the project's for this, or your private one if only you can read the task.
  Without it you get `403`, and the task stays as it is. Such a key can still finish the task
  without `learnings`.
- `cited_ids`: memories that helped. Sibyl uses this when it ranks memories later.

### Status

| Status     | Description                               |
| ---------- | ----------------------------------------- |
| `backlog`  | Not planned yet                           |
| `todo`     | Ready to work on (default for a new task) |
| `doing`    | In progress                               |
| `blocked`  | Waiting on something                      |
| `review`   | Waiting for review                        |
| `done`     | Finished                                  |
| `archived` | Put away. Final                           |

A task can move from any status to any other, except out of `archived`. Trying that gets `400` with
the message `Invalid transition: archived -> doing.`

When a task moves to `doing`, `review`, or `blocked` and its epic is still in `planning`, the epic
moves to `in_progress`.

## Update Task

```http
PATCH /api/tasks/{task_id}?sync=true
```

Changes the fields you send and leaves the rest.

```json
{
  "priority": "critical",
  "add_depends_on": ["8239a5f3-59b8-4a73-ac11-fd2c0a6f1b7e"],
  "expected_revision": 5
}
```

It takes every field from [Create Task](#create-task) except `project_id` and `depends_on`, and
these:

| Field                   | Type     | Description                                                        |
| ----------------------- | -------- | ------------------------------------------------------------------ |
| `add_depends_on`        | string[] | Dependencies to add                                                |
| `remove_depends_on`     | string[] | Dependencies to remove                                             |
| `expected_revision`     | integer  | Refuse the update if the task has changed                          |
| `mirrors_source_status` | boolean  | For tools that copy status from another tracker. Needs `sync=true` |

`assignees`, `tags`, and `technologies` replace the whole list. An update with no fields gets `400`.

**Response** (`200`), with the new values in `data`:

```json
{
  "success": true,
  "action": "update_task",
  "task_id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
  "message": "Task updated: modified_by, priority",
  "data": {
    "modified_by": "c5733d8d-2c08-4be6-a74f-0b51e7aa6e31",
    "priority": "critical",
    "revision": 6
  },
  ...
}
```

::: warning Send `sync=true` when it matters that the update worked

Without it, the update is only queued. You get `200` and `Update queued`, and `mutation_receipt` has
`applied: false`. If the update then fails, nothing tells you. An update with `expected_revision` is
never queued: it always answers after the write, or with `409` if the task has changed.

:::

This endpoint cannot set `due_date`, `sprint`, `estimated_hours`, `domain`, or `task_order`. The MCP
tool can, with [`update_task`](./mcp-manage.md#task-workflow-actions).

## Assign Task

```http
POST /api/tasks/{task_id}/assign
```

Hands a task to another person's agents. It adds their channel to the task's assignees and posts a
message there, in the thread `task:<task_id>`. Channels belong to sibylnet, the messaging between
agents. See [Handing work to another agent](../guide/sibylnet.md#handing-work-to-another-agent).
Only people who can open the task can read the title and the note.

```json
{
  "to": "@ada",
  "note": "The branch is ready for the last test."
}
```

| Field     | Type   | Description                                       |
| --------- | ------ | ------------------------------------------------- |
| `to`      | string | Required. The channel, such as a person's `@name` |
| `note`    | string | What they need to know (up to 16,000 characters)  |
| `agent`   | string | Which agent is sending (up to 64)                 |
| `session` | string | Its session (up to 128)                           |

**Response** (`200`), with the whole task and the whole message, both shortened here:

```json
{
  "task": {
    "id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
    "revision": 7,
    "metadata": { "assignees": ["ada", "@ada"], ... },
    ...
  },
  "changed": true,
  "message": {
    "id": "2de90e84-b4a6-497c-8858-f0266e5a9ab1",
    "channel": "@ada",
    "thread": "task:f0a44d09-f9a3-4f98-8bda-808447ff060e",
    "body": "Assigned: Handle the OAuth callback\nThe branch is ready for the last test.\nTask: f0a44d09-f9a3-4f98-8bda-808447ff060e",
    ...
  },
  "warnings": [],
  ...
}
```

If the person can't open the task, they are added to its assignees, and nothing is posted: `message`
is `null`, and `warnings` says why and what to do. For a `#room`, everyone in the organization has
to be able to open it.

Assigning a channel that already has the task leaves the task alone and posts the message again. To
retry safely, send an [`Idempotency-Key`](#changes-at-the-same-time).

To take a channel off the task:

```http
POST /api/tasks/{task_id}/unassign
```

```json
{
  "assignee": "@ada"
}
```

It posts a one-line notice in the same thread and returns the same fields. If the channel did not
have the task, nothing happens, and you get `changed: false` and `message: null`. A channel that
can't open the task gets no notice either.

## Task Notes

```http
POST /api/tasks/{task_id}/notes
```

Adds a note. `author_type` is `user` (default) or `agent`, and `author_name` is optional. You need
write access to the task, and everyone who can read the task can read the note. The same holds for a
`note` entity created through [`POST /api/entities`](rest-entities.md) with a `metadata.task_id`,
unless its `metadata.memory_scope` names other readers, such as `private`. Updating the entity can't
put it on another task. When the task moves to another project, the notes for the people of its old
project move with it. A note for other readers, such as a private one, stays as it is.

```json
{
  "content": "The provider rejects http redirects.",
  "author_type": "agent",
  "author_name": "claude"
}
```

**Response** (`200`):

```json
{
  "id": "note_86ec68ec-dd76-478e-8e4a-a0651f5ca5c7",
  "task_id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
  "content": "The provider rejects http redirects.",
  "author_type": "agent",
  "author_name": "claude",
  "created_at": "2026-12-23T07:15:00.856928+00:00",
  "status": null,
  ...
}
```

`status: "pending"` means that the task was being changed at that moment, and the note is queued.

To list a task's notes, 50 unless you say otherwise:

```http
GET /api/tasks/{task_id}/notes?limit=50
```

It returns the newest ones you may read in `notes`, in the same form. `limit` and `count` leave out
any note you may not read.

## Changes at the Same Time

Every change to a task raises its `revision`. Send the revision you last read as
`expected_revision`, and the change is refused with `409` `revision_conflict` if someone else has
changed the task since. If another request is writing the task at that moment, you get `409`
`entity_locked`. Retry that one shortly.

Every endpoint here that changes a task accepts an [`Idempotency-Key`](./index.md#retries) header,
so a retry after a timeout does not repeat the change.

## Epics

An epic groups tasks in a project. Create one with
[`POST /api/entities`](./rest-entities.md#create-entity) and `entity_type: "epic"`.

| Endpoint                             | Purpose                    | Body                                                              | Project role          |
| ------------------------------------ | -------------------------- | ----------------------------------------------------------------- | --------------------- |
| `POST /api/epics/{epic_id}/start`    | Set `in_progress`          | -                                                                 | `project_contributor` |
| `POST /api/epics/{epic_id}/complete` | Set `completed`            | `learnings` (optional)                                            | `project_maintainer`  |
| `POST /api/epics/{epic_id}/archive`  | Set `archived`             | `reason` (optional)                                               | `project_maintainer`  |
| `PATCH /api/epics/{epic_id}`         | Change the fields you send | `status`, `priority`, `title`, `description`, `assignees`, `tags` | `project_contributor` |

A new epic is in `planning`. All four return `success`, `action`, `epic_id`, `message`, and `data`.
They do not support `Idempotency-Key` or `expected_revision`.
