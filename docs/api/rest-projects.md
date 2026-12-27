# Projects

A project holds tasks, epics, and memories, and decides who can read them. Projects are entities, so
you create and change them through `/api/entities`. This page has what is particular to projects,
and [Entities](./rest-entities.md) has those endpoints in full.

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me

# The projects you can access
curl -s "$SERVER/api/entities?entity_type=project" -H "Authorization: Bearer $TOKEN"

# Create one, and keep its ID
PROJECT=$(curl -s "$SERVER/api/entities" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Storefront",
    "content": "Catalog, cart, orders, and payments.",
    "entity_type": "project"
  }' | jq -r .id)
```

## Create a Project

```http
POST /api/entities
```

Owners, admins, and members can call it. [Bots](./auth-api-keys.md#bot-accounts) cannot. You become
the project's owner.

```json
{
  "name": "Storefront",
  "content": "Catalog, cart, orders, and payments.",
  "entity_type": "project",
  "metadata": {
    "repository_url": "https://github.com/example/storefront",
    "tech_stack": ["python", "fastapi"]
  }
}
```

| `metadata` key   | Description                                                                                |
| ---------------- | ------------------------------------------------------------------------------------------ |
| `repository_url` | Where the code is                                                                          |
| `tech_stack`     | Technologies, as a list. If you also send the field `languages`, that list takes its place |
| `status`         | `planning`, `active` (default), `on_hold`, `completed`, or `archived`                      |

The response is `201` with the project. It is stored by then, so you can add tasks to it at once. If
someone else in the organization has a project with this name, you get `409` `constraint_violation`.
If it is your own, that project is updated.

## Get a Project

```http
GET /api/entities/{project_id}
```

Needs `project_viewer`. The answer is the entity, and its `metadata` also has a summary of the work,
which `?include_summary=false` leaves out:

| Key                | Meaning                           |
| ------------------ | --------------------------------- |
| `total_tasks`      | How many tasks the project has    |
| `status_counts`    | Tasks in each status              |
| `progress_pct`     | Percentage done                   |
| `actionable_tasks` | Tasks to work on next             |
| `critical_tasks`   | Open tasks with critical priority |
| `epics`            | Its epics                         |

`actionable_tasks`, `critical_tasks` and `epics` name only what you can open. The numbers count
every task, including ones you can't open.

## Update or Archive a Project

```http
PATCH /api/entities/{project_id}
```

Needs `project_contributor`. `metadata` is merged with what is there:

```json
{
  "metadata": { "status": "archived" }
}
```

An archived project disappears from lists. Its tasks and memories stay as they are, and you can set
the status back later.

## Delete a Project

```http
DELETE /api/entities/{project_id}
```

Needs `project_maintainer`. Returns `204`.

::: warning Its tasks and epics are deleted too

Deleting a project also deletes its tasks and epics, and takes its memories out of the graph. There
is no undo. The notes those memories were saved from stay, and `sibyl context` can still return
them. To keep everything, archive the project instead.

:::

## List Its Tasks and Epics

```http
POST /api/search/explore
```

Needs `project_viewer`. For epics, send `"types": ["epic"]`.
[Explore](./rest-search.md#graph-exploration) describes the other filters and the result.

```json
{
  "mode": "list",
  "types": ["task"],
  "project": "project_ff36e7926972",
  "status": "todo,doing"
}
```

## Members and Settings

Who can use a project, and whether new memories in it are private or shared, are set under
`/api/projects/{project_id}`. See [Project Members](./auth-authorization.md#project-members) and
[Project Settings](./auth-authorization.md#project-settings).

## Project Metrics

```http
GET /api/metrics/projects/{project_id}
```

Counts the project's tasks. It needs the organization role owner, admin, or member, and
`project_viewer`. Viewers of the organization cannot use it. The ID of anything that isn't a project
gets `404`. An API key that is bound to projects gets `403` for every other ID.

**Response** (`200`):

```json
{
  "metrics": {
    "project_id": "project_ff36e7926972",
    "project_name": "Storefront",
    "total_tasks": 42,
    "status_distribution": {
      "backlog": 5,
      "todo": 12,
      "doing": 8,
      "blocked": 2,
      "review": 3,
      "done": 12
    },
    "priority_distribution": {
      "critical": 2,
      "high": 10,
      "medium": 20,
      "low": 8,
      "someday": 2
    },
    "completion_rate": 28.6,
    "assignees": [{ "name": "ada", "total": 15, "completed": 5, "in_progress": 3 }],
    "tasks_created_last_7d": 8,
    "tasks_completed_last_7d": 5,
    "velocity_trend": [{ "date": "2026-12-22", "value": 2 }, ...]
  }
}
```

- Archived tasks are not counted.
- `completion_rate` is a percentage.
- `assignees` has the ten people with the most tasks.
- `velocity_trend` has the tasks finished on each of the last 14 days.

`GET /api/metrics/projects-summary` returns task counts for every project you can access, and
`GET /api/metrics` returns the figures for the whole organization.
