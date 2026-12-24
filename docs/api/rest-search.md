# Search

Find memories, tasks, and documentation by meaning, list them by type, and follow the links between
them.

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me

curl -s "$SERVER/api/search" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"query": "database pool", "types": ["decision", "pattern"], "since": "30d", "limit": 5}'
```

| Endpoint                                         | Use it to                                                            |
| ------------------------------------------------ | -------------------------------------------------------------------- |
| [`POST /api/search`](#search-by-meaning)         | Search by meaning                                                    |
| [`POST /api/search/explore`](#graph-exploration) | List entries by type and filter, or see what one links to            |
| [`POST /api/search/expand`](#expand-neighbors)   | Find what surrounds entries you already have, up to three links away |
| [`POST /api/search/slice`](#fetch-slice)         | Read one memory in full, or the part around one passage              |
| [`POST /api/search/temporal`](#links-over-time)  | Ask how the links between entries looked in the past                 |

Any organization role can call them, viewers included. They are all `POST` requests, so an
[API key](./auth-api-keys.md) needs `api:write`. Results hold only what you may read. Naming a
project you cannot read gets `403` with the message `project_scope_denied`.

## Search by Meaning

```http
POST /api/search
```

```json
{
  "query": "database pool",
  "project": "project_ff36e7926972",
  "types": ["decision", "pattern"],
  "limit": 5
}
```

**What to search for.** Without `project` or `project_ids`, the search covers every project you can
read.

| Field         | Type     | Default  | Description                                                                                      |
| ------------- | -------- | -------- | ------------------------------------------------------------------------------------------------ |
| `query`       | string   | Required | What you are looking for, in plain words                                                         |
| `project`     | string   | -        | Search one project                                                                               |
| `project_ids` | string[] | -        | Search several projects. Send this or `project`, not both                                        |
| `types`       | string[] | -        | [Entity types](../guide/knowledge-graph.md#entity-types), `document`, or `raw_memory`            |
| `since`       | string   | -        | Created since then. An age (`24h`, `7d`, `2w`), or an ISO date or time, in UTC if it has no zone |
| `as_of`       | string   | -        | Only facts that were valid at this time                                                          |
| `status`      | string   | -        | Task status. Separate several with commas                                                        |
| `assignee`    | string   | -        | Task assignee                                                                                    |
| `language`    | string   | -        | Programming language                                                                             |
| `category`    | string   | -        | Matches any part of the category                                                                 |
| `source`      | string   | -        | Entities imported from this source ID                                                            |
| `source_id`   | string   | -        | Documents or raw memories from this source ID                                                    |
| `source_name` | string   | -        | Documents whose source name contains this                                                        |

**What to return and how to search.** The defaults suit most callers.

| Field                           | Type    | Default | Description                                                                               |
| ------------------------------- | ------- | ------- | ----------------------------------------------------------------------------------------- |
| `limit`                         | integer | 10      | Results per page, 1 to 50                                                                 |
| `offset`                        | integer | 0       | Results to skip. Keep going while `has_more` is true                                      |
| `include_content`               | boolean | true    | Include a preview of the text                                                             |
| `content_max_chars`             | integer | 500     | Preview length, 0 to 50,000                                                               |
| `include_graph`                 | boolean | true    | Search the knowledge graph                                                                |
| `include_documents`             | boolean | true    | Search imported documentation                                                             |
| `include_raw_memory`            | boolean | true    | Search raw memories                                                                       |
| `use_enhanced`                  | boolean | true    | Combine meaning, keywords, and graph links                                                |
| `boost_recent`                  | boolean | true    | Rank recent items higher                                                                  |
| `reference_time`                | string  | now     | The moment "recent" is measured from                                                      |
| `record_exposure`               | boolean | true    | Count returned items as shown, which later ranking uses                                   |
| `include_retrieval_diagnostics` | boolean | false   | Explain in `filters` how candidates were ranked                                           |
| `knn_type_overfetch`            | integer | 0       | Tuning for vector search with a type filter, 0 to 32. Leave at 0 unless you are measuring |

**Response** (`200`):

```json
{
  "results": [
    {
      "id": "decision_1f7b35da8d5d",
      "type": "decision",
      "name": "Open the pool once at startup",
      "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
      "score": 1.86,
      "source": null,
      "url": null,
      "result_origin": "graph",
      "metadata": { "project_id": "project_ff36e7926972", "category": "database", ... }
    },
    {
      "id": "550e8400-e29b-12d3-a456-426614174000",
      "type": "document",
      "name": "Connection Pools",
      "content": "[Pools > Sizing] A pool larger than the server's connection limit...",
      "score": 0.03,
      "source": "database-docs",
      "url": "https://docs.example.com/pools",
      "result_origin": "document",
      "metadata": { "heading_path": ["Pools", "Sizing"], ... }
    }
  ],
  "total": 12,
  "query": "database pool",
  "filters": { "project": "project_ff36e7926972", "scope": "project", ... },
  "graph_count": 1,
  "document_count": 1,
  "raw_memory_count": 0,
  "limit": 5,
  "offset": 0,
  "has_more": true
}
```

- `score` orders the results of one search. It has no fixed range, so do not compare it across
  searches or cut off at a number.
- `total` counts the candidates this search found, not everything stored that might match. The three
  `_count` fields count the results on this page.
- `filters` repeats what applied, and adds details about how the search ran. If one of the three
  places failed or ran out of time, the others still answer, and the failure is recorded here.
- To cite a result, or to read it in full, use its `id`.

A `since` that is neither a date nor an age gets `422`, with `body.since` as the `field`.

### Documents

Imported documentation belongs to the whole organization, not to a project. When you filter by
`project`, `project_ids`, `category`, `status`, `assignee`, `source`, or `since`, documents are left
out unless `types` includes `document` or you name a document source.

### Raw Memory Filters

A raw memory is text saved word for word, such as a private note or an imported email. Search covers
your private ones by default. These fields reach others:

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

Answers without a query. `mode` picks the question:

| Mode           | Answers                                                                                    | Needs       |
| -------------- | ------------------------------------------------------------------------------------------ | ----------- |
| `list`         | Which entries match these filters?                                                         | -           |
| `related`      | What does this entry link to directly?                                                     | `entity_id` |
| `dependencies` | What must be done before this task?                                                        | `entity_id` |
| `traverse`     | The same direct links as `related`. For links further out, use [expand](#expand-neighbors) | `entity_id` |

```json
{
  "mode": "list",
  "types": ["task"],
  "project": "project_ff36e7926972",
  "status": "todo,doing",
  "limit": 20
}
```

| Field                                      | Type     | Default | Description                                                                    |
| ------------------------------------------ | -------- | ------- | ------------------------------------------------------------------------------ |
| `mode`                                     | string   | `list`  | See above                                                                      |
| `types`                                    | string[] | -       | Entity types. `list` without it returns patterns, rules, templates, and topics |
| `entity_id`                                | string   | -       | Where to start                                                                 |
| `relationship_types`                       | string[] | -       | Follow only these [link types](./mcp-explore.md#relationship-types)            |
| `project`                                  | string   | -       | One project                                                                    |
| `project_ids`                              | string[] | -       | Several projects. Not allowed with `dependencies`                              |
| `epic`                                     | string   | -       | Tasks in this epic                                                             |
| `no_epic`                                  | boolean  | false   | Tasks in no epic                                                               |
| `status`, `priority`, `complexity`, `tags` | string   | -       | One or more values, separated by commas                                        |
| `feature`, `language`, `category`          | string   | -       | One value                                                                      |
| `include_archived`                         | boolean  | false   | Include archived entries                                                       |
| `limit`                                    | integer  | 50      | 1 to 1000                                                                      |
| `offset`                                   | integer  | 0       | Entries to skip                                                                |
| `depth`                                    | integer  | 1       | Accepted, 1 to 3, but it changes no mode's results                             |

**Response** (`200`):

```json
{
  "mode": "list",
  "entities": [
    {
      "id": "f0a44d09-f9a3-4f98-8bda-808447ff060e",
      "type": "task",
      "name": "Handle the OAuth callback",
      "description": "Exchange the code for a token, with PKCE.",
      "metadata": {
        "status": "doing",
        "priority": "high",
        "project_id": "project_ff36e7926972",
        "assignees": ["ada"],
        ...
      },
      "revision": 3
    }
  ],
  "total": 1,
  "filters": { "types": ["task"], "project": "project_ff36e7926972", "status": "todo,doing" },
  "limit": 20,
  "offset": 0,
  "has_more": false,
  "actual_total": 1,
  "next_offset": null
}
```

`description` is cut to 200 characters. In `related` and `traverse`, each entry has `id`, `type`,
`name`, `relationship`, `direction`, and `distance`. In `dependencies`, the task you asked about
comes first, and the tasks it waits for follow.

An `entity_id` that does not exist, or that you may not read, gives an empty list and no error.

### Walking a Long List

When `types` names one type, pass `next_offset` back as `offset` until `has_more` is false. A page
can hold fewer than `limit` entries, or none, while `has_more` is still true, because some filters
run after the page is read. `actual_total` is set only when one page holds the whole result.

## Expand Neighbors

```http
POST /api/search/expand
```

Finds what surrounds one or more entries in the graph, strongest links first.

```json
{
  "entity_ids": ["pattern_ba58fa50370f"],
  "depth": 2
}
```

| Field                | Type     | Default  | Description                                         |
| -------------------- | -------- | -------- | --------------------------------------------------- |
| `entity_ids`         | string[] | Required | Where to start. The first eight are used            |
| `depth`              | integer  | 1        | How many links to follow, 1 to 3                    |
| `limit`              | integer  | 8        | Neighbors to return, up to 24                       |
| `relationship_types` | string[] | -        | Follow only these link types                        |
| `types`              | string[] | -        | Return only these entity types                      |
| `include_incoming`   | boolean  | true     | Follow links that point at the starting entries too |
| `content_max_chars`  | integer  | 500      | Preview length                                      |
| `project`            | string   | -        | Stay inside one project                             |

**Response** (`200`):

```json
{
  "origins": ["pattern_ba58fa50370f"],
  "neighbors": [
    {
      "id": "decision_1f7b35da8d5d",
      "type": "decision",
      "name": "Open the pool once at startup",
      "relationship": "SUPPORTS",
      "direction": "outgoing",
      "distance": 1,
      "score": 0.94,
      "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
      "project_id": "project_ff36e7926972",
      "metadata": { "content_truncated": false }
    }
  ],
  "total": 1,
  "depth": 2,
  "limit": 8,
  "unresolved": [],
  "truncated": false,
  ...
}
```

`unresolved` has the IDs that do not exist or that you may not read, and `truncated` says whether
there were more neighbors than `limit`. The MCP tool returns the same, and
[its page](./mcp-traverse.md#what-it-follows) says which links it follows in which direction.

## Fetch Slice

```http
POST /api/search/slice
```

Reads one memory. Given the ID of a passage inside a long memory, it returns that passage with its
neighbors, and names the memory it came from.

```json
{
  "entity_id": "decision_1f7b35da8d5d"
}
```

| Field               | Type    | Default  | Description                           |
| ------------------- | ------- | -------- | ------------------------------------- |
| `entity_id`         | string  | Required | The memory or passage                 |
| `window`            | integer | 3        | How many passages to return, up to 64 |
| `content_max_chars` | integer | 18000    | Total text to return                  |
| `project`           | string  | -        | Read only inside this project         |

**Response** (`200`):

```json
{
  "entity_id": "decision_1f7b35da8d5d",
  "parent_id": "decision_1f7b35da8d5d",
  "parent_name": "Open the pool once at startup",
  "parent_type": "decision",
  "passages": [
    {
      "id": "decision_1f7b35da8d5d",
      "name": "Open the pool once at startup",
      "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
      "passage_index": null,
      "passage_total": null,
      "breadcrumb": null,
      "truncated": false
    }
  ],
  "window": 3,
  "sliced": false,
  "covers_parent": true,
  ...
}
```

`sliced: false` means that the memory was short enough to stay whole.
[The MCP page](./mcp-traverse.md#fetch-slice) describes each field. An ID that does not exist, or
that you may not read, gets `404`.

## Links Over Time

```http
POST /api/search/temporal
```

Sibyl keeps the history of the links between entries: when each was recorded, when it was true, and
when something replaced it. `mode` picks what to read:

| Mode        | Answers                                        | Needs       |
| ----------- | ---------------------------------------------- | ----------- |
| `history`   | Which links held at `as_of`, or hold today     | `entity_id` |
| `timeline`  | Every version of this entry's links, over time | `entity_id` |
| `conflicts` | Which links were invalidated or replaced       | -           |

```json
{
  "mode": "history",
  "entity_id": "decision_1f7b35da8d5d",
  "as_of": "2026-12-24"
}
```

| Field             | Type    | Default   | Description                                                     |
| ----------------- | ------- | --------- | --------------------------------------------------------------- |
| `mode`            | string  | `history` |                                                                 |
| `entity_id`       | string  | -         | The entry to ask about                                          |
| `as_of`           | string  | -         | An ISO date or timestamp, for `history`                         |
| `include_expired` | boolean | false     | In `history` without `as_of`, include links that no longer hold |
| `limit`           | integer | 50        | 1 to 200                                                        |

**Response** (`200`):

```json
{
  "mode": "history",
  "entity_id": "decision_1f7b35da8d5d",
  "edges": [
    {
      "id": "rel_pattern_ba58fa50370f_supports_decision_1f7b35da8d5d",
      "name": "SUPPORTS",
      "source_id": "pattern_ba58fa50370f",
      "source_name": "Share one pool per worker",
      "target_id": "decision_1f7b35da8d5d",
      "target_name": "Open the pool once at startup",
      "created_at": "2026-12-23T07:15:04.710045+00:00",
      "expired_at": null,
      "valid_at": null,
      "invalid_at": null,
      "fact": "pattern_ba58fa50370f supports decision_1f7b35da8d5d",
      "is_current": true
    }
  ],
  "total": 1,
  "as_of": "2026-12-24T00:00:00+00:00",
  "message": null
}
```

::: warning Mistakes come back as 200

A missing `entity_id` or an `as_of` that cannot be read returns `200` with no `edges`, and the
explanation in `message`.

:::
