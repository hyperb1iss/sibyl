# Entities

Create, read, change, and delete the records in the knowledge graph: decisions, tasks, projects,
documentation pages, and every other type. Tasks and epics also have
[endpoints of their own](./rest-tasks.md), and to save a memory in your exact words,
[`POST /api/memory/raw`](./rest-memory.md#remember-raw-memory) is the better start.

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me

# Create a decision, wait until it is stored, and keep its ID
ID=$(curl -s "$SERVER/api/entities?sync=true" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Open the pool once at startup",
    "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
    "entity_type": "decision"
  }' | jq -r .id)

# Read it back
curl -s "$SERVER/api/entities/$ID" -H "Authorization: Bearer $TOKEN"
```

| To             | API key scope | Organization role       | Role on the entity's project |
| -------------- | ------------- | ----------------------- | ---------------------------- |
| Read           | `api:read`    | Any                     | `project_viewer`             |
| Create, change | `api:write`   | Owner, admin, or member | `project_contributor`        |
| Delete         | `api:write`   | Owner, admin, or member | `project_maintainer`         |

A private entity is visible only to the person who created it, and that person can change and delete
it with any role on the project. See
[Roles and Permissions](./auth-authorization.md#what-each-action-needs).

## List Entities

```http
GET /api/entities
```

| Parameter       | Type    | Default      | Description                                                              |
| --------------- | ------- | ------------ | ------------------------------------------------------------------------ |
| `entity_type`   | string  | -            | One [type](#entity-types)                                                |
| `exclude_types` | string  | -            | Types to leave out. Repeat it for several. Not with `entity_type`        |
| `project_ids`   | string  | -            | Repeat it for several. `__unassigned__` finds entities without a project |
| `language`      | string  | -            | Programming language                                                     |
| `category`      | string  | -            |                                                                          |
| `search`        | string  | -            | Text in the name or description                                          |
| `page`          | integer | 1            |                                                                          |
| `page_size`     | integer | 50           | 1 to 200                                                                 |
| `sort_by`       | string  | `updated_at` | `name`, `created_at`, `updated_at`, or `entity_type`                     |
| `sort_order`    | string  | `desc`       | `asc` or `desc`                                                          |

**Response** (`200`):

```json
{
  "entities": [
    {
      "id": "decision_1f7b35da8d5d",
      "entity_type": "decision",
      "name": "Open the pool once at startup",
      "description": "Open the database pool once at startup. One pool per request ran us out of connections.",
      "content": "",
      "category": "database",
      "languages": [],
      "tags": ["performance"],
      "metadata": { "project_id": "project_ff36e7926972", "memory_scope": "project", ... },
      "created_at": "2026-12-23T07:22:32.931622Z",
      "updated_at": "2026-12-23T07:22:32.931622Z",
      "revision": 1,
      ...
    }
  ],
  "total": 45,
  "page": 1,
  "page_size": 20,
  "has_more": true
}
```

- `content` is empty in a list. Get the entity to read it.
- Archived entities are left out.
- Use `has_more` to decide whether to ask for another page. `total` can be lower than the real
  number until you reach the last page.

## Get Entity

```http
GET /api/entities/{entity_id}
```

| Parameter         | Type    | Default | Description                                                                                       |
| ----------------- | ------- | ------- | ------------------------------------------------------------------------------------------------- |
| `related_limit`   | integer | 5       | Linked entities to include, 0 to 50                                                               |
| `include_summary` | boolean | true    | For a project, add [its task counts and progress](./rest-projects.md#get-a-project) to `metadata` |

**Response** (`200`):

```json
{
  "id": "decision_1f7b35da8d5d",
  "entity_type": "decision",
  "name": "Open the pool once at startup",
  "description": "Open the database pool once at startup. One pool per request ran us out of connections.",
  "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
  "category": "database",
  "languages": [],
  "tags": ["performance"],
  "metadata": { "project_id": "project_ff36e7926972", "memory_scope": "project", ... },
  "source_file": null,
  "revision": 1,
  "related": [
    {
      "id": "project_ff36e7926972",
      "name": "Storefront",
      "entity_type": "project",
      "relationship": "BELONGS_TO",
      "direction": "outgoing"
    }
  ],
  "created_at": "2026-12-23T07:22:32.931622Z",
  "updated_at": "2026-12-23T07:22:32.931622Z",
  ...
}
```

`revision` goes up with every change. `content` is cut at 50,000 characters.

Search results from a [documentation source](../guide/sources.md) are passages of a document. Pass a
passage's ID here to read it. The answer has `entity_type: "document"`, and its `metadata` says
where the passage comes from: `source_name`, `document_id`, `document_url`, `chunk_index`, and
`heading_path`.

## Create Entity

```http
POST /api/entities
```

```json
{
  "name": "Open the pool once at startup",
  "content": "Open the database pool once at startup. One pool per request ran us out of connections.",
  "entity_type": "decision",
  "category": "database",
  "tags": ["performance"],
  "related_to": ["supersedes:decision_680d3b32848a"],
  "metadata": { "project_id": "project_ff36e7926972" }
}
```

| Field              | Type     | Default   | Description                                                                  |
| ------------------ | -------- | --------- | ---------------------------------------------------------------------------- |
| `name`             | string   | Required  | Up to 200 characters                                                         |
| `entity_type`      | string   | `episode` | A [type](#entity-types)                                                      |
| `content`          | string   | `""`      | Up to 50,000 characters. Empty content becomes the description, or the name  |
| `description`      | string   | `""`      | A short description. Without one, it is taken from the content               |
| `category`         | string   | -         |                                                                              |
| `languages`        | string[] | `[]`      | Programming languages                                                        |
| `tags`             | string[] | `[]`      | For browsing. Tags do not affect search ranking                              |
| `metadata`         | object   | `{}`      | Your own data, and the keys below                                            |
| `related_to`       | string[] | -         | IDs to link, with or without [a word for the link](./mcp-add.md#links)       |
| `retrieval_keys`   | string[] | -         | Up to 16 exact strings that should find this entity (200 characters each)    |
| `probes`           | string[] | -         | Up to 5 questions to test against search. The result is in `probe_rehearsal` |
| `spans`            | object[] | -         | Up to 64 sections to search separately                                       |
| `atomic`           | boolean  | false     | Never split this entity into passages                                        |
| `skip_conflicts`   | boolean  | false     | Do not look for similar entities                                             |
| `defer_embeddings` | boolean  | false     | Return before search by meaning is ready. Search by word works at once       |

[The remember page](./mcp-remember.md#options) explains retrieval keys, probes, spans, and atomic.
An ID in `related_to` that does not exist, or that you may not see, gets `404`. `supersedes:` for an
entity that you may not [correct](./mcp-add.md#links) gets `403`.

These `metadata` keys have a meaning:

| Key                                       | Meaning                                                                               |
| ----------------------------------------- | ------------------------------------------------------------------------------------- |
| `project_id`                              | The ID of its project. `null` means none, and a number, list, or object answers `422` |
| `memory_scope`                            | `private` or `project`. See below for what happens without it                         |
| `epic_id`                                 | The epic a task belongs to                                                            |
| `status`, `priority`                      | Task, epic, and project fields. An unknown value answers `422`                        |
| `complexity`                              | A task field. An unknown value answers `422`                                          |
| `assignees`, `technologies`, `depends_on` | Task fields                                                                           |
| `tech_stack`                              | What a project is built with. Without it, `languages` is used                         |

Without a `memory_scope`, an entity in a project is for that project's members, and one outside a
project is private to you. An API key bound to memory spaces needs your private one for a private
entity, whether you name the scope or not. Without it you get `403`, and the message names the
scopes that the key writes to.

You can send back the `metadata` you got from an entity. What only Sibyl writes, such as
`created_by` and `retrieval_count`, is left out. A key named `metadata` inside it answers `422`, so
send its keys one level up.

The response is `201` with the entity, in the same form as when you get it. The entity and the links
you named are stored by then, so you can read it and find it by its words. Links that Sibyl
discovers, the passages of a long text, and search by meaning follow a moment later. These query
parameters change how it is saved:

| Parameter            | Default | Description                                                                                    |
| -------------------- | ------- | ---------------------------------------------------------------------------------------------- |
| `sync`               | false   | `true` waits for that work as well. Creating a project always waits                            |
| `protect_ownership`  | false   | Every save already leaves what someone else owns alone. Needs `sync=true` and a signed-in user |
| `scope_from_default` | false   | Nobody chose the `memory_scope`, so an entity that is private to you stays private             |

An entity's ID comes from its type, name, and category, so creating the same one again edits your
earlier entity:

- It keeps the readers it has when you name no `memory_scope`, and you can only widen the scope of
  one that is private to you. [Sharing it](#share-an-entity-that-is-private-to-you) has rules of its
  own.
- Every field you send is replaced, and what you leave out stays as it is. A task keeps its status,
  assignees, and dates, a project its status and task counts, and every entity its tags and creation
  time.
- For `status`, `priority`, `complexity`, `category`, `tags`, `languages`, and `technologies`,
  `null` and `""` name nothing, so the stored value stays. An empty list clears the field.
- `retrieval_keys: []` clears those keys, and `atomic: false` lets a long text be cut again.
- Any other key in `metadata` applies as you send it, also when it is empty.
- `content` and `description` are two texts. If you send one, the other stays. A description that
  nobody wrote is taken from the new content again, and technologies that came from the languages
  follow those.
- New content drops the `spans` that were made for the old text. An entity that is `atomic` stays
  so, and content that is too long for that gets a `422`.
- The response repeats what you sent, with the entity's own `id` and `created_at`, and the text that
  is stored now. Get the entity to see everything it holds.
- When two of these requests overlap, the entity holds the text of the one that was stored last.

If somebody else wrote an entity with that name, you get your own with its own ID. The same happens
when a correction took yours back, when you gave it another name or category, or when a newer one
that you can open replaced it with `supersedes:`. It stays as it is, and the name is free again.

After a replacement, your new entity also gets a `supersedes:` link to the old one. So the old text
does not come back beside the new one when the other replacement ends. There is no such link to an
entity that the whole organization can read outside a project, because replacing that one takes the
organization's owner or an admin.

You get `409` `constraint_violation` if you name a scope that would take the entity from people who
can read it, if you can't change it any more, or if the name belongs to someone else's project,
epic, or milestone that you can see. A [bot](./auth-api-keys.md#bot-accounts) cannot create a
project, and gets `403` `bot_forbidden`.

If a task is assigned to an `@inbox` or `#room` that can't open it, or to an inbox that nobody
reads, `warnings` in the response says which and what to do. Updating `assignees` answers the same
way.

To retry safely, send an [`Idempotency-Key`](./index.md#retries) header.

### Share an Entity That Is Private to You

Create it again with a `memory_scope` that others can read. They see what this request sends, and
nothing else that you wrote while the entity was private:

- `content` is required. Without it you get a `400`, and the entity stays private.
- Fields and `metadata` keys that the request doesn't name are taken off, such as a description,
  tags, or learnings. The description is then taken from the new content.
- `left_out` in the response holds those fields with their values, so that you can name in another
  save what others may read. It is `null` when nothing was taken off.
- A project, epic, or task keeps its status, priority, complexity, estimates, dates, and assignees.
  A task also stays in its epic if everybody who can now read the task can open the epic. Otherwise
  `left_out` names the epic.

## Create Many Entities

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

- Every entity needs `skip_conflicts: true`.
- Projects, epics, tasks, and documents are refused, and so are `spans`, `atomic: true`, and
  `probes`.
- A new entity is not cut into passages here. One that was saved before and has passages gets new
  ones for its new text.
- If one entity is refused, none is created. When it is about to be stored and turned down with a
  `400` or `422`, the message starts with its position, such as `entities[3]`.
- One request can't save the same entry twice. It gets `422` `same_entry_twice`, which names both
  positions. An entry is known by its type, project, category and title.

The response is `201` with `entities`, the counts `created` and `failed`, and `background_jobs`.
Everything is stored by then. If one of the jobs fails,
`POST /api/entities/bulk/requeue-background-jobs` queues it again.

## Update Entity

```http
PATCH /api/entities/{entity_id}
```

Changes the fields you send and leaves the rest. A description that nobody wrote follows the
content: it is taken from the new one. The response is the updated entity.

```json
{
  "tags": ["performance", "reviewed"],
  "metadata": { "reviewed": true }
}
```

It accepts `name`, `description`, `content`, `category`, `languages`, `tags`, `metadata`, `spans`,
and `atomic`. Lists are replaced. `metadata` is merged with what is there, and keys that Sibyl
manages are left alone. A key named `metadata` inside it answers `422`. A new title for a task takes
up to 200 characters, also as `metadata.title`. A longer one that is stored already can be sent back
unchanged as `metadata.title`, but not as `name`.

Sibyl draws names and facts from an episode, a session, or a document. When its `name`,
`description` or `content` changes, those that quote the old words are deleted, and a job draws new
ones. The same happens when you create the entity again with other words. `metadata.text_changed_at`
in the entity is the time of the last such change.

An entity that was made from a memory gets a new `name` or `content` through that memory. Sibyl
first corrects the memory, as a [`revise`](./rest-memory.md#correct-a-memory) does, and then changes
the entity. The old title and text stay in the memory's history. The other fields belong to the
entity alone. Copies of the memory that were promoted or shared are hidden until somebody shares it
again. If you can read one of them, `warnings` in the response says so, or the `detail` of a `503`.

Editing such a copy changes the copy alone, and the response has no warning about it. The memory
that it was made from keeps its old text, and whoever can read that memory still recalls it. Correct
it as well if the text was wrong there too. That hides the copy and its edits for good. When the
author shares the memory again, there is a new copy with the memory's words. Only the person who
shared the memory can move the copy to another project, and anybody else gets a `403`.

In these cases only the entity changes. `warnings` in the response then says why, and names the
memory and who can correct it:

- You may edit the entity, but not correct the memory.
- The memory has another author or other readers than the entity, before or after the edit. So if
  you send new words and move the entity in one request, the readers of the old project don't get
  them.
- The entity has no title or no text after the edit. An edit of the title alone doesn't change that
  for an entity whose text was emptied before.

A `503` says that the memory has the new text and the entity could not be written. Search leaves the
entity out until you send the same request again. While the entity still can't be written, that
answers `404`, so try once more later.

To hide a password or a key, don't edit it out. `redact` or `delete` the memory, and the
[capture](#captures) of whoever saved it. Change the password or key either way.

An edit can't change who wrote an entity or who can read it, except by moving it as described below.

Only the entity's author or a `project_maintainer` can take it out of search with an edit, for
example by setting `metadata.lifecycle_state` to `archived`. Anyone else gets `403`.

Sending another `metadata.project_id` moves the entity. You need `project_contributor` in both
projects, and a key bound to projects or memory spaces needs both of them. A project memory is then
read by the people in its new project. Only an organization admin can move an entity out of every
project, unless it is private to you. A key bound to projects can't, and one bound to memory spaces
needs your private one if only you can read the entity then.

A raw memory, whose ID starts with `raw_memory:`, gets `422` here. Use a
[correction](./rest-memory.md#correct-a-memory).

## Add Links

```http
POST /api/entities/{entity_id}/links
```

Links an existing entity to others without changing its content.

```json
{
  "expected_revision": 1,
  "related_to": ["supports:decision_1f7b35da8d5d"]
}
```

`expected_revision` is required. For a task, you can also send `epic_id`, `parent_task_id`, and
`depends_on`.

**Response** (`200`):

```json
{
  "entity_id": "pattern_ba58fa50370f",
  "revision": 2,
  "added_relationship_ids": ["rel_pattern_ba58fa50370f_supports_decision_1f7b35da8d5d"],
  "existing_relationship_ids": [],
  "epic_id": null,
  "parent_task_id": null,
  "depends_on": [],
  "replayed": false
}
```

A stale `expected_revision` gets `409` `entity_links_conflict`. An ID that does not exist, or that
you may not see, gets `404`. `supersedes:` for an entity that you may not
[correct](./mcp-add.md#links) gets `403`.

## Delete Entity

```http
DELETE /api/entities/{entity_id}
```

This removes the entity from the graph, together with what was made from it:

- **Names, facts and passages** found in its text go with it. A name or a fact that another entry
  mentions too stays.
- **Notes** on a task or an epic go with it, except those you may not delete, such as another
  person's private note.
- **What a finished task taught** goes with it, unless you may not delete that, or somebody edited
  it or linked an entry to it.

A memory saved with `sibyl remember` also has the note it was last saved from, and agents go on
recalling that. The texts of earlier saves under its title stay out of recall, except one that had
readers who can't read the last. To take such a memory out of recall, send the action `delete` to
[the corrections route](./rest-memory.md#correct-a-memory) with the `raw_memory_id` from the
entity's `metadata`. The graph entry goes with it.

Returns `204` with no body. If the entity is saved again while the delete runs, the delete gets
`409` `revision_conflict` and removes nothing. Two query parameters make a delete safer:

| Parameter           | Description                                                                              |
| ------------------- | ---------------------------------------------------------------------------------------- |
| `expected_revision` | Delete only at this revision. Otherwise `409` `revision_conflict`                        |
| `if_unshared`       | `true` deletes only if nothing else links to the entity. Otherwise `409` `entity_shared` |

To ask first, without deleting:

```http
GET /api/entities/{entity_id}/deletable?expected_revision=1
```

**Response** (`200`), where a `true` comes without a reason. `notes` counts the notes on a task or
an epic that a delete takes with it:

```json
{
  "deletable": false,
  "error": "revision_conflict",
  "reason": "It changed since revision 1 and is now at revision 2.",
  "notes": 0
}
```

## Captures

A capture is the original text behind an entity, kept as it was when someone saved it. Each has a
review state: `pending`, `deferred`, `archived`, or `promoted`.

The capture of a memory saved with `sibyl remember` is a private copy that only its writer can read.
Deleting or redacting the memory does not touch the copy. Correct the capture by its own `id` as
well. A deleted or redacted capture stays in the list with `content_redacted` set to `true`, and its
`title`, `tags`, and `raw_content` come back empty. Its `metadata` keeps only the capture's scope
and state.

| Method | Path                          | Purpose                                                                                                            |
| ------ | ----------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| GET    | `/api/entities/captures`      | List them. Filter by `entity_type`, `capture_surface`, `review_state`, `project_ids`, `limit` (1 to 200), `offset` |
| GET    | `/api/entities/captures/{id}` | Read one, with its text in `raw_content`                                                                           |
| PATCH  | `/api/entities/captures/{id}` | Set `review_state`. For a project capture that someone else made, you need `project_maintainer`                    |

## Entity Types

You will mostly use `episode`, `decision`, `pattern`, `rule`, `procedure`, `plan`, `idea`, `claim`,
`guide`, `error_pattern`, `artifact`, `session`, `task`, `epic`, and `project`. A place that
documentation comes from is a `source`, and what was read there are `document` entities.
[Knowledge Graph](../guide/knowledge-graph.md#entity-types) explains what each type is for. An
unknown type gets `422`.

## Errors

[Every endpoint](./index.md#errors) can answer `400`, `401`, `403`, `404`, and `422`. Particular to
entities are:

- `400` `project_scope_key_mismatch`: `metadata` asks for `project` scope with a `scope_key` that is
  not its `project_id`. Send the same project in both, or leave out `scope_key`.
- `409` `entity_locked`: another request is writing the same entity, and yours waited too long, or
  the entity kept changing while you moved it to another project. Send it again.
