# REST API: Memory

Raw memory capture, context packs, reflection, and memory administration. These endpoints back the
Sibyl memory workspace and the agent memory loop.

## Overview

Sibyl's memory model has three layers exposed over REST:

- **Raw memory** under `/api/memory/raw` stores verbatim content with provenance and scope.
- **Context packs** under `/api/context/pack` compile goal-shaped retrieval for agents.
- **Reflection** under `/api/context/reflect` and `/api/memory/reflection/*` extracts and promotes
  durable memory candidates.

Memory-space administration, audit, inspection, sharing, and source-import status round out the
surface.

**Base URLs:** `/api/memory` and `/api/context`

## Authentication

All endpoints require authentication via:

- JWT access token (cookie or Authorization header)
- API key with `api:read` for reads, `api:write` for writes

## Role Requirements

| Operation group                                                  | Required Roles               |
| ---------------------------------------------------------------- | ---------------------------- |
| Read (recall, context pack, import status)                       | Owner, Admin, Member, Viewer |
| Write (remember, reflect, share preview, promotion, corrections) | Owner, Admin, Member         |
| Admin (memory spaces, audit, inspect)                            | Owner, Admin                 |

## Memory Scopes

Raw memory and reflection candidates carry a memory scope:

```
private, delegated, project, team, organization, shared, public
```

Project, team, and shared scopes require a `scope_key` and an access check against the caller's
permissions.

## Raw Memory Endpoints

### Remember Raw Memory

```http
POST /api/memory/raw
```

Stores verbatim memory before extraction or graph reflection.

**Request Body:**

```json
{
  "title": "SurrealDB write concurrency",
  "raw_content": "The SurrealDB driver serializes websocket queries through a per-client asyncio lock.",
  "source_id": null,
  "memory_scope": "project",
  "scope_key": "proj_abc123",
  "diary": false,
  "agent_id": null,
  "project_id": "proj_abc123",
  "tags": ["surrealdb", "concurrency"],
  "metadata": {},
  "provenance": {},
  "capture_surface": "api"
}
```

**Request Schema:**

| Field             | Type     | Required | Default   | Description                          |
| ----------------- | -------- | -------- | --------- | ------------------------------------ |
| `raw_content`     | string   | Yes      | -         | Verbatim memory (1-500,000 chars)    |
| `title`           | string   | No       | ""        | Human title (max 300 chars)          |
| `source_id`       | string   | No       | -         | Stable provenance ID                 |
| `memory_scope`    | string   | No       | `private` | Retrieval scope                      |
| `scope_key`       | string   | No       | -         | Project/team/shared scope key        |
| `diary`           | boolean  | No       | false     | Store as a private agent diary entry |
| `agent_id`        | string   | No       | -         | Agent identity for diary entries     |
| `project_id`      | string   | No       | -         | Associated project                   |
| `tags`            | string[] | No       | `[]`      | Browse-only metadata                 |
| `metadata`        | object   | No       | `{}`      | Auxiliary metadata                   |
| `provenance`      | object   | No       | `{}`      | Source provenance                    |
| `capture_surface` | string   | No       | `api`     | Capture surface label                |
| `expires_in`      | string   | No       | -         | Retire after a duration like `2h`    |
| `expires_at`      | datetime | No       | -         | Retire at this instant (with offset) |

