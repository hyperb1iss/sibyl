# REST API: Synthesis

Builds a document out of what Sibyl knows, with a source cited for every line.

## Overview

Synthesis finds sources for each section of an outline, lists them with excerpts and citations, and
reports what is missing. No language model is involved. [The MCP page](./mcp-synthesis.md) describes
how it works and defines the response types.

| Method | Path                      | Returns                                 |
| ------ | ------------------------- | --------------------------------------- |
| POST   | `/api/synthesis/plan`     | An outline and its sources              |
| POST   | `/api/synthesis/draft`    | The same, plus the finished document    |
| GET    | `/api/synthesis/handbook` | A handbook for one project, as Markdown |

## Authentication

Send an access token or an [API key](./auth-api-keys.md). A key needs `api:write` for `plan` and
`draft`, because they are `POST` requests, and `api:read` for `handbook`.

Every organization member can use all three, viewers included. Saving a draft as a memory needs the
owner, admin, or member role. Saving to a project also needs `project_contributor` there.

## Endpoints

### Plan Synthesis

```http
POST /api/synthesis/plan
```

**Request Body:**

```json
{
  "goal": "Document the memory loop for new contributors",
  "output_type": "documentation",
  "audience": "engineers new to the codebase",
  "project": "project_abc123",
  "required_sections": [
    {
      "title": "Capture",
      "prompt": "How memories are saved",
      "required_source_ids": ["pattern_abc123"]
    }
  ]
}
```

