# REST API: Search

Find memories, tasks, and documentation by meaning, list them by type, and follow the links between
them.

## Overview

| Endpoint                    | Use it to                                                             |
| --------------------------- | --------------------------------------------------------------------- |
| `POST /api/search`          | Search by meaning                                                     |
| `POST /api/search/explore`  | List entities by type and filter, or see what one entity links to     |
| `POST /api/search/expand`   | Find what surrounds entities you already have, up to three links away |
| `POST /api/search/slice`    | Read one memory in full, or the part around one passage               |
| `POST /api/search/temporal` | Ask how the links between entities looked in the past                 |

## Authentication

Any organization role can call these endpoints, with a session or an API key. They are all `POST`
requests, so an API key needs the `api:write` scope.

Results only ever include what the caller can read. A project the caller cannot read returns 403.

## Semantic Search

```http
POST /api/search
```

**Example Request:**

```bash
curl -X POST "http://localhost:3334/api/search" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "error handling async",
    "types": ["pattern", "document"],
    "language": "python",
    "limit": 5
  }'
```

**What to search for**

| Field         | Type     | Default  | Description                                                           |
| ------------- | -------- | -------- | --------------------------------------------------------------------- |
| `query`       | string   | Required | What you are looking for, in plain words                              |
| `project`     | string   | -        | Search one project                                                    |
| `project_ids` | string[] | -        | Search several projects. Send this or `project`, not both             |
| `types`       | string[] | -        | [Entity types](../guide/entity-types.md), `document`, or `raw_memory` |
| `language`    | string   | -        | Programming language                                                  |
| `category`    | string   | -        | Matches any part of the category                                      |
| `status`      | string   | -        | Task status. Separate several with commas                             |
| `assignee`    | string   | -        | Task assignee                                                         |
| `source`      | string   | -        | Entities imported from this source ID                                 |
| `source_id`   | string   | -        | Documents or raw memories from this source ID                         |
| `source_name` | string   | -        | Documents whose source name contains this                             |
| `since`       | string   | -        | Created after this time. An ISO timestamp with a timezone             |
| `as_of`       | string   | -        | Only facts that were valid at this time                               |

With neither `project` nor `project_ids`, the search covers every project the caller can read.

::: warning Write `since` with a time and a timezone

`2026-01-01T00:00:00Z` works. A date alone (`2026-01-01`) or a relative value (`7d`) is ignored
without an error, and the results are not filtered.

:::

**What to return**

| Field                           | Type    | Default | Description                                     |
| ------------------------------- | ------- | ------- | ----------------------------------------------- |
| `limit`                         | integer | 10      | Results per page, 1 to 50                       |
| `offset`                        | integer | 0       | Results to skip                                 |
| `include_content`               | boolean | true    | Include a preview of the text                   |
| `content_max_chars`             | integer | 500     | Preview length, 0 to 50,000                     |
| `include_retrieval_diagnostics` | boolean | false   | Explain in `filters` how candidates were ranked |

**How to search**

| Field                | Type    | Default | Description                                                                               |
| -------------------- | ------- | ------- | ----------------------------------------------------------------------------------------- |
| `include_graph`      | boolean | true    | Search the knowledge graph                                                                |
| `include_documents`  | boolean | true    | Search imported documentation                                                             |
| `include_raw_memory` | boolean | true    | Search raw memories                                                                       |
| `use_enhanced`       | boolean | true    | Combine meaning, keywords, and graph links                                                |
| `boost_recent`       | boolean | true    | Rank recent items higher                                                                  |
| `reference_time`     | string  | now     | The moment "recent" is measured from                                                      |
| `record_exposure`    | boolean | true    | Count returned items as shown, which later ranking uses                                   |
| `knn_type_overfetch` | integer | 0       | Tuning for vector search with a type filter, 0 to 32. Leave at 0 unless you are measuring |

**Response:**

```json
{
  "results": [
    {
      "id": "pattern_abc123",
      "type": "pattern",
      "name": "Async Error Handling Pattern",
      "content": "When handling errors in async code, always use try/except blocks with specific...",
      "score": 0.92,
      "source": null,
      "url": null,
      "result_origin": "graph",
      "metadata": {
        "category": "error-handling",
        "languages": ["python", "typescript"]
      }
    },
    {
      "id": "550e8400-e29b-12d3-a456-426614174000",
      "type": "document",
      "name": "Python Async Documentation",
      "content": "[Exception Handling > Async] When exceptions occur in coroutines...",
      "score": 0.85,
      "source": "python-docs",
      "url": "https://docs.python.org/3/library/asyncio-exceptions.html",
      "result_origin": "document",
      "metadata": {
        "document_id": "doc_uuid",
        "source_id": "source_uuid",
        "heading_path": ["Exception Handling", "Async"]
      }
    }
  ],
  "total": 12,
  "query": "error handling async",
  "filters": {
    "types": ["pattern", "document"],
    "language": "python",
    "scope": "all_projects"
  },
  "graph_count": 1,
  "document_count": 1,
  "raw_memory_count": 0,
  "limit": 5,
  "offset": 0,
  "has_more": true
}
```

