# MCP Tools: synthesis

Three tools that build a document out of what Sibyl knows, with a source cited for every line.

| Tool               | What you get                                                              |
| ------------------ | ------------------------------------------------------------------------- |
| `synthesis_plan`   | An outline, and the sources found for each section                        |
| `synthesis_draft`  | The same, plus the finished document, which you can also save as a memory |
| `synthesis_verify` | The same as the plan, plus a check for sections that lack sources         |

Synthesis collects and arranges. It does not write prose. Sibyl searches for sources that fit each
section, lists them under the section's heading with a short excerpt and a citation, and reports
what it could not find. No language model is involved, so the output says only what your memories
say. To turn it into flowing text, give the draft to an agent.

Start with `synthesis_plan`, to see which sections have sources:

```json
{
  "name": "synthesis_plan",
  "arguments": {
    "goal": "Explain the database pool",
    "project": "project_ff36e7926972",
    "required_sections": ["Pool::How the pool is opened", "Limits::How many connections we allow"]
  }
}
```

Then call `synthesis_draft`, here for release notes that every member of the organization can read:

```json
{
  "name": "synthesis_draft",
  "arguments": {
    "goal": "Release notes for 2.4.0",
    "output_type": "release_notes",
    "project": "project_ff36e7926972",
    "remember": true,
    "memory_scope": "project"
  }
}
```

The document can quote memories that only you find, and whoever reads it can then read those
excerpts. Before you save one for others, make it without `remember` and read it.

A document with no sources cannot be saved. Searches for later documents skip documents saved this
way, so that Sibyl does not end up quoting itself. To build on one, name it in `artifact_ids`.

## Arguments

```typescript
interface SynthesisPlanInput {
  goal: string; // What the document is about

  // The document
  output_type?: SynthesisOutputType; // Default "documentation"
  audience?: string; // Printed at the top of the document
  required_sections?: (string | SectionSpec)[]; // Your own outline
  max_sections?: number; // 1 to 12, default 6

  // Where to find sources
  seed_query?: string; // What to search for. Default is made from the goal
  project?: string; // Only this project. Default is every project you can access
  domain?: string; // Subject area
  artifact_ids?: string[]; // Saved documents that the search may use. It skips all others

  // Recorded with the request. They do not change the result
  entity_ids?: string[];
  decision_ids?: string[];
  task_ids?: string[];
  include_neighborhoods?: boolean;
  depth?: "brief" | "standard" | "deep";
  constraints?: string[];
}

interface SectionSpec {
  title: string;
  prompt?: string; // What the section should cover. Used to find sources
  required_source_ids?: string[]; // Report a gap if the section does not use one
}
```

A section can also be a string, with `::` between the title and the prompt.

`synthesis_verify` takes the same arguments:

```typescript
interface SynthesisVerifyInput {
  goal: string;
  output_type?: SynthesisOutputType;
  audience?: string;
  required_sections?: (string | SectionSpec)[];
  max_sections?: number;
  seed_query?: string;
  project?: string;
  domain?: string;
  entity_ids?: string[];
  decision_ids?: string[];
  task_ids?: string[];
  artifact_ids?: string[];
  include_neighborhoods?: boolean;
  depth?: "brief" | "standard" | "deep";
  constraints?: string[];
}
```

`synthesis_draft` adds the format, and where to save the document:

```typescript
interface SynthesisDraftInput {
  goal: string;
  output_type?: SynthesisOutputType;
  audience?: string;
  required_sections?: (string | SectionSpec)[];
  max_sections?: number;
  seed_query?: string;
  project?: string;
  domain?: string;
  entity_ids?: string[];
  decision_ids?: string[];
  task_ids?: string[];
  artifact_ids?: string[];
  include_neighborhoods?: boolean;
  depth?: "brief" | "standard" | "deep";
  constraints?: string[];

  // Only here
  output_format?: "markdown" | "json"; // Default "markdown"
  remember?: boolean; // Save the document as a memory (default false)
  memory_scope?: "private" | "project" | "team"; // Who can read it (default "private")
  scope_key?: string; // ID of the project or team. Default for a project is `project`
  tags?: string[]; // Tags for the saved document
}
```

A saved document quotes its sources, and everybody who can read its scope can read those quotes,
also the ones from a source that they can't open.

### Output Types

Each type has an outline of its own, used when you give no `required_sections`:

| `output_type`   | Sections                                                                 |
| --------------- | ------------------------------------------------------------------------ |
| `documentation` | Overview, Key Decisions, Implementation Notes, Risks And Gaps            |
| `report`        | Executive Summary, Evidence, Risks And Gaps                              |
| `briefing`      | Situation, Signals, Next Actions                                         |
| `roadmap`       | Current State, Completed Work, Next Milestones, Risks And Open Questions |
| `release_notes` | Highlights, Behavior Changes, Verification, Known Gaps                   |
| `audit_packet`  | Scope, Findings, Evidence, Gaps And Risks                                |
| `handbook`      | Orientation, Decisions In Force, Current Work, Gotchas, Key Artifacts    |
| `custom`        | Overview, Evidence, Gaps                                                 |

## Result

All three tools return the same shape as REST, and [the REST page](./rest-synthesis.md) has an
example of each. The fields that need an explanation:

| Field                              | Meaning                                                     |
| ---------------------------------- | ----------------------------------------------------------- |
| `status`                           | `planned`, or `verified` when every check passed            |
| `source_packs[]`                   | The sources, one pack for each section                      |
| `source_packs[].sources[].id`      | `graph_entity:<id>`, or `raw_capture:<id>` for a raw memory |
| `source_packs[].hidden_count`      | Left out: hidden, or you may not read them                  |
| `source_packs[].redaction_count`   | Listed without their text, because it was redacted          |
| `source_packs[].correction_count`  | Left out: found, but marked as corrected                    |
| `source_packs[].freshness`         | When each source was last current                           |
| `source_packs[].unresolved_claims` | Statements nobody has confirmed                             |
| `artifact.markdown`                | The document. From `synthesis_draft` only                   |
| `artifact.json_payload`            | The document as data                                        |
| `artifact.remembered_memory_id`    | The saved memory, when `remember` was true                  |

### Checks and Gaps

`verification` says how well the sources cover the document:

| `verification.status` | Meaning                                                            |
| --------------------- | ------------------------------------------------------------------ |
| `pending`             | Not checked yet. From `synthesis_plan`, when it found every source |
| `gaps`                | At least one problem. Read `verification.gaps`                     |
| `pass`                | Every section has dated sources and no unconfirmed statements      |

Each gap names its section and a `reason`. One section can have several:

| `reason`                                                                                | Meaning                                                                                         |
| --------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `no_source_supports_requested_section`, `no_materialized_sources`, `no_citable_sources` | Nothing was found for the section                                                               |
| `required_source_ids_not_found`                                                         | The section does not use an ID you required. The search did not find it, or you may not read it |
| `missing_freshness_metadata`                                                            | A source has no date                                                                            |
| `unresolved_claim`                                                                      | A source contains a statement nobody has confirmed                                              |

## Errors

Saving needs permission to write. Viewers can plan, draft, and verify, but not save.

| [Reason](./index.md#errors-over-mcp) | What to do                                                  |
| ------------------------------------ | ----------------------------------------------------------- |
| `Project access denied: <id>`        | Use a project you can access                                |
| `missing_scope_key`                  | Name the project or the team to save it for, in `scope_key` |
| `Source observation is unavailable.` | There was not one source to cite, so nothing can be saved   |
