# REST API: Entities

Create, read, change, and delete anything in the knowledge graph.

## Overview

An entity is one record in the graph: a decision, a task, a project, a documentation page. Every
type uses the endpoints on this page. Some types have more of their own:

- Tasks and epics move through a workflow. See [Tasks](./rest-tasks.md).
- To save a memory with your exact words kept as a separate record, use
  [`POST /api/memory/raw`](./rest-memory.md#remember-raw-memory).
- To find entities by meaning, use [Search](./rest-search.md).

**Base URL:** `/api/entities`

## Authentication

Send an access token or an [API key](./auth-api-keys.md). A key needs `api:read` to read and
`api:write` to change anything.

## Role Requirements

| Operation      | Organization role            | Project role          |
| -------------- | ---------------------------- | --------------------- |
| Read           | Owner, admin, member, viewer | `project_viewer`      |
| Create, update | Owner, admin, member         | `project_contributor` |
| Delete         | Owner, admin, member         | `project_maintainer`  |

The project role applies to entities that belong to a project. Private entities are visible only to
the person who created them. See [Authorization](./auth-authorization.md).

## Endpoints

### List Entities

```http
GET /api/entities
```

**Query Parameters:**

| Parameter     | Type    | Default      | Description                                                              |
| ------------- | ------- | ------------ | ------------------------------------------------------------------------ |
| `entity_type` | string  | -            | One [type](#entity-types)                                                |
| `project_ids` | string  | -            | Repeat it for several. `__unassigned__` finds entities without a project |
| `language`    | string  | -            | Programming language                                                     |
| `category`    | string  | -            |                                                                          |
| `search`      | string  | -            | Text in the name or description                                          |
| `page`        | integer | 1            |                                                                          |
| `page_size`   | integer | 50           | 1 to 200                                                                 |
| `sort_by`     | string  | `updated_at` | `name`, `created_at`, `updated_at`, or `entity_type`                     |
| `sort_order`  | string  | `desc`       | `asc` or `desc`                                                          |

**Example Request:**

```bash
curl "https://sibyl.example.com/api/entities?entity_type=pattern&language=python&page_size=20" \
  -H "Authorization: Bearer $SIBYL_TOKEN"
```

**Response:**

```json
{
  "entities": [
    {
      "id": "pattern_abc123",
      "entity_type": "pattern",
      "name": "Error Handling Pattern",
      "description": "Centralized error handling for async operations",
      "content": "",
      "category": "error-handling",
      "languages": ["python", "typescript"],
      "tags": ["async", "resilience"],
      "metadata": {},
      "source_file": null,
      "created_at": "2026-12-01T10:00:00Z",
      "updated_at": "2026-12-15T14:30:00Z"
    }
  ],
  "total": 45,
  "page": 1,
  "page_size": 20,
  "has_more": true
}
```

`content` is always empty in a list. Get the entity to read it. Archived entities are left out.

Use `has_more` to decide whether to ask for another page. `total` can be lower than the real number
until you reach the last page.

### Get Entity

```http
GET /api/entities/{entity_id}
```

| Parameter         | Type    | Default | Description                                                   |
| ----------------- | ------- | ------- | ------------------------------------------------------------- |
| `related_limit`   | integer | 5       | Linked entities to include, 0 to 50                           |
| `include_summary` | boolean | true    | For a project, add its task counts and progress to `metadata` |

**Response:**

```json
{
  "id": "pattern_abc123",
  "entity_type": "pattern",
  "name": "Error Handling Pattern",
  "description": "Centralized error handling for async operations",
  "content": "# Error Handling Pattern\n\nUse try/except with structured error types...",
  "category": "error-handling",
  "languages": ["python", "typescript"],
  "tags": ["async", "resilience"],
  "metadata": {
    "severity": "high"
  },
  "source_file": null,
  "revision": 2,
  "related": [
    {
      "id": "decision_def456",
      "name": "Retry failed imports",
      "entity_type": "decision",
      "relationship": "RELATED_TO",
      "direction": "outgoing"
    }
  ],
  "created_at": "2026-12-01T10:00:00Z",
  "updated_at": "2026-12-15T14:30:00Z"
}
```

`revision` goes up with every change. `content` is cut at 50,000 characters.

**Documentation passages.** Search results from crawled sites are passages of a page. Pass their ID
here to read one. The response has `entity_type: "document"`, and `metadata` says where the passage
comes from:

```json
{
  "id": "550e8400-e29b-12d3-a456-426614174000",
  "entity_type": "document",
  "name": "Example Docs",
  "content": "## Installation\n\nTo install the package...",
  "metadata": {
    "source_name": "example-docs",
    "document_id": "doc_uuid",
    "document_url": "https://docs.example.com/getting-started",
    "chunk_index": 3,
    "heading_path": ["Getting Started", "Installation"],
    "result_origin": "document"
  }
}
```

This example leaves out empty fields.

### Create Entity

```http
POST /api/entities
```

**Query Parameters:**

| Parameter           | Default | Description                                                                               |
| ------------------- | ------- | ----------------------------------------------------------------------------------------- |
| `sync`              | false   | `true` waits until the entity is stored                                                   |
| `protect_ownership` | false   | Refuse to change an entity that someone else owns. Needs `sync=true` and a signed-in user |

**Request Body:**

```json
{
  "name": "Connection Pool Pattern",
  "content": "Open the pool once at startup and share it...",
  "entity_type": "pattern",
  "category": "database",
  "languages": ["python", "go"],
  "tags": ["performance"],
  "related_to": ["decision_abc123"],
  "metadata": {
    "project_id": "project_abc123"
  }
}
```

| Field              | Type     | Default   | Description                                                                     |
| ------------------ | -------- | --------- | ------------------------------------------------------------------------------- |
| `name`             | string   | Required  | Up to 200 characters                                                            |
| `entity_type`      | string   | `episode` | A [type](#entity-types)                                                         |
| `content`          | string   | `""`      | Up to 50,000 characters. Empty content becomes the description, or the name     |
| `description`      | string   | `""`      | A short summary                                                                 |
| `category`         | string   | -         |                                                                                 |
| `languages`        | string[] | `[]`      | Programming languages                                                           |
| `tags`             | string[] | `[]`      | For browsing. Tags do not affect search ranking                                 |
| `metadata`         | object   | `{}`      | Your own data, and the fields below                                             |
| `related_to`       | string[] | -         | IDs to link, such as `supersedes:decision_abc`. See [Links](./mcp-add.md#links) |
| `retrieval_keys`   | string[] | -         | Up to 16 exact strings that should find this entity (200 characters each)       |
| `probes`           | string[] | -         | Up to 5 questions to test against search. The result is in `probe_rehearsal`    |
| `spans`            | object[] | -         | Up to 64 sections to search separately                                          |
| `atomic`           | boolean  | false     | Never split this entity into passages                                           |
| `skip_conflicts`   | boolean  | false     | Do not look for similar entities                                                |
| `defer_embeddings` | boolean  | false     | Return before search by meaning is ready. Search by word works at once          |

[The remember page](./mcp-remember.md#options) explains retrieval keys, probes, spans, and atomic.

These `metadata` keys have a meaning:

| Key                                                   | Meaning                                                          |
| ----------------------------------------------------- | ---------------------------------------------------------------- |
| `project_id`                                          | The project it belongs to                                        |
| `memory_scope`                                        | `private` or `project`. The project's default applies without it |
| `epic_id`                                             | The epic a task belongs to                                       |
| `priority`, `assignees`, `technologies`, `depends_on` | Task fields                                                      |

**Response (201 Created):** the entity, as Get returns it.

Without `sync=true`, the entity is still being stored when you get the response, and `created_at` is
`null`. The ID is final. An `entity_pending` event announces it on the WebSocket, then
`entity_created` when it is done. Creating a project always waits.

An entity's ID is worked out from its type and name, so adding the same one again updates your
earlier entity. If the name belongs to someone else's project, epic, or milestone, you get `409`
with `constraint_violation`.

To retry safely, send an [`Idempotency-Key`](./index.md#idempotent-requests) header.

### Create Many Entities

```http
POST /api/entities/bulk
```

Takes 1 to 128 entities in one request, in the same form as above:

```json
{
  "entities": [
    { "name": "First rule", "content": "...", "entity_type": "rule", "skip_conflicts": true },
    { "name": "Second rule", "content": "...", "entity_type": "rule", "skip_conflicts": true }
  ],
  "defer_embeddings": true
}
```

The limits are:

- Every entity needs `skip_conflicts: true`.
- Projects, epics, tasks, and documents are refused.
- `spans`, `atomic`, and `probes` are refused.

If one entity is refused, none is created.

The entities are stored when you get the response. It has `entities`, a `created` count, and
`background_jobs`. If one of those jobs fails, `POST /api/entities/bulk/requeue-background-jobs`
queues it again.

### Update Entity

```http
PATCH /api/entities/{entity_id}
```

Changes the fields you send and leaves the rest.

```json
{
  "tags": ["updated", "reviewed"],
  "metadata": { "reviewed": true }
}
```

It accepts `name`, `description`, `content`, `category`, `languages`, `tags`, `metadata`, `spans`,
and `atomic`. Lists are replaced. `metadata` is merged with what is there, and keys that Sibyl
manages are left alone.

The response is the updated entity.

A raw memory (an ID that starts with `raw_memory:`) cannot be edited here. Use a
[correction](./rest-memory.md#correct-a-memory).

### Add Links

```http
POST /api/entities/{entity_id}/links
```

Links an existing entity to others without changing its content.

```json
{
  "expected_revision": 2,
  "related_to": ["supports:decision_abc123"]
}
```

`expected_revision` is required. For a task, you can also send `epic_id`, `parent_task_id`, and
`depends_on`. The response lists which links were added and which were already there.

### Delete Entity

```http
DELETE /api/entities/{entity_id}
```

Returns `204 No Content`.

Two query parameters make a delete safer:

| Parameter           | Description                                                                                    |
| ------------------- | ---------------------------------------------------------------------------------------------- |
| `expected_revision` | Delete only at this revision. Otherwise `409` with `revision_conflict`                         |
| `if_unshared`       | `true` deletes only if nobody else depends on the entity. Otherwise `409` with `entity_shared` |

To ask first, without deleting:

```http
GET /api/entities/{entity_id}/deletable?expected_revision=2
```

It returns `{"deletable": true}`, or `{"deletable": false}` with `error` and `reason`.

## Entity Types

You will mostly use these:

| Type                                | Description                                  |
| ----------------------------------- | -------------------------------------------- |
| `episode`                           | Something learned or observed                |
| `pattern`, `procedure`, `rule`      | A reusable approach, steps to follow, a must |
| `decision`, `plan`, `idea`, `claim` | Thinking worth keeping                       |
| `guide`, `template`, `topic`        | Reference material                           |
| `error_pattern`                     | A known error and its fix                    |
| `artifact`, `session`, `domain`     | A work product, a conversation, a subject    |
| `task`, `epic`, `project`           | Work. See [Tasks](./rest-tasks.md)           |
| `note`                              | A note on a task                             |
| `source`, `document`                | A crawled site and its pages                 |

[Entity Types](../guide/entity-types.md) describes them all. An unknown type returns `422`.

## Captures

A capture is the original text of an entity, kept as it was when someone added it. Each has a review
state: `pending`, `deferred`, `archived`, or `promoted`.

| Endpoint                            | Does                                                                                                                   |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `GET /api/entities/captures`        | Lists captures. Filters: `entity_type`, `capture_surface`, `review_state`, `project_ids`, `limit` (1 to 200), `offset` |
| `GET /api/entities/captures/{id}`   | Returns one, with its text in `raw_content`                                                                            |
| `PATCH /api/entities/captures/{id}` | Sets `review_state`. A project capture that someone else made needs `project_maintainer`                               |

## Concurrency Control

Two writes to one entity cannot run at the same time. If yours has to wait too long, you get `409`
with `entity_locked`. Wait a moment and send it again.

## WebSocket Events

Changes are announced on the [WebSocket](./index.md#websocket-events) as `entity_pending`,
`entity_created`, `entity_updated`, and `entity_deleted`.

## Error Responses

| Status | Cause                                                                                                            |
| ------ | ---------------------------------------------------------------------------------------------------------------- |
| 400    | The request is invalid                                                                                           |
| 401    | No valid credential                                                                                              |
| 403    | You lack the organization or project role, or a [bot](./auth-api-keys.md#bot-accounts) tried to create a project |
| 404    | The entity does not exist, or you cannot see it                                                                  |
| 409    | `entity_locked`, `revision_conflict`, `entity_shared`, or `constraint_violation`                                 |
| 422    | A field is missing or invalid                                                                                    |

## Related

- [rest-tasks.md](./rest-tasks.md) - Tasks and epics
- [rest-projects.md](./rest-projects.md) - Projects
- [rest-search.md](./rest-search.md) - Search and graph traversal
- [mcp-add.md](./mcp-add.md) - The same over MCP