- `total` counts the candidates this search found, not everything stored that might match.
- `graph_count`, `document_count`, and `raw_memory_count` count the results on this page.
- `score` orders the results of one search. Do not compare it across searches.
- `filters` repeats what applied and adds details about how the search ran. If one of the three
  sources failed, the others still answer and the failure is recorded here.

### Documents

Imported documentation belongs to the whole organization, not to a project. When you filter by
`project`, `project_ids`, `category`, `status`, `assignee`, `source`, or `since`, documents are left
out unless `types` includes `document` or you name a document source.

### Raw Memory Filters

A raw memory is text saved word for word, such as a private note or an imported email. Search covers
the caller's private ones by default. These fields reach others:

| Field                               | Description                                            |
| ----------------------------------- | ------------------------------------------------------ |
| `memory_scope`                      | `private` (default), `project`, `team`, or `delegated` |
| `scope_key`                         | The project or team ID that goes with the scope        |
| `participants`, `labels`            | People and labels on imported messages                 |
| `thread_id`                         | One imported conversation                              |
| `occurred_after`, `occurred_before` | When the original event happened                       |

When you set `types` and none of these fields, raw memories are left out unless `types` includes
`raw_memory`. To search raw memories alone, use
[`POST /api/memory/raw/recall`](./rest-memory.md#recall-raw-memory).

## Graph Exploration

```http
POST /api/search/explore
```

`explore` answers without a query. `mode` picks the question:

| Mode           | Answers                                                                                    | Needs       |
| -------------- | ------------------------------------------------------------------------------------------ | ----------- |
| `list`         | Which entities match these filters?                                                        | -           |
| `related`      | What does this entity link to directly?                                                    | `entity_id` |
| `dependencies` | What must be done before this task?                                                        | `entity_id` |
| `traverse`     | The same direct links as `related`. For links further out, use [expand](#expand-neighbors) | `entity_id` |

**Example Request:**

```bash
curl -X POST "http://localhost:3334/api/search/explore" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "list",
    "types": ["task"],
    "project": "project_abc123",
    "status": "todo,doing",
    "limit": 20
  }'
```

**Request Schema:**

| Field                | Type     | Default | Description                                                                    |
| -------------------- | -------- | ------- | ------------------------------------------------------------------------------ |
| `mode`               | string   | `list`  | See above                                                                      |
| `types`              | string[] | -       | Entity types. `list` without it returns patterns, rules, templates, and topics |
| `entity_id`          | string   | -       | Where to start                                                                 |
| `relationship_types` | string[] | -       | Follow only these [link types](./mcp-explore.md#relationship-types)            |
| `depth`              | integer  | 1       | Accepted, 1 to 3, but it changes no mode's results                             |
| `project`            | string   | -       | One project                                                                    |
| `project_ids`        | string[] | -       | Several projects. Not allowed with `dependencies`                              |
| `epic`               | string   | -       | Tasks in this epic                                                             |
| `no_epic`            | boolean  | false   | Tasks in no epic                                                               |
| `status`             | string   | -       | One or more, separated by commas                                               |
| `priority`           | string   | -       | One or more, separated by commas                                               |
| `complexity`         | string   | -       | One or more, separated by commas                                               |
| `feature`            | string   | -       | Feature area                                                                   |
| `tags`               | string   | -       | One or more, separated by commas                                               |
| `language`           | string   | -       | Programming language                                                           |
| `category`           | string   | -       | Category                                                                       |
| `include_archived`   | boolean  | false   | Include archived entities                                                      |
| `limit`              | integer  | 50      | 1 to 1000                                                                      |
| `offset`             | integer  | 0       | Entities to skip                                                               |

**Response:**

```json
{
  "mode": "list",
  "entities": [
    {
      "id": "task_xyz789",
      "type": "task",
      "name": "Implement OAuth callback",
      "description": "Handle OAuth callback from GitHub...",
      "metadata": {
        "status": "doing",
        "priority": "high",
        "project_id": "project_abc123",
        "assignees": ["alice"]
      }
    }
  ],
  "total": 1,
  "filters": {
    "types": ["task"],
    "project": "project_abc123",
    "status": "todo,doing"
  },
  "limit": 20,
  "offset": 0,
  "has_more": false,
  "actual_total": 1,
  "next_offset": null
}
```

`description` is cut to 200 characters.

An `entity_id` that does not exist, or that the caller cannot read, gives an empty list and no
error.

#### Walking a Long List

When `types` names one type, pass `next_offset` back as `offset` until `has_more` is false. A page
can hold fewer than `limit` entities, or none, while `has_more` is still true, because some filters
run after the page is read. `actual_total` is set only when one page holds the whole result.

## Expand Neighbors

```http
POST /api/search/expand
```

Takes one or more entity IDs and returns what surrounds them in the graph, nearest first.

| Field                | Type     | Default  | Description                                          |
| -------------------- | -------- | -------- | ---------------------------------------------------- |
| `entity_ids`         | string[] | Required | Where to start. The first eight are used             |
| `depth`              | integer  | 1        | How many links to follow, 1 to 3                     |
| `limit`              | integer  | 8        | Neighbors to return, up to 24                        |
| `relationship_types` | string[] | -        | Follow only these link types                         |
| `types`              | string[] | -        | Return only these entity types                       |
| `include_incoming`   | boolean  | true     | Follow links that point at the starting entities too |
| `content_max_chars`  | integer  | 500      | Preview length                                       |
| `project`            | string   | -        | Stay inside one project                              |

The response holds `origins` (the IDs it started from), `neighbors`, `unresolved` (IDs it could not
find or the caller cannot read), and `truncated`. The MCP tool returns the same thing, and
[its page](./mcp-traverse.md) describes each field.

## Fetch Slice

```http
POST /api/search/slice
```

Reads one memory. Given the ID of a passage inside a long memory, it returns that passage with its
neighbors and names the memory it came from.

| Field               | Type    | Default  | Description                           |
| ------------------- | ------- | -------- | ------------------------------------- |
| `entity_id`         | string  | Required | The memory or passage                 |
| `window`            | integer | 3        | How many passages to return, up to 64 |
| `content_max_chars` | integer | 18000    | Total text to return                  |
| `project`           | string  | -        | Read only inside this project         |

An ID that does not exist, or that the caller cannot read, returns 404. See
[mcp-traverse.md](./mcp-traverse.md) for the response fields.

## Temporal Query

```http
POST /api/search/temporal
```

Sibyl keeps the history of the links between entities: when each was recorded, when it was true, and
when something replaced it. This endpoint reads that history.

| Mode        | Answers                                         | Needs       |
| ----------- | ----------------------------------------------- | ----------- |
| `history`   | Which links held at `as_of`, or hold now        | `entity_id` |
| `timeline`  | Every version of this entity's links, over time | `entity_id` |
| `conflicts` | Which links were invalidated or replaced        | -           |

| Field             | Type    | Default   | Description                                                     |
| ----------------- | ------- | --------- | --------------------------------------------------------------- |
| `mode`            | string  | `history` |                                                                 |
| `entity_id`       | string  | -         | The entity to ask about                                         |
| `as_of`           | string  | -         | An ISO date or timestamp, for `history`                         |
| `include_expired` | boolean | false     | In `history` without `as_of`, include links that no longer hold |
| `limit`           | integer | 50        | 1 to 200                                                        |

```json
{
  "mode": "history",
  "entity_id": "topic_auth",
  "as_of": "2026-03-15",
  "limit": 50
}
```

**Response:**

```json
{
  "mode": "history",
  "entity_id": "topic_auth",
  "edges": [
    {
      "id": "edge_abc",
      "name": "REQUIRES",
      "source_id": "topic_auth",
      "source_name": "Authentication",
      "target_id": "rule_jwt",
      "target_name": "JWT Validation Rules",
      "created_at": "2026-01-10T10:00:00Z",
      "expired_at": null,
      "valid_at": "2026-01-10T10:00:00Z",
      "invalid_at": null,
      "fact": "Authentication requires JWT validation",
      "is_current": true
    }
  ],
  "total": 1,
  "as_of": "2026-03-15T00:00:00Z",
  "message": null
}
```

A missing `entity_id` or an unreadable `as_of` returns 200 with no edges and an explanation in
`message`, so check `message` when `edges` is empty.

## Pagination

`POST /api/search` pages with `limit` and `offset`:

```json
{
  "query": "patterns",
  "limit": 10,
  "offset": 20
}
```

Keep going while `has_more` is true. For `explore`, follow [`next_offset`](#walking-a-long-list)
instead.

## Error Responses

| Status | Cause                                                                                |
| ------ | ------------------------------------------------------------------------------------ |
| 400    | A parameter is wrong                                                                 |
| 401    | Missing or invalid credential                                                        |
| 403    | The caller cannot read the project or memory scope, or the API key lacks `api:write` |
| 404    | `slice` only: the memory does not exist, or the caller cannot read it                |
| 422    | The body failed validation, or it set both `project` and `project_ids`               |
| 500    | The search failed                                                                    |

## Related

- [mcp-search.md](./mcp-search.md) - The MCP search tool
- [mcp-explore.md](./mcp-explore.md) - The MCP explore tool
- [mcp-traverse.md](./mcp-traverse.md) - Expanding and reading in detail
- [rest-entities.md](./rest-entities.md) - Read and write entities by ID