| Field                   | Type     | Default         | Description                                                                              |
| ----------------------- | -------- | --------------- | ---------------------------------------------------------------------------------------- |
| `goal`                  | string   | Required        | What the document is about (1 to 1,000 characters)                                       |
| `output_type`           | string   | `documentation` | Decides the outline when you give no sections. [Values](./mcp-synthesis.md#output-types) |
| `audience`              | string   | -               | Printed at the top of the document (up to 500 characters)                                |
| `required_sections`     | object[] | `[]`            | Your own outline, up to 12 sections                                                      |
| `max_sections`          | integer  | 6               | 1 to 12                                                                                  |
| `seed_query`            | string   | From the goal   | What to search for (up to 1,000 characters)                                              |
| `project`               | string   | -               | Use only this project. Without it, every project you can access                          |
| `domain`                | string   | -               | Subject area (up to 200 characters)                                                      |
| `entity_ids`            | string[] | `[]`            | Sources to use whatever the search finds (up to 100)                                     |
| `decision_ids`          | string[] | `[]`            | The same, for decisions (up to 100)                                                      |
| `task_ids`              | string[] | `[]`            | The same, for tasks (up to 100)                                                          |
| `artifact_ids`          | string[] | `[]`            | The same, for artifacts (up to 100)                                                      |
| `include_neighborhoods` | boolean  | true            | Also use what those IDs link to                                                          |
| `depth`                 | string   | `standard`      | `brief`, `standard`, or `deep`. Recorded; does not change the result                     |
| `constraints`           | string[] | `[]`            | Up to 50. Recorded; does not change the result                                           |

Each section takes a `title` (up to 200 characters), and optionally a `prompt` (up to 2,000) and
`required_source_ids` (up to 50).

**Response:**

```json
{
  "run_id": "synthesis:3f1c9a7e2b4d5061",
  "status": "planned",
  "request": { "goal": "Document the memory loop for new contributors" },
  "outline": {
    "title": "Document the memory loop for new contributors",
    "output_type": "documentation",
    "audience": "engineers new to the codebase",
    "sections": [
      {
        "section_id": "section:01-capture",
        "title": "Capture",
        "prompt": "How memories are saved",
        "source_query": "memory loop capture",
        "source_ids": ["graph_entity:pattern_abc123"],
        "gaps": []
      }
    ]
  },
  "source_packs": [
    {
      "section_id": "section:01-capture",
      "title": "Capture",
      "query": "memory loop capture",
      "source_ids": ["graph_entity:pattern_abc123"],
      "sources": [
        {
          "id": "graph_entity:pattern_abc123",
          "type": "pattern",
          "name": "Raw memory capture",
          "content_preview": "Raw memory is stored word for word before anything is extracted...",
          "score": 0.91,
          "source": null,
          "origin": "context_pack",
          "relation": null,
          "metadata": {}
        }
      ],
      "hidden_count": 0,
      "redaction_count": 0,
      "correction_count": 0,
      "correction_reasons": {},
      "freshness": { "graph_entity:pattern_abc123": "2026-12-01T09:00:00Z" },
      "unresolved_claims": []
    }
  ],
  "verification": {
    "status": "pending",
    "source_count": 1,
    "gap_count": 0,
    "gaps": []
  }
}
```

`verification.status` is `gaps` when a section has no sources or one you named was not found.
Otherwise a plan returns `pending`.

### Draft Synthesis

```http
POST /api/synthesis/draft
```

Takes everything the plan endpoint takes, and these:

| Field           | Type     | Default    | Description                                             |
| --------------- | -------- | ---------- | ------------------------------------------------------- |
| `output_format` | string   | `markdown` | `markdown` or `json`                                    |
| `remember`      | boolean  | false      | Save the document as a memory                           |
| `memory_scope`  | string   | `private`  | Who can read the saved document: `private` or `project` |
| `scope_key`     | string   | `project`  | Project ID, when `memory_scope` is `project`            |
| `tags`          | string[] | `[]`       | Tags for the saved document (up to 50)                  |

```json
{
  "goal": "Release notes for 2.4.0",
  "output_type": "release_notes",
  "project": "project_abc123",
  "remember": true,
  "memory_scope": "project",
  "tags": ["release"]
}
```

**Response:** the plan response, with `verification` filled in and an `artifact` added.

```json
{
  "run_id": "synthesis:9b2e4c6a8d0f1357",
  "status": "verified",
  "outline": { "title": "Release notes for 2.4.0" },
  "verification": { "status": "pass", "source_count": 18, "gap_count": 0, "gaps": [] },
  "artifact": {
    "artifact_id": "artifact:9b2e4c6a8d0f1357:0f1e2d3c4b5a",
    "format": "markdown",
    "title": "Release notes for 2.4.0",
    "markdown": "# Release notes for 2.4.0\n\n...",
    "json_payload": {},
    "source_ids": ["graph_entity:task_abc123"],
    "section_source_ids": { "section:01-highlights": ["graph_entity:task_abc123"] },
    "generated_text_hash": "2c26b46b68ffc68f...",
    "verification": { "status": "pass", "source_count": 18, "gap_count": 0, "gaps": [] },
    "remembered_memory_id": "5fa59b2f-1c1e-4a53-9a0f-3f6b2f7f0a11",
    "remembered_source_id": "artifact:9b2e4c6a8d0f1357:0f1e2d3c4b5a:generated"
  }
}
```

The last two fields are `null` when `remember` is false. This example leaves out `request` and
`source_packs`.

### Project Handbook

```http
GET /api/synthesis/handbook?project=project_abc123
```

Builds an introduction to a project: what it is, the decisions in force, current work, known
problems, and key documents. It is built from current memories on every request.

```json
{
  "project": "project_abc123",
  "run_id": "synthesis:5a7c9e1b3d5f7082",
  "markdown": "## Orientation\n\n...",
  "source_ids": ["graph_entity:decision_abc123"],
  "verification": { "status": "pass", "source_count": 24, "gap_count": 0, "gaps": [] }
}
```

## Verification

[The MCP page](./mcp-synthesis.md#verification) explains each status and gap reason.

## Error Responses

| Status | Cause                                                                                |
| ------ | ------------------------------------------------------------------------------------ |
| 400    | `missing_scope_key`: saving in project scope without a project                       |
| 401    | No valid credential                                                                  |
| 403    | No access to the project, or `insufficient_org_role`: a viewer tried to save a draft |
| 422    | A field is missing or out of range                                                   |
| 500    | Synthesis failed. Try again                                                          |

## Related

- [mcp-synthesis.md](./mcp-synthesis.md) - How synthesis works, and the response types
- [rest-memory.md](./rest-memory.md) - Memories and context packs
- [rest-search.md](./rest-search.md) - Find sources to name
