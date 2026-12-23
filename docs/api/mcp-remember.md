# MCP Tool: remember

Saves something worth knowing later: a decision, a lesson, a plan, a fact.

## Overview

`remember` is how an agent writes to Sibyl. Its partner is [`context`](./mcp-context.md), which
brings memories back when someone starts related work.

Each call stores two things:

1. **A raw memory:** your exact words. This is the record that can be corrected and audited.
2. **A graph entity** made from it, which search and context find.

Every call needs a `project`. Find the ID with `explore(mode="list", types=["project"])`.

## Input Schema

```typescript
interface RememberInput {
  title: string; // Up to 200 characters
  content: string; // Up to 50,000 characters
  project: string; // Project ID. The schema marks it optional, but calls without it are refused

  kind?: MemoryKind; // Default "episode"
  domain?: string; // Subject area, e.g. "authentication"
  tags?: string[]; // For browsing. Tags do not affect search ranking
  metadata?: Record<string, any>;

  // Links
  related_to?: string[]; // IDs to link, such as "supersedes:decision_abc"
  task_ids?: string[]; // Tasks this memory belongs to
  active_task?: boolean; // Link to the task in progress (default true)

  // Being found later
  retrieval_keys?: string[]; // Exact strings people will search for
  probes?: string[]; // Questions this memory must answer, at most 5

  // Shape
  spans?: { start: number; end: number; label?: string }[]; // Where its sections begin and end
  atomic?: boolean; // Never cut this memory into passages (default false)

  // Lifetime and retries
  expires?: string; // "30m", "2h", "1d". From 1 minute to 30 days
  idempotency_key?: string; // Up to 255 characters
}
```

### Memory Kinds

| Kind                | Save                                        |
| ------------------- | ------------------------------------------- |
| `episode` (default) | Something learned or observed               |
| `decision`          | A choice and its reasons                    |
| `plan`              | Steps, order, and milestones                |
| `idea`              | A possibility nobody has settled            |
| `claim`             | One fact that can be checked                |
| `procedure`         | Steps to follow again                       |
| `pattern`           | A reusable approach                         |
| `rule`              | Something that must always or never be done |
| `artifact`          | A file, document, or other work product     |
| `session`           | Where a piece of work stands                |
| `domain`            | A subject area                              |

## Memory Scope

The project decides who can read the memory, through its default memory scope:

- `private`: only you. New projects start this way.
- `project`: everyone with access to the project. You need at least `project_contributor` there.
  Without it, the memory stays private to you.

`memory_scope` in the response says which one applied, and `scope_resolution` says why. A project
maintainer changes the default in [Project Settings](./auth-authorization.md#project-settings).
`remember` has no scope argument. To choose the scope for one memory, use
[`POST /api/memory/raw`](./rest-memory.md#remember-raw-memory).

## Options

### Links

`related_to` takes IDs. An ID can carry a word that says what this memory does to the other one,
such as `supersedes:` or `supports:`. [The add page](./mcp-add.md#links) lists them.

With `active_task` on, the memory is linked to the project's task in `doing` status, if there is
exactly one. Use `task_ids` to name tasks yourself.

### Retrieval Keys

Search works by meaning, so it can miss an exact string such as an error code, an environment
variable, or a commit hash. List those in `retrieval_keys`. A query containing one of them finds
this memory, ignoring upper and lower case. The limit is 16 keys of 200 characters each.

### Probes

A probe is a question this memory should answer. After saving, Sibyl runs each one as a search and
reports in `probe_rehearsal` where the memory ranked, or that it did not come back. If it did not,
reword the memory while you still have the context. Probes make the call wait until the memory is
stored.

### Spans and Atomic

Sibyl cuts long memories into passages so that search can match one part. To set the cuts yourself,
give `spans` as character positions in `content` after leading and trailing spaces are removed. They
must cover the whole text in order, with no gaps or overlaps. An invalid plan is refused.

Set `atomic` for text that only makes sense whole. You cannot use `spans` and `atomic` together.

### Expiry

Use `expires` for something true only for now, such as an incident or a deploy freeze. When the time
passes, the memory is marked out of date and stops coming back in searches and context.

### Idempotency Key

Send the same `idempotency_key` when you retry after a timeout. If the first call went through, you
get its response again and nothing is saved twice.

## Response Schema

```typescript
interface RememberResponse {
  success: boolean;
  id: string | null; // The graph entity
  message: string;
  timestamp: string;
  conflicts: ConflictWarning[]; // Similar memories. See mcp-add.md
  raw_memory_id: string; // The raw memory. Use this ID to correct it
  raw_source_id: string; // Where it came from, e.g. "mcp:remember:decision"
  memory_scope: "private" | "project";
  scope_resolution: string;
  policy_reason: string; // The rule that allowed the write
  probe_rehearsal?: object;
  mutation_receipt: object;
}
```

## Usage Examples

### Remember a Decision

```json
{
  "name": "remember",
  "arguments": {
    "title": "Use PKCE for the SPA sign-in",
    "content": "Decided to use the Authorization Code flow with PKCE for the single-page app. The implicit flow is deprecated and exposes tokens in the URL. PKCE works without a client secret.",
    "kind": "decision",
    "project": "project_abc123",
    "domain": "authentication"
  }
}
```

### Remember a Fix, With the Error Code

```json
{
  "name": "remember",
  "arguments": {
    "title": "Login fails with AUTH_4031 after a clock change",
    "content": "Tokens were rejected because the server clock ran five minutes behind. Restarting the time service fixed it.",
    "project": "project_abc123",
    "retrieval_keys": ["AUTH_4031"],
    "probes": ["why are new tokens rejected right after login"],
    "task_ids": ["task_xyz789"]
  }
}
```

### Remember Something Temporary

```json
{
  "name": "remember",
  "arguments": {
    "title": "Staging is frozen for the load test",
    "content": "Do not deploy to staging until the load test ends.",
    "project": "project_abc123",
    "expires": "4h"
  }
}
```

## Correcting a Memory

To mark a memory wrong or out of date, or to replace it, call `manage` with the
[`correct_memory`](./mcp-manage.md#memory-corrections) action.

## Errors

| Message                                                        | Cause                                                       |
| -------------------------------------------------------------- | ----------------------------------------------------------- |
| `Project is required when MCP credentials are project-scoped.` | The call has no `project`. You see this with any credential |
| `organization_write_forbidden`                                 | You are a viewer in this organization                       |
| `api_key_memory_space_denied`                                  | The API key is not allowed to write in this memory's scope  |

## Related

- [mcp-context.md](./mcp-context.md) - Bring memories back for a goal
- [mcp-reflect.md](./mcp-reflect.md) - Turn session notes into several memories
- [mcp-add.md](./mcp-add.md) - Create tasks, epics, and other entities
- [rest-memory.md](./rest-memory.md) - The REST endpoints
