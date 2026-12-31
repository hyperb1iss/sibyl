# Memory

Save memories, collect the ones that matter for a task, correct them, and share them. A **raw
memory** is the exact text someone saved, with who saved it and when. Sibyl builds entries in the
knowledge graph from raw memories, and search and context read both.

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me
AUTH="Authorization: Bearer $TOKEN"
JSON="Content-Type: application/json"

# Save a memory, and keep its ID
MEMORY=$(curl -s "$SERVER/api/memory/raw" -H "$AUTH" -H "$JSON" \
  -d '{
    "title": "Session cookies must stay SameSite=Lax",
    "raw_content": "SameSite=Strict broke the return from single sign-on."
  }' | jq -r .id)

# Collect what matters for a goal, as Markdown you can put in a prompt
curl -s "$SERVER/api/context/pack" -H "$AUTH" -H "$JSON" \
  -d '{"goal": "Change how session cookies work"}' | jq -r .markdown

# Say that the memory helped
curl -s "$SERVER/api/memory/cite" -H "$AUTH" -H "$JSON" \
  -d "{\"cited_ids\": [\"raw_memory:$MEMORY\"]}"

# Mark it out of date
curl -s "$SERVER/api/memory/inspect/$MEMORY/corrections" -H "$AUTH" -H "$JSON" \
  -d '{"action": "mark_stale", "reason": "We moved to tokens"}'
