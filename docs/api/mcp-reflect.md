# MCP Tool: reflect

Splits a block of session notes into proposed memories, and saves them if you ask.

## Overview

Use [`remember`](./mcp-remember.md) when you know the one thing you want to keep. Use `reflect` at
the end of a session, when your notes hold several.

`reflect` divides the notes into sentences and points, and sorts each one by the words in it:
"decided" makes a decision, "maybe" makes an idea, a file name makes an artifact. No language model
reads the notes, so write plainly, one point at a time. Lines it does not recognize are left out. If
it recognizes none, it proposes the notes as a single `session`.

By default nothing is saved. You get the proposals back to look at.

## Input Schema

```typescript
interface ReflectInput {
  content: string; // Your notes

  source_title?: string; // Default "Session reflection"
  intent?: ContextIntent; // Recorded with the proposals. Default "general"
  domain?: string; // Subject area
  project?: string; // Project ID. Required when persist is true

  // Links
  related_to?: string[];
  task_ids?: string[];
  active_task?: boolean; // Link to the task in progress (default true)
  cited_ids?: string[]; // Memories that helped you in this session

  // Saving
  persist?: boolean; // Default false
  persist_source?: boolean; // Also save the notes themselves (default true)
  persist_review?: boolean; // Save as proposals waiting for review (default false)

  limit?: number; // 1 to 25 proposals, default 12
}
```

### Intent Values

```
build, plan, ideate, research, debug, decide, learn, general
```

The intent is stored with each proposal. It does not change what is extracted.

## Persistence Modes

| `persist` | `persist_review` | What happens                                                                                    |
| --------- | ---------------- | ----------------------------------------------------------------------------------------------- |
| `false`   | either           | Nothing is saved                                                                                |
| `true`    | `false`          | Each proposal becomes a memory, and search can find it                                          |
| `true`    | `true`           | Proposals wait in the review queue until someone, or the scheduled reflection job, accepts them |

When `persist` is true, `persist_source` also saves your notes, and each memory names them as its
source.

Saved memories follow the project's default memory scope, as they do for
[`remember`](./mcp-remember.md#memory-scope).

`cited_ids` records that those memories were useful, even when `persist` is false. Sibyl uses this
when it ranks memories later.

## Active Task Linking

With `persist` and `active_task` on, saved memories are linked to the project's task in `doing`
status, if there is exactly one. Use `task_ids` to name tasks yourself.

## Response Schema

```typescript
interface ReflectResponse {
  source_title: string;
  source_id: string | null; // The saved notes, when persist_source applied
  intent: string;
  domain: string | null;
  project: string | null;
  candidates: ReflectionCandidate[];
  total_candidates: number;
  persisted_count: number; // How many were saved
  citation_usage?: object; // Present when you sent cited_ids
  usage_hint: string;
  markdown: string; // The same result as readable text
}

interface ReflectionCandidate {
  kind: string; // decision, task, plan, idea, claim, procedure, artifact, or session
  title: string;
  content: string;
  reason: string; // Why it was extracted
  confidence: number; // 0 to 1, fixed for each kind of match
  tags: string[];
  metadata: Record<string, any>;
  raw_source_ids: string[];
  suggested_memory_scope: string | null;
  suggested_scope_key: string | null;
  review_state: string; // pending, promoted, ...
  persisted_id: string | null; // The saved memory
  claim_records: ClaimRecord[];
  reflection_findings: ReflectionFinding[];
  relationship_records: ReflectionRelationshipRecord[];
  sensitivity_flags: string[];
}
```

If you may not write in the target scope, the proposals still come back, with `persisted_count: 0`
and the reason in each one's `metadata`.

## Usage Examples

### See What Would Be Saved

```json
{
  "name": "reflect",
  "arguments": {
    "content": "Imports stall because the source has more than 5000 documents. Decided to add resumable jobs. Maybe the adapter contract should expose a progress callback.",
    "source_title": "Crawler debugging session",
    "intent": "debug",
    "project": "project_abc123"
  }
}
```

### Save the Results

```json
{
  "name": "reflect",
  "arguments": {
    "content": "Decided to store sessions in SurrealDB. Next: migrate the cache.",
    "source_title": "Storage session",
    "project": "project_abc123",
    "persist": true
  }
}
```

### Save Them for Review

```json
{
  "name": "reflect",
  "arguments": {
    "content": "Maybe split the worker into two services. Possible: move the queue out of process.",
    "source_title": "Planning call notes",
    "project": "project_abc123",
    "persist": true,
    "persist_review": true
  }
}
```

## Errors

| Message                                                        | Cause                                                                         |
| -------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `Project is required when MCP credentials are project-scoped.` | `persist` is true and there is no `project`. You see this with any credential |
| `organization_write_forbidden`                                 | You are a viewer. Viewers cannot call `reflect`, even without `persist`       |
| `api_key_memory_space_denied`                                  | The API key is not allowed to write in the target scope                       |

## Related

- [mcp-remember.md](./mcp-remember.md) - Save one memory
- [mcp-context.md](./mcp-context.md) - Bring memories back for a goal
- [rest-memory.md](./rest-memory.md) - The REST endpoints, including review and promotion
