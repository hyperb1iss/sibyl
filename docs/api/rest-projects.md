# REST API: Projects

A project holds tasks, epics, and memories, and decides who can read them. Projects are entities, so
you manage them through `/api/entities`. This page covers what is particular to projects.
[Entities](./rest-entities.md) has the full reference for those endpoints.

## Project Fields

| Field                           | Description             |
| ------------------------------- | ----------------------- |
| `name`                          | The project's name      |
| `description`                   | A short summary         |
| `content`                       | A longer description    |
| `category`, `languages`, `tags` | For browsing            |
| `metadata.status`               | See below               |
| `metadata.repository_url`       | Where the code is       |
| `metadata.tech_stack`           | Technologies, as a list |

### Project Status Values

| Status      | Description                  |
| ----------- | ---------------------------- |
| `planning`  | Not started                  |
| `active`    | In progress (default)        |
| `on_hold`   | Paused                       |
| `completed` | Finished                     |
| `archived`  | Put away. Lists leave it out |

## Endpoints

### List Projects

```bash
curl "https://sibyl.example.com/api/entities?entity_type=project" \
  -H "Authorization: Bearer $SIBYL_TOKEN"
```

The list has the projects you can access. [List Entities](./rest-entities.md#list-entities) has the
other filters and the response.

### Get Project

```bash
curl "https://sibyl.example.com/api/entities/project_abc123" \
  -H "Authorization: Bearer $SIBYL_TOKEN"
```

`metadata` also has a summary of the work:

| Key                | Meaning                           |
| ------------------ | --------------------------------- |
| `total_tasks`      | How many tasks the project has    |
| `status_counts`    | Tasks in each status              |
| `progress_pct`     | Percentage done                   |
| `actionable_tasks` | Tasks to work on next             |
| `critical_tasks`   | Open tasks with critical priority |
| `epics`            | Its epics                         |

Add `?include_summary=false` to leave the summary out.

### Create Project

```http
POST /api/entities
```

```json
{
  "name": "Storefront API",
  "description": "Backend services for the online store",
  "content": "Product catalog, shopping cart, orders, and payments.",
  "entity_type": "project",
  "languages": ["python", "go"],
  "metadata": {
    "repository_url": "https://github.com/org/storefront-api",
    "tech_stack": ["fastapi", "stripe"]
  }
}
```

Returns `201 Created` with the project. It is stored before the response, so you can add tasks to it
at once. You become its owner. [Bots](./auth-api-keys.md#bot-accounts) cannot create projects.

### Update Project

```http
PATCH /api/entities/{project_id}
```

```json
{
  "description": "Backend services for the online store and the mobile app",
  "metadata": { "status": "on_hold" }
}
```

`metadata` is merged with what is there.

### Archive Project

Set the status to `archived`. Its tasks and memories stay as they are, and you can set the status
back later.

```json
{
  "metadata": { "status": "archived" }
}
```

### Delete Project

```http
DELETE /api/entities/{project_id}
```

Needs `project_maintainer`.

::: warning

Deleting a project does not delete its tasks, epics, and memories. They stay behind without a
project. Archive the project unless you have moved or deleted them first.

:::

## Members and Settings

Who can use a project, and whether new memories in it are private or shared, are set through
`/api/projects/{project_id}`. See [Project Settings](./auth-authorization.md#project-settings).

## Tasks and Epics in a Project

```http
POST /api/search/explore
```

```json
{
  "mode": "list",
  "types": ["task"],
  "project": "project_abc123",
  "status": "todo,doing"
}
```

Use `"types": ["epic"]` for its epics. See [Graph Exploration](./rest-search.md#graph-exploration).

## Project Metrics

```http
GET /api/metrics/projects/{project_id}
```

Needs the organization role owner, admin, or member. Viewers cannot use it.

**Response:**

```json
{
  "metrics": {
    "project_id": "project_abc123",
    "project_name": "Storefront API",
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
    "assignees": [{ "name": "alice", "total": 15, "completed": 5, "in_progress": 3 }],
    "tasks_created_last_7d": 8,
    "tasks_completed_last_7d": 5,
    "velocity_trend": [
      { "date": "2026-12-24", "value": 2 },
      { "date": "2026-12-25", "value": 1 }
    ]
  }
}
```

- `completion_rate` is a percentage.
- `assignees` has the ten people with the most tasks.
- `velocity_trend` has the tasks finished on each of the last 14 days. It is shortened here.

`GET /api/metrics/projects-summary` returns task counts for every project you can access, and
`GET /api/metrics` returns the figures for the whole organization.

## Over MCP

List projects with `explore`:

```json
{
  "name": "explore",
  "arguments": {
    "mode": "list",
    "types": ["project"]
  }
}
```

To create one over MCP, see [Create a Project](./mcp-add.md#create-a-project). It needs an existing
project, so create the first one here or with `sibyl project create`.

## Audit Logging

Sibyl records `project.create`, `project.update`, and `project.delete`, and changes to settings and
members, in the [audit log](../admin/audit-log.md).

## Related

- [rest-entities.md](./rest-entities.md) - The endpoints in full
- [rest-tasks.md](./rest-tasks.md) - Tasks and epics
- [auth-authorization.md](./auth-authorization.md) - Roles and access
