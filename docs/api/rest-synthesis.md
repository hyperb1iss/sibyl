# Synthesis

Build a document out of what Sibyl knows, with a source cited for every line. Sibyl finds sources
for each section of an outline, lists them with excerpts and citations, and reports what is missing.
No language model is involved.

A handbook for one of your projects takes one request:

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me

PROJECT=$(curl -s "$SERVER/api/entities?entity_type=project" \
  -H "Authorization: Bearer $TOKEN" | jq -r '.entities[0].id')

curl -s "$SERVER/api/synthesis/handbook?project=$PROJECT" \
  -H "Authorization: Bearer $TOKEN" | jq -r .markdown
```

| Endpoint                                           | Returns                                 | API key scope |
| -------------------------------------------------- | --------------------------------------- | ------------- |
| [`GET /api/synthesis/handbook`](#project-handbook) | A handbook for one project, as Markdown | `api:read`    |
| [`POST /api/synthesis/plan`](#plan-a-document)     | An outline and its sources              | `api:write`   |
| [`POST /api/synthesis/draft`](#draft-a-document)   | The same, plus the finished document    | `api:write`   |

Every organization member can use all three, viewers included. To save a draft as a memory, you need
the role owner, admin, or member, and `project_contributor` to save it to a project.
[The MCP page](./mcp-synthesis.md) explains how the check for missing sources works.

## Project Handbook

```http
GET /api/synthesis/handbook?project=project_ff36e7926972
```

Introduces a project: what it is, the decisions in force, current work, known problems, and key
documents. It is built from current memories on every request, and ends with a list of the sections
it found nothing for.

**Response** (`200`):

```json
{
  "project": "project_ff36e7926972",
  "run_id": "synthesis:a5555fb28336c4bb",
  "markdown": "## Orientation\n\n...",
  "source_ids": ["graph_entity:decision_1f7b35da8d5d", ...],
  "verification": { "status": "pass", "source_count": 24, "gap_count": 0, "gaps": [] }
}
```

## Plan a Document

```http
POST /api/synthesis/plan
```

Use it to see which sections have sources before you ask for the document.

```json
{
  "goal": "Explain the database pool",
  "output_type": "documentation",
  "project": "project_ff36e7926972",
  "required_sections": [
    {
      "title": "Pool",
      "prompt": "How the pool is opened",
      "required_source_ids": ["decision_1f7b35da8d5d"]
    }
  ]
}
```

| Field                                    | Type     | Default         | Description                                                                              |
| ---------------------------------------- | -------- | --------------- | ---------------------------------------------------------------------------------------- |
| `goal`                                   | string   | Required        | What the document is about (1 to 1,000 characters)                                       |
| `output_type`                            | string   | `documentation` | Decides the outline when you give no sections. [Values](./mcp-synthesis.md#output-types) |
| `audience`                               | string   | -               | Printed at the top of the document (up to 500 characters)                                |
| `required_sections`                      | object[] | `[]`            | Your own outline, up to 12 sections. See below                                           |
| `max_sections`                           | integer  | 6               | 1 to 12                                                                                  |
| `seed_query`                             | string   | From the goal   | What to search for (up to 1,000 characters)                                              |
| `project`                                | string   | -               | Use only this project. Without it, every project you can access                          |
| `domain`                                 | string   | -               | Subject area (up to 200 characters)                                                      |
| `artifact_ids`                           | string[] | `[]`            | Saved documents that the search may use. It skips all others (up to 100)                 |
| `entity_ids`, `decision_ids`, `task_ids` | string[] | `[]`            | Up to 100 each. Recorded; does not change the result                                     |
| `include_neighborhoods`                  | boolean  | true            | Recorded; does not change the result                                                     |
| `depth`                                  | string   | `standard`      | `brief`, `standard`, or `deep`. Recorded; does not change the result                     |
| `constraints`                            | string[] | `[]`            | Up to 50. Recorded; does not change the result                                           |

Each section takes a `title` (up to 200 characters), and optionally a `prompt` (up to 2,000), which
helps to find sources, and `required_source_ids` (up to 50), which reports a gap when the section
does not use one of them.

**Response** (`200`):

```json
{
  "run_id": "synthesis:3e6ee68e481bc7c5",
  "status": "planned",
  "request": { "goal": "Explain the database pool", ... },
  "outline": {
    "title": "Explain the database pool",
    "output_type": "documentation",
    "audience": null,
    "sections": [
      {
        "section_id": "section:01-pool",
        "title": "Pool",
        "prompt": "How the pool is opened",
        "source_query": "Pool How the pool is opened Explain the database pool",
        "source_ids": ["graph_entity:decision_1f7b35da8d5d"],
        "gaps": []
      }
    ]
  },
  "source_packs": [
    {
      "section_id": "section:01-pool",
      "title": "Pool",
      "query": "Pool How the pool is opened Explain the database pool",
      "source_ids": ["graph_entity:decision_1f7b35da8d5d"],
      "sources": [
        {
          "id": "graph_entity:decision_1f7b35da8d5d",
          "type": "decision",
          "name": "Open the pool once at startup",
          "content_preview": "Open the database pool once at startup. One pool per request ran us out of...",
          "score": 0.03,
          "source": "decision_1f7b35da8d5d",
          "origin": "context_pack",
          "relation": null,
          "metadata": { "project_id": "project_ff36e7926972", ... }
        }
      ],
      "hidden_count": 0,
      "redaction_count": 0,
      "correction_count": 0,
      "correction_reasons": {},
      "freshness": { "graph_entity:decision_1f7b35da8d5d": "2026-12-23T07:25:54.029598+00:00" },
      "unresolved_claims": []
    }
  ],
  "verification": { "status": "pending", "source_count": 1, "gap_count": 0, "gaps": [] }
}
```

`verification.status` is `gaps` when a section has no sources, or when one you named was not found.
Otherwise a plan returns `pending`. [Checks and Gaps](./mcp-synthesis.md#checks-and-gaps) explains
every reason.

## Draft a Document

```http
POST /api/synthesis/draft
```

Takes everything the plan takes, and these:

| Field           | Type     | Default    | Description                                                     |
| --------------- | -------- | ---------- | --------------------------------------------------------------- |
| `output_format` | string   | `markdown` | `markdown` or `json`                                            |
| `remember`      | boolean  | false      | Save the document as a memory                                   |
| `memory_scope`  | string   | `private`  | Who can read the saved document: `private`, `project` or `team` |
| `scope_key`     | string   | `project`  | ID of the project or team. Only a project's can be left out     |
| `tags`          | string[] | `[]`       | Tags for the saved document (up to 50)                          |

```json
{
  "goal": "Explain the database pool",
  "project": "project_ff36e7926972",
  "remember": true,
  "memory_scope": "project",
  "tags": ["database"]
}
```

**Response** (`200`), which is the plan with `verification` completed and an `artifact` added:

```json
{
  "run_id": "synthesis:3e6ee68e481bc7c5",
  "status": "verified",
  "verification": { "status": "pass", "source_count": 1, "gap_count": 0, "gaps": [] },
  "artifact": {
    "artifact_id": "artifact:3e6ee68e481bc7c5:937131e658db",
    "format": "markdown",
    "title": "Explain the database pool",
    "markdown": "# Explain the database pool\n\n...\n\n## Pool\n\n- Open the pool once at startup: Open the database pool once at startup. [graph_entity:decision_1f7b35da8d5d]\n\n...",
    "json_payload": { "title": "Explain the database pool", "sections": [...], ... },
    "source_ids": ["graph_entity:decision_1f7b35da8d5d"],
    "section_source_ids": { "section:01-pool": ["graph_entity:decision_1f7b35da8d5d"] },
    "generated_text_hash": "937131e658db3956295ecf3511c372664ce3ba55e9a4941f328d3e7404bf6302",
    "verification": { "status": "pass", "source_count": 1, "gap_count": 0, "gaps": [] },
    "remembered_memory_id": "1cda18d6-a698-43fe-b34b-6b2684212bee",
    "remembered_source_id": "artifact:3e6ee68e481bc7c5:937131e658db:generated"
  },
  ...
}
```

The last two fields are `null` when `remember` is false.

Saving takes the same access as [storing a memory](./rest-memory.md#remember-raw-memory) in that
scope. If you don't have it, you get `403` and nothing is saved.

The document quotes its sources, and it can only cite what you can read. Everybody who can read the
scope you save it in can read those quotes, also the ones from a source that they can't open.

## Errors

| Status | Message                              | Cause                                                              |
| ------ | ------------------------------------ | ------------------------------------------------------------------ |
| 400    | `missing_scope_key`                  | You asked to save for a project or a team without naming it        |
| 400    | `Source observation is unavailable.` | You asked to save a document, and there was not one source to cite |
| 403    | `insufficient_org_role`              | A viewer tried to save a draft                                     |
| 403    | `api_key_memory_space_denied: ...`   | You asked to save in a scope that the API key can't write to       |
| 404    | `Project not found: <id>...`         | The `project` does not exist                                       |

The plan and the handbook answer a wrong `project` the same way. The
[general errors](./index.md#errors) apply as well.
