# MCP Tools: synthesis

Three tools that build a document out of what Sibyl knows, with a source cited for every line.

| Tool               | What you get                                                              |
| ------------------ | ------------------------------------------------------------------------- |
| `synthesis_plan`   | An outline, and the sources found for each section                        |
| `synthesis_draft`  | The same, plus the finished document, which you can also save as a memory |
| `synthesis_verify` | The same as the plan, plus a check for sections that lack sources         |

## Overview

Synthesis collects and arranges. It does not write prose. Sibyl searches for sources that fit each
section, lists them under the section's heading with a short excerpt and a citation, and reports
what it could not find. No language model is involved, so the output says only what your memories
say. To turn it into flowing text, give the draft to an agent.

Start with `synthesis_plan` to see which sections have sources. Then call `synthesis_draft`.

## Shared Request Schema

All three tools take these:

```typescript
interface SynthesisRequest {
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
  entity_ids?: string[]; // Sources to use whatever the search finds
  decision_ids?: string[];
  task_ids?: string[];
  artifact_ids?: string[];
  include_neighborhoods?: boolean; // Also use what those IDs link to (default true)

  // Saved with the request. They do not change the result
  depth?: "brief" | "standard" | "deep";
  constraints?: string[];
}

interface SectionSpec {
  title: string;
  prompt?: string; // What the section should cover. Used to find sources
  required_source_ids?: string[]; // Report a gap if these are not found
}
```

A section can also be a string, with `::` between the title and the prompt:
`"Background::Summarize the earlier approach"`.

### Output Types

```
documentation, report, briefing, roadmap, release_notes, audit_packet, handbook, custom
```

Each type has a built-in outline, used when you give no `required_sections`. For example,
`release_notes` has Highlights, Behavior Changes, Verification, and Known Gaps.

## Tool: synthesis_plan

```json
{
  "name": "synthesis_plan",
  "arguments": {
    "goal": "Document the memory loop for new contributors",
    "output_type": "documentation",
    "audience": "engineers new to the codebase",
    "project": "project_abc123",
    "required_sections": ["Capture::How memories are saved", "Recall::How memories come back"]
  }
}
```

## Tool: synthesis_draft

Takes the shared request and these:

```typescript
interface SynthesisDraftExtra {
  output_format?: "markdown" | "json"; // Default "markdown"
  remember?: boolean; // Save the document as a memory (default false)
  memory_scope?: "private" | "project"; // Who can read the saved document (default "private")
  scope_key?: string; // Project ID for project scope. Default is `project`
  tags?: string[]; // Tags for the saved document
}
```

```json
{
  "name": "synthesis_draft",
  "arguments": {
    "goal": "Release notes for 2.4.0",
    "output_type": "release_notes",
    "project": "project_abc123",
    "remember": true,
    "memory_scope": "project",
    "tags": ["release"]
  }
}
```

A document with no sources cannot be saved. Searches for later documents skip documents saved this
way, so Sibyl does not end up quoting itself. To build on one, name it in `artifact_ids`.

## Tool: synthesis_verify

Takes the shared request. Use it to check how well your memories cover a subject without producing a
document.

```json
{
  "name": "synthesis_verify",
  "arguments": {
    "goal": "Audit packet for the auth subsystem",
    "output_type": "audit_packet",
    "project": "project_abc123"
  }
}
```

## Response Schema

```typescript
interface SynthesisRunResponse {
  run_id: string;
  status: "planned" | "verified"; // "verified" only after every check passes
  request: SynthesisRequest;
  outline: {
    title: string; // Your goal
    output_type: string;
    audience: string | null;
    sections: SynthesisOutlineSection[];
  };
  source_packs: SynthesisSourcePack[]; // One for each section
  verification: SynthesisVerification;
  artifact?: SynthesisArtifact; // synthesis_draft only
}

interface SynthesisOutlineSection {
  section_id: string;
  title: string;
  prompt: string;
  source_query: string;
  source_ids: string[];
  gaps: SynthesisGap[];
}

interface SynthesisSourcePack {
  section_id: string;
  title: string;
  query: string;
  source_ids: string[];
  sources: SynthesisSourceReference[];
  hidden_count: number; // Left out: hidden, or you may not read them
  redaction_count: number; // Listed without their text, because it was redacted
  correction_count: number; // Left out: corrected or replaced by something newer
  correction_reasons: Record<string, number>;
  freshness: Record<string, string | null>; // When each source was last current
  unresolved_claims: string[]; // Statements nobody has confirmed
}

interface SynthesisSourceReference {
  id: string; // "graph_entity:<id>" or "raw_capture:<id>"
  type: string;
  name: string;
  content_preview: string; // The excerpt
  score: number;
  source: string | null;
  origin: string;
  relation: string | null;
  metadata: Record<string, any>;
}

interface SynthesisArtifact {
  artifact_id: string;
  format: "markdown" | "json";
  title: string;
  markdown: string; // The document
  json_payload: Record<string, any>; // The document as data
  source_ids: string[];
  section_source_ids: Record<string, string[]>;
  generated_text_hash: string; // SHA-256
  verification: SynthesisVerification;
  remembered_memory_id: string | null; // Set when `remember` was true
  remembered_source_id: string | null;
}
```

### Verification

```typescript
interface SynthesisVerification {
  status: "pending" | "gaps" | "pass";
  source_count: number;
  gap_count: number;
  gaps: SynthesisGap[];
}

interface SynthesisGap {
  section_id: string;
  title: string;
  reason: string;
  query: string;
  missing_source_ids: string[];
}
```

| Status    | Meaning                                                            |
| --------- | ------------------------------------------------------------------ |
| `pending` | Not checked yet. From `synthesis_plan`, when it found every source |
| `gaps`    | At least one problem. Read `gaps`                                  |
| `pass`    | Every section has dated sources and no unconfirmed statements      |

| Gap reason                                      | Meaning                                               |
| ----------------------------------------------- | ----------------------------------------------------- |
| `no_materialized_sources`, `no_citable_sources` | Nothing was found for the section                     |
| `required_source_ids_not_found`                 | An ID you named was not found, or you may not read it |
| `missing_freshness_metadata`                    | A source has no date                                  |
| `unresolved_claim`                              | A source contains a statement nobody has confirmed    |

## Errors

| Message                         | What to do                                                        |
| ------------------------------- | ----------------------------------------------------------------- |
| `Project access denied: <id>`   | Use a project you can access                                      |
| `missing_scope_key`             | You asked to save in project scope. Give `project` or `scope_key` |
| `principal_id is required`      | Saving needs a credential that belongs to a user                  |
| `Organization context required` | Sign in to an organization first                                  |

Saving also needs permission to write. Viewers can plan, draft, and verify, but not save.

## Related

- [mcp-context.md](./mcp-context.md) - Collect memories for a task
- [mcp-search.md](./mcp-search.md) - Find sources to name
- [rest-synthesis.md](./rest-synthesis.md) - The REST endpoints, including the project handbook