```

| You want to                                   | Use                                                                     | Organization role          |
| --------------------------------------------- | ----------------------------------------------------------------------- | -------------------------- |
| Save something, word for word                 | [`POST /api/memory/raw`](#remember-raw-memory)                          | Owner, admin, member       |
| Find saved memories                           | [`POST /api/memory/raw/recall`](#recall-raw-memory)                     | Any                        |
| Collect everything that matters for a goal    | [`POST /api/context/pack`](#compile-context-pack)                       | Any                        |
| Turn session notes into proposed memories     | [`POST /api/context/reflect`](#reflect-into-memory-candidates)          | Any. Saving needs a writer |
| Mark a memory wrong, replace it, or delete it | [`POST /api/memory/inspect/{source_id}/corrections`](#correct-a-memory) | Owner, admin, member       |
| Say which memories helped                     | [`POST /api/memory/cite`](#cite-memories)                               | Owner, admin, member       |
| Let other people read a memory                | [`POST /api/memory/share`](#share-memories)                             | Owner, admin, member       |
| See a memory's history, or who used it        | [Inspection and audit](#inspection-and-audit)                           | Owner, admin, mostly       |
| Record an agent's run with its evidence       | [`POST /api/memory/experience`](#operational-experience-capture)        | Owner, admin, member       |

An [API key](./auth-api-keys.md) needs `api:write` for every `POST` and `PATCH` here, including
recall, context, and reflect, which only read. Work inside a project also needs `project_viewer` to
read and `project_contributor` to write.

::: warning Check the answer, not only the status

Correct, share, and promote answer `200` even when they refuse. Look at `applied` or `success`, and
at `reason`.

:::

## Memory Scopes

The scope of a memory decides who can read it. [Sharing Memory](../guide/sharing-memory.md) helps
you choose.

| Scope       | Who can read it                                                                        | `scope_key`    |
| ----------- | -------------------------------------------------------------------------------------- | -------------- |
| `private`   | The person who saved it. The organization's owners and whoever runs the server can too | Leave it out   |
| `project`   | Everyone with access to the project                                                    | Project ID     |
| `team`      | Members of the team                                                                    | Team ID        |
| `delegated` | People and agents who were given that delegation                                       | Delegation key |

A shared scope without its key gets `400` `missing_scope_key`. The schema also lists `organization`,
`shared`, and `public`. They are refused with `403` `scope_not_enabled`. The server itself stores
the documents of [sources](../guide/sources.md) with the scope `organization`, and every member can
read them.

## Remember Raw Memory

```http
POST /api/memory/raw
```

```json
{
  "title": "Session cookies must stay SameSite=Lax",
  "raw_content": "SameSite=Strict broke the return from single sign-on.",
  "project_id": "project_ff36e7926972",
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
| `expires_in`      | string   | -                           | Stop using it after a time, such as `30m`, `2h`, `1d`, or `1w`. `never` removes an end |
| `expires_at`      | datetime | -                           | The same, as a point in time with a UTC offset                                         |
| `diary`           | boolean  | false                       | Save as an [agent diary](#agent-diary-memory) entry                                    |
| `agent_id`        | string   | -                           | The agent whose diary it is                                                            |
| `source_id`       | string   | -                           | Your own ID for where the text came from                                               |
| `metadata`        | object   | `{}`                        | Your own data. A key named `metadata` inside it answers `422`                          |
| `provenance`      | object   | `{}`                        | Details of the source                                                                  |
| `capture_surface` | string   | `api`                       | Which tool saved it                                                                    |

A `project` memory belongs to one project. If `scope_key` names a different one than `project_id`,
or than a `project_id` in `metadata`, the answer is `400` `project_scope_key_mismatch` and nothing
is saved.

Give `expires_in` or `expires_at`, not both. The time must be from 1 minute to 30 days away. When it
passes, Sibyl marks the memory out of date with the reason `expired`. See
[time-boxed notices](../guide/sharing-memory.md#time-boxed-team-notices).

`sibyl remember` sends this request first, and then
[saves the entry](./rest-entities.md#create-entity) that shows the text. If the title already has a
temporary entry and you name no end, the new text gets the end of the one before. The answer has it
in `metadata.expires_at`.

**Response** (`200`):

```json
{
  "id": "ceff30f0-0f5b-4bee-a097-0130d01cc7bc",
  "organization_id": "3d334a3b-dcee-4c80-93cc-1b81d9377182",
  "source_id": "api:manual",
  "principal_id": "dc3f92ac-0bd0-4cdf-b884-27a179d16825",
  "memory_scope": "private",
  "scope_key": null,
  "title": "Session cookies must stay SameSite=Lax",
  "raw_content": "SameSite=Strict broke the return from single sign-on.",
  "tags": ["auth", "sso"],
  "metadata": {},
  "provenance": {},
  "capture_surface": "api",
  "captured_at": "2026-12-23T07:14:50.356084Z",
  "created_at": "2026-12-23T07:14:50.356084Z",
  "score": 0.0,
  "snippet": "SameSite=Strict broke the return from single sign-on.",
  "policy_reason": "same_scope_write_allowed",
  "scope_resolution": "default_scope_project_private",
  "revision": 1,
  "mutation_receipt": { "applied": true, "revision": 1, ... }
}
```

- `principal_id` is the user who saved it.
- `scope_resolution` says why this scope was used when you did not name one. Here, the project's
  default scope is private. `stored_entry_keeps_scope` is only for `sibyl remember`, see below.
- `policy_reason` is the rule that allowed the write.

To retry safely, send an [`Idempotency-Key`](./index.md#retries) header.

`sibyl remember` saves its text here first, and then the [entity](./rest-entities.md#create-entity)
that is made from it, with the scope that it got back. So for a request from the CLI, the server
first checks that you can write to the `project_id` in `metadata`, and then looks at the entity that
has this title. Without a `memory_scope`, the text gets the scope of that entity. You get `409`
`constraint_violation` when the text would be private and others read that entity, when you name a
scope that would take it from them, or when the title belongs to an entity that you can't change.
Nothing is saved when either check refuses.

### Agent Diary Memory

A diary is a series of private notes that one agent keeps between sessions. Send `diary: true` and
an `agent_id` to write one, and the same two fields to recall it. Diary entries are always `private`
to the user the agent works for. Without an `agent_id`, a diary entry gets `400`.

## Recall Raw Memory

```http
POST /api/memory/raw/recall
```

Searches the raw memories in one scope. To search everything you can read, use
[Search](./rest-search.md).

```json
{
  "query": "single sign-on",
  "memory_scope": "project",
  "scope_key": "project_ff36e7926972"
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

**Response** (`200`), where each memory has every field from [remember](#remember-raw-memory):

```json
{
  "query": "single sign-on",
  "memories": [
    {
      "id": "ceff30f0-0f5b-4bee-a097-0130d01cc7bc",
      "title": "Session cookies must stay SameSite=Lax",
      "score": 0.4,
      "snippet": "SameSite=Strict broke the return from <mark>single</mark> sign-on.",
      ...
    }
  ],
  "limit": 10,
  "policy_reason": "project_access_verified",
  "source_degraded": false,
  "source_failure_count": 0,
  "source_failures": []
}
```

`source_degraded: true` means that part of the search failed, and the list may be incomplete.

A text is left out once its author remembers the same title with another one that all of its readers
can read, and while an entry that you can read [supersedes](./mcp-add.md#links) the one made from
it. When the server can't look that up, you get such texts too, and `source_failures` names
`replaced_texts`. Set `as_of` to get what was known at an earlier time, also when it was replaced
since, but not when it was deleted.

## Compile Context Pack

```http
POST /api/context/pack
```

Collects what matters for a goal, sorted into sections. [The MCP page](./mcp-context.md) explains
the intents and layers.

```json
{
  "goal": "Change how session cookies work",
  "intent": "build",
  "project": "project_ff36e7926972"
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
| `knn_type_overfetch`    | integer | 0        | Tuning for vector search, 0 to 32. Leave at 0 unless you are measuring   |
| `evidence`              | object  | -        | Also run a search for source passages. See below                         |

**Response** (`200`):

```json
{
  "goal": "Change how session cookies work",
  "intent": "build",
  "layer": "recall",
  "query": "Change how session cookies work",
  "domain": null,
  "project": "project_ff36e7926972",
  "scope": "project",
  "sections": [
    {
      "facet": "recent_memory",
      "title": "Recent Memory",
      "items": [
        {
          "id": "raw_memory:ceff30f0-0f5b-4bee-a097-0130d01cc7bc",
          "type": "raw_memory",
          "name": "Session cookies must stay SameSite=Lax",
          "content": "SameSite=Strict broke the return from single sign-on.",
          "score": 0.03,
          "facet": "recent_memory",
          "reason": "raw memory matched the goal and preserves verbatim source context",
          "source": "api:manual",
          "related": [],
          "source_revision": 1,
          ...
        }
      ]
    }
  ],
  "total_items": 1,
  "markdown": "# Sibyl Context Pack: Change how session cookies work\nIntent: build\n...",
  "evidence": null,
  ...
}
```

`markdown` holds the whole pack, ready for a prompt. `render_receipt`, left out here, lists which
items made it into the text and where each one starts.

### Evidence Controls

`evidence` runs a second search and returns its results next to the pack, in an `evidence` field
shaped like a [search response](./rest-search.md#search-by-meaning). Use it when you need long
passages of the original text. The pack's own sections then leave out documents.

| Field               | Type     | Default       | Description                                                    |
| ------------------- | -------- | ------------- | -------------------------------------------------------------- |
| `types`             | string[] | `["session"]` | Entity types to search                                         |
| `limit`             | integer  | 24            | 1 to 50 results                                                |
| `content_max_chars` | integer  | 500           | Text per result, up to 50,000 characters                       |
| `char_budget`       | integer  | -             | Limit the total text, not the number of results (1 to 500,000) |

The other fields tune the ranking or measure it, and `/api/docs` describes them. One of them,
`retrieval_mode: "naive"`, is an experiment that may change or disappear.

## Reflect into Memory Candidates

```http
POST /api/context/reflect
```

Splits session notes into proposed memories. [The MCP page](./mcp-reflect.md) explains how.

```json
{
  "content": "We decided to keep SameSite=Lax. Next: write a test for the redirect.",
  "source_title": "Cookie session",
  "project": "project_ff36e7926972",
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
| `cited_ids`      | string[] | `[]`                 | Up to 100 memories that helped. Not for viewers         |

What you save gets the scope of a [new memory](#remember-raw-memory) that names none, and takes the
same access. If you can't write in that scope, you get `403` and nothing is saved.

**Response** (`200`):

```json
{
  "source_title": "Cookie session",
  "source_id": "706d3c9f-53d8-4636-a2dd-23f160de078f",
  "intent": "general",
  "project": "project_ff36e7926972",
  "candidates": [
    {
      "kind": "decision",
      "title": "Decision: We decided to keep SameSite=Lax.",
      "content": "We decided to keep SameSite=Lax.",
      "reason": "captures a choice or direction future agents should preserve",
      "confidence": 0.86,
      "tags": ["reflection", "decision"],
      "review_state": "pending",
      "persisted_id": "cf89144e-d957-46c7-b6bc-9c84e2abca1b",
      ...
    }
  ],
  "total_candidates": 1,
  "persisted_count": 1,
  "markdown": "# Sibyl Reflection: Cookie session\n...",
  ...
}
```

### Promote a Proposal

```http
POST /api/memory/reflection/promote
```

Proposals saved with `persist_review` wait in a review queue. Promoting one makes it a finished
memory that search can find. A nightly job, the [dream cycle](../guide/memory-loop.md), promotes the
ones it is confident about, and this endpoint does the same by hand.

```json
{
  "candidate_id": "cf89144e-d957-46c7-b6bc-9c84e2abca1b",
  "promote_to_scope": "project",
  "promote_to_scope_key": "project_ff36e7926972"
}
```

`candidate_id` is the proposal's `persisted_id`. Always send `promote_to_scope`, or the promotion is
refused with the reason `missing_promote_to_scope`. You can also send `project`, `domain`, and
`related_to`.

**Response** (`200`):

```json
{
  "success": true,
  "candidate_id": "cf89144e-d957-46c7-b6bc-9c84e2abca1b",
  "promoted_id": "decision_v3_bf4ce29485a15aac1b3685139289892cb40327aeb241fe906a5970e1ed223f59",
  "reason": "promoted",
  "review_state": "promoted",
  "memory_scope": "project",
  "scope_key": "project_ff36e7926972",
  ...
}
```

These take the same fields:

| Endpoint                                      | Does                                                             |
| --------------------------------------------- | ---------------------------------------------------------------- |
| `POST /api/memory/reflection/promote/preview` | Shows what promoting would do                                    |
| `POST /api/memory/reflection/review/auto`     | Promotes one if it passes the automatic checks                   |
| `POST /api/memory/reflection/review/drain`    | Runs the automatic checks on many. Takes no `candidate_id`       |
| `POST /api/memory/promote`                    | Promotes a proposal or an imported memory. Also has a `/preview` |

`auto` and `drain` also accept `dry_run` and `confidence_threshold` (0 to 1). `drain` starts with
`dry_run: true`, so send `false` to change anything. It takes a `limit` of 1 to 200 (default 50),
and `archive_exceptions: true` archives the duplicate and outdated proposals it finds.

## Correct a Memory

```http
POST /api/memory/inspect/{source_id}/corrections
```

`source_id` is the ID of the raw memory. Add `/preview` to the path to see the effect first.

```json
{
  "action": "mark_stale",
  "reason": "We moved to tokens",
  "expected_revision": 1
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
| `restore`        | Brings back a memory that an earlier correction hid. Its text stays as it is                 |
| `redact`         | Hides the text. The server keeps it, and `restore` brings it back                            |
| `delete`         | Takes it out of recall and hides the text. The server keeps it, and `restore` brings it back |

`redact` and `delete` also apply to the texts that the memory's entry had before, when its author
had saved the title several times for the same readers. `restore` brings those back too. A copy that
was shared is a memory of its own, and is deleted by its own ID.

`reason` can have up to 2,000 characters. `expected_revision` and an `Idempotency-Key` header are
optional.

After a `revise`, the memory's own entry has the new text, and the same people find it under the
same ID. The names and facts that Sibyl drew from the old text leave with it, and a job draws new
ones from the new text. These stay hidden:

- The memory's own entry, if somebody edited it who may not correct the memory, or moved it to
  people who can't read the memory. An entry that anybody edited on version 1.8.0 or earlier counts
  too, because those edits never reached the memory. It stays as it is, because that text is nowhere
  else. To show the new one to the readers of the memory, share the memory with the scope that it
  has, also when that is `private`.
- Copies that were promoted or shared. Sharing the memory again publishes the new text, so a person
  decides who can read it.
- Every entry of the memory, if the new text is longer than the 50,000 characters that an entry can
  have. Revise the memory to a shorter one.

`recall_impact` then lists the ones you may read in `outdated_entity_ids`, and `note` says what to
do with [`POST /api/memory/share`](#share-memories). For the memory's own entry it has every field
filled in: `source_ids`, `target_scope` and `target_scope_key`. For copies you choose the last two.
`command_note` says the same with the `sibyl` command. The preview has all of this before anything
changes.

`restore` brings back the memory and its own entry. Copies that were promoted or shared stay hidden
until you [share the memory](#share-memories) again.

If no correction hides the memory, `restore` changes nothing. The response has `"applied": false`
and the `reason` `nothing_to_restore`.

When the server could not change every entry made from the memory, `recall_impact` has
`"propagation_complete": false` and `"partially_applied": true`. The memory changed, but those
entries can still turn up in search, or be missing from it after a `restore` or a `revise`. The
server finishes the correction by itself, usually within a minute, and tries again every ten minutes
if that fails. You don't have to send it again. Entries in `refused_entity_ids` are ones that you
may not change, and they stay as they are.

Whoever saved the memory with the CLI has a private copy, which `redact` and `delete` do not reach.
See [Captures](./rest-entities.md#captures).

**Response** (`200`):

```json
{
  "allowed": true,
  "applied": true,
  "source_id": "ceff30f0-0f5b-4bee-a097-0130d01cc7bc",
  "action": "mark_stale",
  "reason": "We moved to tokens",
  "target_lifecycle_state": "contested",
  "affected_source_ids": ["ceff30f0-0f5b-4bee-a097-0130d01cc7bc"],
  "affected_derived_ids": [],
  "reversible": true,
  "recall_impact": { "excluded_from_recall": true, ... },
  "revision": 2,
  ...
}
```

| Answer                          | Cause                                                                          |
| ------------------------------- | ------------------------------------------------------------------------------ |
| `200` with `applied: false`     | Refused. `reason` says why, such as `project_maintainer_required`              |
| `404` `memory_source_not_found` | No such memory, or you may not see it                                          |
| `409` `revision_conflict`       | It has changed since `expected_revision`. `details.actual` is the new revision |

### Who can correct what

- A private memory: only the person who saved it.
- A project memory you saved: you need `project_contributor`.
- A project memory someone else saved: you need `project_maintainer`. Organization owners and admins
  have it on every project.

`supersede` and `mark_duplicate` take the memory out of recall for everyone. So whoever can read it
has to be able to read the other one too: name a memory with the same scope and project. Otherwise
`reason` is `replacement_source_has_fewer_readers` or `duplicate_source_has_fewer_readers`, and
nothing changes. For a memory that is private to you, any memory that you can read will do.

The mark also stays until somebody restores the memory. So the other one can't have an expiry, nor
be made from a memory that has one: `reason` is then `replacement_source_runs_out` or
`duplicate_source_runs_out`. Link the two instead, with [`supersedes:`](./mcp-add.md#links) in
`related_to`. The link ends when the new one expires.

## Cite Memories

```http
POST /api/memory/cite
```

Tells Sibyl which memories helped with an answer, or misled it. Sibyl ranks helpful memories higher
later, and misleading ones lower.

```json
{
  "cited_ids": ["raw_memory:ceff30f0-0f5b-4bee-a097-0130d01cc7bc", "decision_1f7b35da8d5d"],
  "project_id": "project_ff36e7926972",
  "misled": false
}
```

`cited_ids` takes 1 to 100 IDs, as search and context return them, or the bare ID that a raw memory
got when it was saved. Set `misled` to `true` when they led you wrong.

**Response** (`200`):

```json
{
  "cited_ids": ["raw_memory:ceff30f0-0f5b-4bee-a097-0130d01cc7bc", "decision_1f7b35da8d5d"],
  "usage": { "cited_count": 2, "stamped_count": 2, "excluded_count": 0, "exclusions": [], ... }
}
```

An ID that Sibyl cannot find is not an error, and neither is one you may not read. Both are listed
in `exclusions` with the reason `stamp_target_missing`, and neither is counted.

## Share Memories

```http
POST /api/memory/share
```

Copies memories into a wider scope. The originals stay as they are.

```json
{
  "source_ids": ["ceff30f0-0f5b-4bee-a097-0130d01cc7bc"],
  "target_scope": "project",
  "target_scope_key": "project_ff36e7926972"
}
```

**Response** (`200`):

```json
{
  "applied": true,
  "reason": "shared",
  "target_scope": "project",
  "target_scope_key": "project_ff36e7926972",
  "source_ids": ["ceff30f0-0f5b-4bee-a097-0130d01cc7bc"],
  "visible_source_ids": ["ceff30f0-0f5b-4bee-a097-0130d01cc7bc"],
  "denied_source_ids": [],
  "missing_source_ids": [],
  "promoted_ids": ["episode_v3_1d93f7d7ba32fe7a04a1db679a6961d5d3254eeb6d02f272c7d09829022f57f4"],
  ...
}
```

`promoted_ids` has the IDs of the shared copies. `POST /api/memory/share/preview` takes the same
body and changes nothing. Its `allowed` is `true` when every memory would be shared. When it is
`false`, `reason` says why the target is refused, and `denied_source_ids` and `missing_source_ids`
list the memories that would be left out.

Sharing a memory again answers with the copy that is there, and its edits stay. There is a new copy
if the memory was corrected or restored since, or if the copy was moved to another project. Only you
can move a copy that you shared, also when others may edit it.

## Inspection and Audit

| Method | Path                                     | Who          | Returns                                                              |
| ------ | ---------------------------------------- | ------------ | -------------------------------------------------------------------- |
| GET    | `/api/memory/blame/{source_id}`          | Its readers  | Its history: every revision, what it came from, and what replaced it |
| GET    | `/api/memory/inspect/{source_id}`        | Owner, admin | One raw memory: its state, corrections, and what was made from it    |
| GET    | `/api/memory/audit`                      | Owner, admin | Who read, wrote, or changed memories                                 |
| GET    | `/api/memory/source-imports/{import_id}` | Any role     | Progress of an import, without its content                           |
| GET    | `/api/memory/agent-memories`             | Any role     | The agent memory files you imported                                  |

For a memory you may not read, or one that was redacted or deleted, `inspect` sets
`content_redacted` to `true` and leaves out everything that could say what the memory is about. That
covers the text, title, tags, and provenance, the reasons given for corrections, and all `metadata`
except its scope and state. `source_id` then holds the memory's own `id`.

The events in `inspect` and `blame` name only the memory itself and what was made or corrected from
it, not the other memories that a search found or a citation named.

The audit log names memories by ID and doesn't quote them. A memory event holds what Sibyl itself
makes: the action, record IDs, numbers, times, and codes. One code is `policy_reason`, the rule that
allowed or refused the request. An allowed correction has none. An event also says who asked: the
person, and the `agent_id` that was sent. A preview of somebody's access says whose it was, as
`target_principal_id`. Those two show if they are one word of up to 100 characters. Everything else
that people or agents wrote is left out, such as titles, source names, labels, domains, search
words, and the reason for a correction.

The `metadata` that you send with a correction is an exception. If the memory belongs to a project,
it is recorded, and administrators can read it. For any other memory it is not recorded.

`audit` filters by `action`, `actor_user_id`, `source_id`, `derived_id`, `memory_scope`,
`project_id`, and `policy_allowed`, with a `limit` of 1 to 200 (default 50). A filter only matches
what the events show. So `source_id` and `derived_id` take a record's ID, not the `source_id` text
that a memory was saved with.

### Imported Agent Memories

[`sibyl ingest memories`](../cli/ingest.md) copies the memory files that coding agents keep on your
machine into Sibyl. It asks for this list first, to see what is already there.

```http
GET /api/memory/agent-memories
```

**Response** (`200`):

```json
{
  "user_id": "dc3f92ac-0bd0-4cdf-b884-27a179d16825",
  "organization_id": "3d334a3b-dcee-4c80-93cc-1b81d9377182",
  "copies": [
    {
      "id": "5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11",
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
keeps the original and builds searchable entries from it. Tools that run agents use this endpoint.
To save a lesson yourself, use [remember](#remember-raw-memory).

You need `project_contributor` on the project.

```json
{
  "experience": {
    "source_id": "run-2026-12-16-001",
    "project_id": "project_ff36e7926972",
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
| `defer_embeddings`  | boolean | true     | Answer before search by meaning is ready. Search by word works at once      |
| `note_distillation` | boolean | true     | Also write short notes about the run, in the background                     |

A run can have up to 1,024 observations. Each needs an `id`, an `ordinal` that gives its place in
the order, and at least one piece of `evidence`. `/api/docs` has every field and limit.

**Response** (`201`):

```json
{
  "source_id": "run-2026-12-16-001",
  "manifest_id": "artifact_df7349a1b11da90d",
  "content_hash": "ad526d6c280828a85a9086961867bdd4db555ca0076f6a590a2d0792b0b7027a",
  "written_entities": 3,
  "written_relationships": 3,
  "deleted_entities": 0,
  "deleted_relationships": 0,
  "retired_entities": 0,
  "retired_relationships": 0,
  "entity_ids": ["session_eba0eb436a076734", ...],
  "relationship_ids": ["rel_86dbf71369366657", ...],
  "background_jobs": {
    "embedding_backfill": { "status": "queued", "job_ids": ["embed_entities:a58d5e58ca66a60b"], ... },
    ...
  }
}
```

**Sending a run again.** The same `source_id` updates the run:

- Parts you leave out are retired: search stops returning them, and they come back if you send them
  again.
- You need `project_maintainer` to change a run that someone else recorded.
- `409` means that the `source_id` belongs to another project, or that the run is being written
  right then.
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
{ "job_ids": ["embed_entities:a58d5e58ca66a60b", "job_2"] }
```

**Response** (`200`):

```json
{
  "jobs": {
    "embed_entities:a58d5e58ca66a60b": {
      "job_id": "embed_entities:a58d5e58ca66a60b",
      "function": "backfill_entity_embeddings",
      "status": "complete",
      "enqueue_time": "2026-12-16T10:00:00Z",
      "start_time": "2026-12-16T10:00:01Z",
      "finish_time": "2026-12-16T10:00:09Z",
      "result": {},
      "error": null
    },
    "job_2": { "job_id": "job_2", "function": "unknown", "status": "not_found", ... }
  }
}
```

A job that does not exist, or that belongs to another organization, has the status `not_found`.
`GET /api/jobs/{job_id}` returns one job, and `GET /api/jobs` lists them.

## Memory Space Administration

A memory space is a record of a scope, with a name and a list of members. Administrators use spaces
to see and limit what a person or an agent can recall. They need the owner or admin role, and a
signed-in session or an API key with no bindings.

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

A `space_id` that is not a valid ID gets `400` `invalid_memory_space_id`.

## Limits

Each user can run three context and recall calls at once. Others wait up to 30 seconds, then get
`429` `recall_concurrency_limit_exceeded`. Organization owners have no limit. The
[general errors](./index.md#errors) apply as well.
