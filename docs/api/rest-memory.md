# REST API: Memory

Save memories, bring them back for a task, correct them, share them, and manage who can read them.

## Overview

| You want to                                   | Use                                                                     |
| --------------------------------------------- | ----------------------------------------------------------------------- |
| Save something, word for word                 | [`POST /api/memory/raw`](#remember-raw-memory)                          |
| Find saved memories                           | [`POST /api/memory/raw/recall`](#recall-raw-memory)                     |
| Collect everything that matters for a goal    | [`POST /api/context/pack`](#compile-context-pack)                       |
| Turn session notes into proposed memories     | [`POST /api/context/reflect`](#reflect-into-memory-candidates)          |
| Mark a memory wrong, replace it, or delete it | [`POST /api/memory/inspect/{source_id}/corrections`](#correct-a-memory) |
| Say which memories helped                     | [`POST /api/memory/cite`](#cite-memories)                               |
| Let other people read a memory                | [`POST /api/memory/share`](#share-memories)                             |
| Record an agent's run with its evidence       | [`POST /api/memory/experience`](#operational-experience-capture)        |

A **raw memory** is the exact text someone saved, with who saved it and when. Sibyl builds entities
in the knowledge graph from raw memories, and search and context read both.

## Authentication

Send an access token or an [API key](./auth-api-keys.md). A key needs `api:write` for every `POST`
and `PATCH` here. That includes recall, context packs, and reflect, although they only read. A key
with only `api:read` can use the `GET` endpoints.

## Role Requirements

| Operation                                                            | Organization role            |
| -------------------------------------------------------------------- | ---------------------------- |
| Recall, context pack, reflect without saving, history, import status | Owner, admin, member, viewer |
| Remember, cite, correct, share, promote, record an experience        | Owner, admin, member         |
| Memory spaces, audit events, inspect, background jobs                | Owner, admin                 |

Work inside a project also needs a project role: `project_viewer` to read and `project_contributor`
to write. See [Authorization](./auth-authorization.md).

## Memory Scopes

The scope of a memory decides who can read it:

| Scope       | Who can read it                                  | `scope_key`    |
| ----------- | ------------------------------------------------ | -------------- |
| `private`   | Only the person who saved it                     | Leave it out   |
| `project`   | Everyone with access to the project              | Project ID     |
| `team`      | Members of the team                              | Team ID        |
| `delegated` | People and agents who were given that delegation | Delegation key |

The schema also lists `organization`, `shared`, and `public`. Writing to them is refused with
`scope_not_enabled`. [Sharing Memory](../users/sharing-memory.md) helps you choose.

## Raw Memory Endpoints

### Remember Raw Memory

```http
POST /api/memory/raw
```

**Request Body:**

```json
{
  "title": "Session cookies must stay SameSite=Lax",
  "raw_content": "SameSite=Strict broke the return from single sign-on, because the identity provider redirects back from another site.",
  "project_id": "project_abc123",
  "tags": ["auth", "sso"]
}
```

| Field             | Type     | Default                     | Description                                                                            |
| ----------------- | -------- | --------------------------- | -------------------------------------------------------------------------------------- |
| `raw_content`     | string   | Required                    | The memory (1 to 500,000 characters)                                                   |
| `title`           | string   | `""`                        | Up to 300 characters                                                                   |
| `project_id`      | string   | -                           | The project it is about                                                                |
| `memory_scope`    | string   | The project's default scope | See above. Without a project, `private`                                                |
| `scope_key`       | string   | -                           | Needed for `project`, `team`, and `delegated`. Only valid together with `memory_scope` |
| `tags`            | string[] | `[]`                        | For browsing. Tags do not affect ranking                                               |
| `expires_in`      | string   | -                           | Stop using it after a time, such as `30m`, `2h`, or `1d`                               |
| `expires_at`      | datetime | -                           | The same, as a point in time with a UTC offset                                         |
| `diary`           | boolean  | false                       | Save as an [agent diary](#agent-diary-memory) entry                                    |
| `agent_id`        | string   | -                           | The agent whose diary it is                                                            |
| `source_id`       | string   | -                           | Your own ID for where the text came from                                               |
| `metadata`        | object   | `{}`                        | Your own data                                                                          |
| `provenance`      | object   | `{}`                        | Details of the source                                                                  |
| `capture_surface` | string   | `api`                       | Which tool saved it                                                                    |

Give `expires_in` or `expires_at`, not both. The time must be from 1 minute to 30 days away. When it
passes, Sibyl marks the memory out of date with the reason `expired`. See
[time-boxed notices](../users/sharing-memory.md#time-boxed-team-notices).

To retry safely, send an [`Idempotency-Key`](./index.md#idempotent-requests) header.

**Response:**

```json
{
  "id": "5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11",
  "organization_id": "b7e2...",
  "source_id": "api:manual",
  "principal_id": "8c1f...",
  "memory_scope": "project",
  "scope_key": "project_abc123",
  "title": "Session cookies must stay SameSite=Lax",
  "raw_content": "SameSite=Strict broke the return from single sign-on...",
  "tags": ["auth", "sso"],
  "metadata": {},
  "provenance": {},
  "capture_surface": "api",
  "captured_at": "2026-12-16T10:00:00Z",
  "created_at": "2026-12-16T10:00:00Z",
  "score": 0.0,
  "snippet": null,
  "policy_reason": "project_access_verified",
  "scope_resolution": "default_scope_project",
  "revision": 1
}
```

- `principal_id` is the user who saved it.
- `scope_resolution` says why this scope was used when you did not name one.
- `policy_reason` is the rule that allowed the write.
- `mutation_receipt`, left out here, records the write.

### Recall Raw Memory

```http
POST /api/memory/raw/recall
```

Searches the raw memories in one scope. To search everything you can read, use
[Search](./rest-search.md).

**Request Body:**

```json
{
  "query": "sso cookie",
  "memory_scope": "project",
  "scope_key": "project_abc123",
  "limit": 10
}
```

| Field                               | Type     | Default   | Description                           |
| ----------------------------------- | -------- | --------- | ------------------------------------- |
| `query`                             | string   | Required  | What to look for                      |
| `memory_scope`                      | string   | `private` | The scope to search                   |
| `scope_key`                         | string   | -         | Which project, team, or delegation    |
| `limit`                             | integer  | 10        | 1 to 50                               |
| `diary`                             | boolean  | false     | Search an agent diary                 |
| `agent_id`                          | string   | -         | Whose diary                           |
| `project_id`                        | string   | -         | Only diary entries about this project |
| `participants`, `labels`            | string[] | `[]`      | Filters for imported mail             |
| `thread_id`                         | string   | -         | One mail thread                       |
| `occurred_after`, `occurred_before` | datetime | -         | When the event happened               |
| `as_of`                             | datetime | -         | What was known at that time           |

**Response:**

```json
{
  "query": "sso cookie",
  "limit": 10,
  "memories": [
    {
      "id": "5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11",
      "title": "Session cookies must stay SameSite=Lax",
      "score": 0.88
    }
  ],
  "policy_reason": "project_access_verified",
  "source_degraded": false,
  "source_failure_count": 0,
  "source_failures": []
}
```

Each memory has every field from the remember response. This example is shortened.
`source_degraded: true` means part of the search failed, and the list may be incomplete.

### Agent Diary Memory

A diary is a series of private notes that one agent keeps between sessions. Send `diary: true` and
an `agent_id` to write one, and the same two fields to recall it. Diary entries are always `private`
to the user the agent works for.

## Context Pack Endpoints

### Compile Context Pack

```http
POST /api/context/pack
```

Collects what matters for a goal, sorted into sections. [The MCP page](./mcp-context.md) explains
intents, layers, and the response.

**Request Body:**

```json
{
  "goal": "Add refresh-token rotation to the auth service",
  "intent": "build",
  "project": "project_abc123"
}
```

| Field                   | Type    | Default  | Description                                                              |
| ----------------------- | ------- | -------- | ------------------------------------------------------------------------ |
| `goal`                  | string  | Required | What you are trying to do                                                |
| `project`               | string  | -        | Project ID. Without it, the pack reads every project you can access      |
| `intent`                | string  | `build`  | [An intent](./mcp-context.md#intent-values), or `review`                 |
| `layer`                 | string  | `recall` | `wake`, `recall`, or `deep_search`                                       |
| `domain`                | string  | -        | Subject area to favor                                                    |
| `agent_id`              | string  | -        | Also read this agent's diary                                             |
| `limit`                 | integer | 24       | 1 to 50. The [layer](./mcp-context.md#retrieval-layers) can lower it     |
| `include_related`       | boolean | true     | Add linked entities                                                      |
| `related_limit`         | integer | 3        | Links per item, 0 to 5                                                   |
| `markdown_token_budget` | integer | 4000     | Rough size of `markdown`, 100 to 32,000 tokens. `null` removes the limit |
| `audit`                 | boolean | false    | Return all metadata for each item                                        |
| `record_exposure`       | boolean | true     | Remember that these items were shown. Sibyl uses this when it ranks      |
| `evidence`              | object  | -        | Also run a search for source passages. See below                         |

#### Evidence Controls

`evidence` runs a second search and returns its results next to the pack, in an `evidence` field
shaped like a [search response](./rest-search.md). Use it when you need long passages of the
original text. The pack's own sections then leave out documents.

| Field                           | Type     | Default       | Description                                                                           |
| ------------------------------- | -------- | ------------- | ------------------------------------------------------------------------------------- |
| `types`                         | string[] | `["session"]` | Entity types to search                                                                |
| `limit`                         | integer  | 24            | 1 to 50 results                                                                       |
| `content_max_chars`             | integer  | 500           | Text per result, up to 50,000 characters                                              |
| `char_budget`                   | integer  | -             | Limit the total text instead of the number of results (1 to 500,000 characters)       |
| `include_retrieval_diagnostics` | boolean  | false         | Explain the ranking                                                                   |
| `reserve_distilled_notes`       | boolean  | true          | Keep room for notes made from [recorded experiences](#operational-experience-capture) |
| `operational_note_dedupe_mode`  | string   | `source`      | One note per `source`, or per `source_kind`: one of each kind                         |
| `operational_note_lane_mode`    | string   | `reserved`    | `additive` adds the notes on top of the results. Needs `char_budget`                  |
| `retrieval_mode`                | string   | `fast`        | `fast`, or `naive` for measurements                                                   |
| `knn_type_overfetch`            | integer  | 0             | 0 to 32. Look at more candidates when `types` finds too few                           |

`retrieval_mode: "naive"` is for experiments. It runs a plain keyword and vector search for the
whole pack, so you can measure what Sibyl's ranking adds. It may change or disappear. It does not
work with `knn_type_overfetch` or the two `operational_note` fields.

`retrieval_mode: "accurate"` was removed in Sibyl 1.4 and returns `422`. Use `fast`.

### Reflect into Memory Candidates

```http
POST /api/context/reflect
```

Splits session notes into proposed memories. [The MCP page](./mcp-reflect.md) explains how, and
defines the response.

**Request Body:**

```json
{
  "content": "Decided to store sessions in SurrealDB. Next: migrate the cache.",
  "source_title": "Storage session",
  "project": "project_abc123",
  "persist": true,
  "persist_review": true
}
```

| Field            | Type     | Default              | Description                                             |
| ---------------- | -------- | -------------------- | ------------------------------------------------------- |
| `content`        | string   | Required             | Your notes                                              |
| `source_title`   | string   | `Session reflection` | A title for them                                        |
| `project`        | string   | -                    | Project ID                                              |
| `intent`         | string   | `general`            | Recorded with the proposals. Does not change the result |
| `domain`         | string   | -                    | Subject area                                            |
| `limit`          | integer  | 12                   | 1 to 25 proposals                                       |
| `persist`        | boolean  | false                | Save the proposals. Without it, nothing is saved        |
| `persist_review` | boolean  | false                | Save them in the review queue, not as finished memories |
| `persist_source` | boolean  | true                 | When saving, also save your notes                       |
| `related_to`     | string[] | -                    | IDs to link to the saved memories                       |
| `task_ids`       | string[] | -                    | Tasks to link                                           |
| `active_task`    | boolean  | true                 | When saving, link the project's one task in `doing`     |
| `cited_ids`      | string[] | `[]`                 | Up to 100 memories that helped                          |

## Reflection Promotion Endpoints

Saved proposals wait in a review queue. Promoting one makes it a finished memory that search can
find. A nightly job, the [dream cycle](../guide/memory-loop.md#the-reflection-dream-cycle), promotes
the ones it is confident about. These endpoints do the same by hand:

| Method | Path                                     | Does                                                           |
| ------ | ---------------------------------------- | -------------------------------------------------------------- |
| POST   | `/api/memory/reflection/promote/preview` | Shows what promoting one would do                              |
| POST   | `/api/memory/reflection/promote`         | Promotes one                                                   |
| POST   | `/api/memory/reflection/review/auto`     | Promotes one if it passes the automatic checks                 |
| POST   | `/api/memory/reflection/review/drain`    | Runs the automatic checks on many                              |
| POST   | `/api/memory/promote/preview`            | Shows what promoting a proposal or an imported memory would do |
| POST   | `/api/memory/promote`                    | Promotes a proposal or an imported memory                      |

The first three and the last two take a `candidate_id`, which is the ID of the proposal or imported
memory. All of them accept `promote_to_scope`, `promote_to_scope_key`, `project`, `domain`, and
`related_to`.

`auto` and `drain` also accept `dry_run` and `confidence_threshold` (0 to 1). `drain` starts with
`dry_run: true`, so send `false` to change anything. It takes a `limit` of 1 to 200 (default 50),
and `archive_exceptions: true` archives the proposals that fail the checks.

## Correct a Memory

```http
POST /api/memory/inspect/{source_id}/corrections
```

`source_id` is the ID of the raw memory. Add `/preview` to the path to see the effect first.

```json
{
  "action": "mark_stale",
  "reason": "We moved to PKCE in December"
}
```

| `action`         | Effect                                                                                       |
| ---------------- | -------------------------------------------------------------------------------------------- |
| `mark_stale`     | It was true once and is not any more                                                         |
| `mark_wrong`     | It was never right                                                                           |
| `supersede`      | Another memory replaces it. Name that one in `replacement_source_id`                         |
| `mark_duplicate` | It repeats another memory. Name that one in `duplicate_of_source_id`                         |
| `revise`         | Replaces the text with `revised_content` (up to 1,048,576 characters)                        |
| `hide`           | Keeps it out of searches                                                                     |
| `mark_sensitive` | Flags it as sensitive                                                                        |
| `restore`        | Brings back a memory that an earlier correction retired                                      |
| `redact`         | Hides the text from everyone. The server keeps it, and `restore` brings it back              |
| `delete`         | Takes it out of recall and hides the text. The server keeps it, and `restore` brings it back |

`reason` can have up to 2,000 characters. Send `expected_revision` to refuse the change with `409`
if the memory has changed since you read it. An `Idempotency-Key` header makes a retry safe.

**Who can correct what:**

- A private memory: only the person who saved it.
- A project memory you saved: you need `project_contributor`.
- A project memory someone else saved: you need `project_maintainer`. Organization owners and admins
  have it on every project.

A refused correction answers `200` with `applied: false` and a `reason` such as
`project_maintainer_required`, so check `applied`. The response also lists `affected_source_ids` and
`affected_derived_ids`, and says whether the change is `reversible`.

## Cite Memories

```http
POST /api/memory/cite
```

Tells Sibyl which memories helped with an answer, or misled it. Sibyl ranks helpful memories higher
later, and misleading ones lower.

```json
{
  "cited_ids": ["decision_abc123"],
  "project_id": "project_abc123",
  "misled": false
}
```

`cited_ids` takes 1 to 100 IDs. Set `misled` to `true` when they led you wrong.

## Share Memories

```http
POST /api/memory/share
```

Copies memories into a wider scope. The originals stay as they are.

```json
{
  "source_ids": ["5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11"],
  "target_scope": "project",
  "target_scope_key": "project_abc123"
}
```

The response has `applied`, `reason`, and `promoted_ids`, the IDs of the shared copies. It sorts
your `source_ids` into visible, denied, and missing. `POST /api/memory/share/preview` takes the same
body and changes nothing.

## Inspection and Audit

| Method | Path                                     | Does                                                                 |
| ------ | ---------------------------------------- | -------------------------------------------------------------------- |
| GET    | `/api/memory/inspect/{source_id}`        | One raw memory: its state, corrections, and what was made from it    |
| GET    | `/api/memory/blame/{source_id}`          | Its history: every revision, what it came from, and what replaced it |
| GET    | `/api/memory/audit`                      | Who read, wrote, or changed memories                                 |
| GET    | `/api/memory/source-imports/{import_id}` | Progress of an import, without its content                           |
| GET    | `/api/memory/agent-memories`             | The agent memory files you imported                                  |

`inspect` and `audit` need the owner or admin role. `inspect` hides the text of a memory you may not
read. Anyone who can read a memory can ask for its `blame`.

`audit` filters by `action`, `actor_user_id`, `source_id`, `derived_id`, `memory_scope`,
`project_id`, and `policy_allowed`, with a `limit` of 1 to 200 (default 50).

### Imported Agent Memories

[`sibyl ingest memories`](../cli/ingest.md) copies the memory files that coding agents keep on your
machine into Sibyl. It calls `GET /api/memory/agent-memories` first, to see what is already there.
The endpoint lists only what you imported in this organization:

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

- `retired` is `null` while recall returns the copy. Otherwise it says why not: `archived`,
  `contested`, `deleted`, `hidden`, `redacted`, `sensitive`, `superseded`, or `excluded` for any
  other reason.
- `content_hash` is the SHA-256 of the text without its surrounding whitespace. The text itself is
  not returned.
- `content_hash` and the file are `null` for a redacted or deleted copy, and for one your credential
  cannot read.
- `superseded_by` is the `id` of another copy in the list, or `null` when something else replaced
  it.

## Operational Experience Capture

```http
POST /api/memory/experience
```

Records one run of an agent: its goal, each thing it observed, what it did, and how it ended. Sibyl
keeps the original and builds searchable entities from it. Tools that run agents use this endpoint.
To save a lesson yourself, use [remember](#remember-raw-memory).

You need `project_contributor` on the project.

```json
{
  "experience": {
    "source_id": "run-2026-12-16-001",
    "project_id": "project_abc123",
    "goal": "Find why the nightly import stalls",
    "outcome": "Fixed by adding resumable jobs",
    "observations": [
      {
        "id": "step-1",
        "ordinal": 0,
        "action": "Read the worker log",
        "evidence": [{ "id": "log", "content": "import timed out after 3600s" }]
      }
    ]
  }
}
```

| Field               | Type    | Default  | Description                                                                 |
| ------------------- | ------- | -------- | --------------------------------------------------------------------------- |
| `experience`        | object  | Required | The run. `source_id`, `project_id`, `goal`, and `observations` are required |
| `defer_embeddings`  | boolean | true     | Return before search by meaning is ready. Search by word works at once      |
| `note_distillation` | boolean | true     | Also write short notes about the run, in the background                     |

A run can have up to 1,024 observations. Each needs an `id`, an `ordinal` that gives its place in
the order, and at least one piece of `evidence`. `/api/openapi.json` has every field and limit.

**Response:** `201 Created` with `source_id`, `manifest_id`, `content_hash`, the IDs of the entities
and relationships, counts of what was written, deleted, and retired, and `background_jobs`.

**Sending a run again.** The same `source_id` updates the run:

- Parts you leave out are retired: search stops returning them, and they come back if you send them
  again.
- You need `project_maintainer` to change a run that someone else recorded.
- `409` means the `source_id` belongs to another project, or the run is being written right now.
- To repeat a request without creating a newer version, send an `Idempotency-Key`.

`outcome` is what the agent reported. Sibyl does not treat it as proof that the run succeeded.

The background jobs run with your permissions. If you lose access, or a newer version arrives first,
they do not publish.

### Batch Job Status

```http
POST /api/jobs/status
```

Checks up to 64 background jobs in one request. You need the owner or admin role.

```json
{ "job_ids": ["job_1", "job_2"] }
```

```json
{
  "jobs": {
    "job_1": {
      "job_id": "job_1",
      "function": "backfill_entity_embeddings",
      "status": "complete",
      "enqueue_time": "2026-12-16T10:00:00Z",
      "start_time": "2026-12-16T10:00:01Z",
      "finish_time": "2026-12-16T10:00:09Z",
      "result": {},
      "error": null
    },
    "job_2": { "job_id": "job_2", "status": "not_found" }
  }
}
```

A job that does not exist, or belongs to another organization, has the status `not_found`.
`GET /api/jobs/{job_id}` returns one job, and `GET /api/jobs` lists them.

## Memory Space Administration

A memory space is a record of a scope, with a name and a list of members. Administrators use spaces
to see and limit what a person or an agent can recall. They need the owner or admin role.

| Method | Path                                            | Does                                                                                  |
| ------ | ----------------------------------------------- | ------------------------------------------------------------------------------------- |
| GET    | `/api/memory/spaces`                            | Lists spaces                                                                          |
| POST   | `/api/memory/spaces`                            | Creates one                                                                           |
| GET    | `/api/memory/spaces/{space_id}`                 | Returns one, with its members                                                         |
| PATCH  | `/api/memory/spaces/{space_id}`                 | Changes its name, description, or metadata, or sets `state` to `active` or `disabled` |
| POST   | `/api/memory/spaces/{space_id}/members`         | Adds a member                                                                         |
| POST   | `/api/memory/spaces/{space_id}/members/preview` | Shows what someone could recall                                                       |

To create a space, send `name` (required), `memory_scope` (default `private`), `scope_key`,
`description`, and `metadata`.

To add a member, send `principal_type` and `principal_id`, which name the person or agent, and
optionally `role` (default `reader`), `permissions`, and `expires_at`.

To preview, send `target_principal_id` and `target_principal_type` (`user`, `agent`, or
`delegated`). You can name up to 25 more spaces in `additional_space_ids`.

## Error Responses

| Status | Cause                                                                                                          |
| ------ | -------------------------------------------------------------------------------------------------------------- |
| 400    | The request is invalid: `missing_scope_key`, `invalid_memory_space_id`, or a diary entry without an `agent_id` |
| 401    | No valid credential, or `principal_mismatch`                                                                   |
| 403    | You lack a role or access to the scope, or `scope_not_enabled`                                                 |
| 404    | The memory, import, or proposal does not exist, or you cannot see it                                           |
| 409    | `revision_conflict`: the memory has changed since `expected_revision`                                          |
| 422    | A field is missing or invalid                                                                                  |
| 429    | `recall_concurrency_limit_exceeded`: too many context and recall calls of yours are running                    |

By default you can run three context and recall calls at once. Others wait up to 30 seconds, then
get `429`. Organization owners have no limit.

## Related

- [mcp-context.md](./mcp-context.md) - Context packs over MCP
- [mcp-remember.md](./mcp-remember.md) - Saving over MCP
- [mcp-reflect.md](./mcp-reflect.md) - Reflecting over MCP
- [rest-search.md](./rest-search.md) - Search everything you can read