Set at most one of `expires_in` and `expires_at`, between one minute and 30 days out. The server
stamps the deadline into `metadata.expires_at` (a caller cannot set it through `metadata`), and a
scheduled sweep marks the capture stale with the reason `expired` once it passes. See
[time-boxed team notices](../users/sharing-memory.md#time-boxed-team-notices).

**Response:**

```json
{
  "id": "raw_abc123",
  "organization_id": "org_uuid",
  "source_id": "api:manual",
  "principal_id": "user_uuid",
  "memory_scope": "project",
  "scope_key": "proj_abc123",
  "title": "SurrealDB write concurrency",
  "raw_content": "The SurrealDB driver serializes websocket queries...",
  "tags": ["surrealdb", "concurrency"],
  "metadata": {},
  "provenance": {},
  "capture_surface": "api",
  "captured_at": "2026-05-16T10:00:00Z",
  "created_at": "2026-05-16T10:00:00Z",
  "score": 0.0,
  "policy_reason": "allowed"
}
```

### Recall Raw Memory

```http
POST /api/memory/raw/recall
```

Recalls verbatim memories through scoped retrieval.

**Request Body:**

```json
{
  "query": "surreal concurrency",
  "memory_scope": "project",
  "scope_key": "proj_abc123",
  "diary": false,
  "agent_id": null,
  "project_id": "proj_abc123",
  "limit": 10
}
```

| Field          | Type    | Required | Default   | Description                |
| -------------- | ------- | -------- | --------- | -------------------------- |
| `query`        | string  | Yes      | -         | Full-text recall query     |
| `memory_scope` | string  | No       | `private` | Retrieval scope            |
| `scope_key`    | string  | No       | -         | Scope key                  |
| `diary`        | boolean | No       | false     | Recall agent diary entries |
| `agent_id`     | string  | No       | -         | Agent identity to recall   |
| `project_id`   | string  | No       | -         | Project diary filter       |
| `limit`        | integer | No       | 10        | Maximum memories (1-50)    |

**Response:**

```json
{
  "query": "surreal concurrency",
  "limit": 10,
  "memories": [{ "id": "raw_abc123", "title": "SurrealDB write concurrency", "score": 0.88 }],
  "policy_reason": "allowed"
}
```

## Context Pack Endpoints

### Compile Context Pack

```http
POST /api/context/pack
```

Compiles a structured context pack for an agent goal. This is the REST equivalent of the MCP
[`context`](./mcp-context.md) tool.

**Request Body:**

```json
{
  "goal": "Add refresh-token rotation to the auth service",
  "intent": "build",
  "layer": "recall",
  "domain": null,
  "project": "proj_abc123",
  "agent_id": null,
  "limit": 24,
  "include_related": true,
  "related_limit": 3
}
```

| Field                   | Type    | Required | Default  | Description                                 |
| ----------------------- | ------- | -------- | -------- | ------------------------------------------- |
| `goal`                  | string  | Yes      | -        | Agent goal or user task                     |
| `intent`                | string  | No       | `build`  | How the agent will act                      |
| `layer`                 | string  | No       | `recall` | `wake`, `recall`, or `deep_search`          |
| `domain`                | string  | No       | -        | Domain to bias retrieval                    |
| `project`               | string  | No       | -        | Project ID to scope context                 |
| `agent_id`              | string  | No       | -        | Agent diary identity to include             |
| `limit`                 | integer | No       | 24       | Maximum context items (1-50)                |
| `include_related`       | boolean | No       | true     | Include one-hop related graph context       |
| `related_limit`         | integer | No       | 3        | Related items per context item (0-5)        |
| `audit`                 | boolean | No       | false    | Include full retrieval metadata per item    |
| `record_exposure`       | boolean | No       | true     | Record returned items as exposure signals   |
| `markdown_token_budget` | integer | No       | 4000     | Size rendered markdown (100-32,000 tokens)  |
| `evidence`              | object  | No       | -        | Enhanced source-evidence retrieval controls |

#### Evidence Controls

Setting the optional `evidence` object runs an enhanced source-evidence search alongside context
compilation:

| Field                           | Type     | Default       | Description                                              |
| ------------------------------- | -------- | ------------- | -------------------------------------------------------- |
| `types`                         | string[] | `["session"]` | Entity types to include in the evidence pool             |
| `limit`                         | integer  | 24            | Maximum evidence results (1-50)                          |
| `content_max_chars`             | integer  | 500           | Maximum content characters per evidence result (0-50000) |
| `include_retrieval_diagnostics` | boolean  | false         | Include authorized evidence ranking diagnostics          |
| `retrieval_mode`                | string   | `fast`        | `fast` (one search), `naive` (see below)                 |
| `reserve_distilled_notes`       | boolean  | true          | Reserve a typed lane for distilled operational notes     |

::: warning Removed in Sibyl 1.4

Requests selecting `retrieval_mode=accurate` receive HTTP 422 with migration instructions. Set
`retrieval_mode=fast` or omit the field. Fast and naive behavior remain unchanged. Replay historical
accurate-mode experiments against their pinned pre-1.4 Sibyl version. The retired
`max_results_per_source` and `max_planned_queries` fields are ignored if sent by older clients. The
fast path never used either field.

:::

::: warning `retrieval_mode=naive` is an experiment, not a product mode Selecting `naive` swaps the
whole pack onto the naive-strong control arm: BM25 fulltext plus dense KNN, fused with plain
reciprocal-rank fusion, packed to `char_budget` with no synthesis, no graph traversal, no query
planning, and no coverage ranking. It exists to measure what the full retrieval pipeline is worth
and carries no compatibility promise. The mode governs the pack's own sections as well as the
evidence block, suppresses the related-item walk, and forces `reserve_distilled_notes` off. Evidence
responses stamp `retrieval_arm: naive`. :::

The response is a context pack with `sections`, `total_items`, `usage_metadata`, `usage_hint`, and a
rendered `markdown` field. When evidence retrieval was requested, the response also carries an
`evidence` field containing a search response (`results`, `total`, `graph_count`, `document_count`,
`raw_memory_count`; see [rest-search.md](./rest-search.md)). See [mcp-context.md](./mcp-context.md)
for the full pack schema. Evidence controls are REST-only; the MCP `context` tool does not accept
them.

### Reflect into Memory Candidates

```http
POST /api/context/reflect
```

Reflects raw notes into durable memory candidates. This is the REST equivalent of the MCP
[`reflect`](./mcp-reflect.md) tool.

**Request Body:**

```json
{
  "content": "Session notes: settled on Surreal-native storage, dropped the Postgres sidecar.",
  "source_title": "Storage architecture session",
  "intent": "decide",
  "domain": null,
  "project": "proj_abc123",
  "related_to": null,
  "task_ids": null,
  "active_task": true,
  "persist": false,
  "persist_source": true,
  "persist_review": false,
  "limit": 12
}
```

| Field            | Type     | Required | Default              | Description                                     |
| ---------------- | -------- | -------- | -------------------- | ----------------------------------------------- |
| `content`        | string   | Yes      | -                    | Raw session notes                               |
| `source_title`   | string   | No       | `Session reflection` | Source/session title                            |
| `intent`         | string   | No       | `general`            | Reflection intent                               |
| `domain`         | string   | No       | -                    | Domain for candidates                           |
| `project`        | string   | No       | -                    | Project ID to scope candidates                  |
| `cited_ids`      | string[] | No       | `[]`                 | Context/search IDs that informed the reflection |
| `related_to`     | string[] | No       | -                    | Entity IDs to link persisted candidates         |
| `task_ids`       | string[] | No       | -                    | Task IDs to link persisted output               |
| `active_task`    | boolean  | No       | true                 | Link persisted output to the active doing task  |
| `persist`        | boolean  | No       | false                | Persist candidates into the graph               |
| `persist_source` | boolean  | No       | true                 | Store the raw source notes                      |
| `persist_review` | boolean  | No       | false                | Store output in the raw review queue            |
| `limit`          | integer  | No       | 12                   | Maximum candidates (1-25)                       |

The response is a reflection pack with `candidates`, `total_candidates`, `persisted_count`, and a
rendered `markdown` field. See [mcp-reflect.md](./mcp-reflect.md) for the candidate schema.

## Reflection Promotion Endpoints

| Method | Path                                     | Purpose                                                 |
| ------ | ---------------------------------------- | ------------------------------------------------------- |
| POST   | `/api/memory/reflection/promote`         | Promote a reviewed candidate into native Surreal memory |
| POST   | `/api/memory/reflection/promote/preview` | Preview a promotion without writing                     |
| POST   | `/api/memory/reflection/review/auto`     | Auto-review and promote a single safe candidate         |
| POST   | `/api/memory/reflection/review/drain`    | Bulk auto-review pending candidates                     |

These endpoints drive the reflection dream-cycle: candidates flow into the review queue, then are
promoted automatically (when confident and within policy) or by an operator. Promotion endpoints
require Member-or-higher role.

## Operational Experience Capture

```http
POST /api/memory/experience
```

Retains the validated `OperationalExperience` as canonical JSON before publishing its typed graph
projections. The retained bytes preserve submitted observation strings and reported outcomes; they
are a serialization of the validated payload, not the original HTTP wire bytes. Requires a
Member-or-higher org role plus `project_contributor` on the experience's `project_id`.

Publication can resume after interruption. Retained source observations and current authorization
gate graph reads and deferred writes. Deferred jobs retain the original actor and API-key limits;
revocation or a newer source prevents an older job from publishing. Reported outcomes do not become
verified success evidence.

**Request Body:**

| Field               | Type    | Required | Default | Description                                             |
| ------------------- | ------- | -------- | ------- | ------------------------------------------------------- |
| `experience`        | object  | Yes      | -       | The `OperationalExperience` payload to persist          |
| `defer_embeddings`  | boolean | No       | true    | Persist lexical records first, queue embedding backfill |
| `note_distillation` | boolean | No       | true    | Queue operational note distillation                     |

**Response:** `201 Created` with a write receipt: `source_id`, `manifest_id`, `content_hash`,
`written_entities`, `written_relationships`, `deleted_entities`, `deleted_relationships`,
`retired_entities`, `retired_relationships`, `entity_ids`, `relationship_ids`, and `background_jobs`
(queued embedding-backfill and note-distillation jobs with their job IDs).

Re-submitting a `source_id` bound to another project, or one currently being modified, returns
`409 Conflict`. Rewriting an existing experience created by someone else requires
`project_maintainer`.

Source revisions retain omitted projections as unavailable and report their inventory counts in
`retired_entities` and `retired_relationships`. Owner omission permits later authorized
regeneration; physical deletion or source reincarnation does not. Existing graph-only history gains
retained source provenance only through an authorized matching resubmission, never by reconstructing
missing original evidence.

An optional `Idempotency-Key` binds an exact request retry. Without a key, resubmitting the same
source after an intervening change is a new update. The raw source and graph use separate stores;
source checks prevent partial publication from being treated as current evidence.

### Batch Job Status

```http
POST /api/jobs/status
```

Poll the background jobs returned in `background_jobs` (or any job IDs) with one authenticated
request. The body is `{"job_ids": [...]}` (1-64 IDs, deduplicated). The response maps each job ID to
a status payload (`job_id`, `function`, `status`, `enqueue_time`, `start_time`, `finish_time`,
`result`, `error`); jobs that do not exist or are not visible to the organization come back with
status `not_found`.

## Memory Space Administration

Memory spaces are persisted scope records for owner/admin inspection. All space endpoints require
Owner or Admin role.

| Method | Path                                            | Purpose                               |
| ------ | ----------------------------------------------- | ------------------------------------- |
| GET    | `/api/memory/spaces`                            | List persisted memory spaces          |
| POST   | `/api/memory/spaces`                            | Create a memory-space record          |
| GET    | `/api/memory/spaces/{space_id}`                 | Inspect a space and its memberships   |
| PATCH  | `/api/memory/spaces/{space_id}`                 | Update space metadata or state        |
| POST   | `/api/memory/spaces/{space_id}/members`         | Grant a principal membership          |
| POST   | `/api/memory/spaces/{space_id}/members/preview` | Preview what a principal could recall |

## Inspection, Audit, and Sharing

| Method | Path                                                  | Purpose                                                     |
| ------ | ----------------------------------------------------- | ----------------------------------------------------------- |
| GET    | `/api/memory/audit`                                   | List memory audit events (filterable)                       |
| GET    | `/api/memory/agent-memories`                          | List your own imports of agents' memory files, in any state |
| GET    | `/api/memory/inspect/{source_id}`                     | Inspect a raw memory source and derived records             |
| POST   | `/api/memory/inspect/{source_id}/corrections/preview` | Preview a correction or lifecycle action                    |
| POST   | `/api/memory/inspect/{source_id}/corrections`         | Apply a correction or lifecycle action                      |
| POST   | `/api/memory/share/preview`                           | Preview memory sharing without enabling a share             |
| GET    | `/api/memory/source-imports/{import_id}`              | Get source-safe import progress                             |

Memory corrections support actions such as `delete` and `hide` for lifecycle management. A private
memory answers only to the principal who captured it. A project memory needs `project_contributor`
on its project, and correcting one someone else captured needs `project_maintainer`, the same bar a
graph delete clears; org owners and admins hold it on every project. Every correction action counts,
because each one retires, rewrites, or restores the memory. A refused correction returns
`applied: false` with the reason `project_maintainer_required`. Audit and inspection endpoints
require Owner or Admin role; `source-imports` status is readable by any member.

`GET /api/memory/agent-memories` is what [`sibyl ingest memories`](../cli/ingest.md) reads before it
writes anything. Any member can call it, and it only ever lists memories the caller imported in this
organization:

```json
{
  "user_id": "8c1f...",
  "organization_id": "b7e2...",
  "copies": [
    {
      "id": "5fa59b2f-...",
      "source_id": "agent-memory:4f2a91c03b7e:codex:176d94022feeec7d:unlinked",
      "revision": 3,
      "memory_scope": "private",
      "scope_key": null,
      "project_id": null,
      "retired": null,
      "content_hash": "9f86d081884c7d65...",
      "superseded_by": null,
      "agent_memory": {
        "agent": "codex",
        "file": "memories/memory_summary.md",
        "thread_id": null
      }
    }
  ]
}
```

Copies that recall leaves out are listed too, and `retired` names the reason: `archived`,
`contested`, `deleted`, `hidden`, `redacted`, `sensitive`, `superseded`, or `excluded` when
something else keeps them out. It is `null` while recall returns the copy. No text is returned:
`content_hash` is the SHA-256 of the text without its surrounding whitespace. The hash and the file
are `null` for a redacted or deleted copy, and for one this credential cannot read. `superseded_by`
is the `id` of another listed copy, or `null` when something else replaced it.

## Error Responses

| Status | Cause                                                             |
| ------ | ----------------------------------------------------------------- |
| 400    | Invalid request, or `invalid_memory_space_id`                     |
| 401    | Missing or invalid authentication (`Not authenticated`)           |
| 403    | Insufficient role, project access denied, or memory policy denial |
| 404    | Source, import, or reflection candidate not found                 |
| 422    | Request body validation failed                                    |
| 500    | Memory operation failed                                           |

## Related

- [mcp-context.md](./mcp-context.md) - MCP context tool
- [mcp-remember.md](./mcp-remember.md) - MCP remember tool
- [mcp-reflect.md](./mcp-reflect.md) - MCP reflect tool
- [rest-synthesis.md](./rest-synthesis.md) - Synthesis endpoints
