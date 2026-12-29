# MCP Tool: remember

Saves something worth knowing later: a decision, a lesson, a plan, a fact. Its partner is
[`context`](./mcp-context.md), which brings memories back when someone starts related work.

```json
{
  "name": "remember",
  "arguments": {
    "title": "Session cookies must stay SameSite=Lax",
    "content": "SameSite=Strict broke the return from single sign-on.",
    "kind": "decision",
    "project": "project_ff36e7926972"
  }
}
```

Every call needs a `project`. Find the ID with `explore(mode="list", types=["project"])`. Viewers
cannot save.

Each call stores two things:

1. **A raw memory:** your exact words. This is the record that can be corrected and audited.
2. **A graph entity** made from it, which search and context find.

## Arguments

```typescript
interface RememberInput {
  title: string; // Up to 200 characters
  content: string; // Up to 50,000 characters
  project: string; // Project ID. The schema marks it optional, but calls without it are refused

  memory_scope?: "private" | "project"; // Who can read it. Default: the project's setting
  kind?: MemoryKind; // Default "episode"
  domain?: string; // Subject area, e.g. "authentication"
  tags?: string[]; // For browsing. Tags do not affect search ranking
  // Your own data. A key named "metadata" is refused, and one that says who reads the memory
  metadata?: Record<string, any>;

  // Links
  related_to?: string[]; // IDs to link, such as "supports:decision_1f7b35da8d5d"
  task_ids?: string[]; // Tasks this memory belongs to
  active_task?: boolean; // Link to the task in progress (default true)

  // Being found later
  retrieval_keys?: string[]; // Exact strings people will search for
  probes?: string[]; // Questions this memory must answer, at most 5

  // Shape
  spans?: { start: number; end: number; label?: string }[]; // Where its sections begin and end
  atomic?: boolean; // Never cut this memory into passages (default false)

  // Lifetime and retries
  expires?: string; // "30m", "2h", "1d". From 1 minute to 30 days. "never" removes an end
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
| `error_pattern`     | An error, its cause, and what solved it     |
| `pattern`           | A reusable approach                         |
| `rule`              | Something that must always or never be done |
| `artifact`          | A file, document, or other work product     |
| `session`           | Where a piece of work stands                |
| `domain`            | A subject area                              |

## Memory Scope

`memory_scope` says who can read the memory:

- `private`: only you find it. The organization's owners and whoever runs the server
  [can still read it](../guide/sharing-memory.md#who-can-read-what).
- `project`: every member of the organization. You need at least `project_contributor` in the
  project, or the call is refused.

Without `memory_scope`, the project's default decides. New projects start with `private`, and a
project maintainer changes that in [Project Settings](./auth-authorization.md#project-settings).
When the default is `project` and you are not a contributor there, the memory stays private to you.
An API key that may write project memory but no private memory saves for the project, whatever the
default is. So name `private` when it matters: such a key is then refused, and nothing is shared.

`memory_scope` in the result says which one applied. `scope_resolution` says why, when you did not
name one. For a team, a memory space, or the whole organization, use
[`POST /api/memory/raw`](./rest-memory.md#remember-raw-memory).

A second memory with the title and kind of one you saved before changes that one. Without
`memory_scope` it keeps its readers, and `scope_resolution` is `stored_entry_keeps_scope`. When the
new text would be private and others read that entry, the call is refused and nothing is saved. Use
another title, or save with the scope that the message names.

When you name `project` for a memory that only you could read, others see what this call sends, and
nothing else that you wrote before. `left_out` in the result holds
[what was taken off](./rest-entities.md#share-an-entity-that-is-private-to-you).

## Options

- **Links.** An ID in `related_to` can carry a word that says what this memory does to the other
  one, such as `supersedes:` or `supports:`. [The add page](./mcp-add.md#links) lists them. With
  `active_task` on, the memory is linked to the project's task in `doing` status, if there is
  exactly one.
- **Retrieval keys.** Search works by meaning, so it can miss an exact string such as an error code
  or a commit hash. A query that contains one of your `retrieval_keys` finds this memory, whatever
  the upper and lower case. The limit is 16 keys of 200 characters each.
- **Probes.** After saving, Sibyl runs each probe as a search, and reports in `probe_rehearsal`
  where the memory ranked, or that it did not come back. If it did not, reword the memory while you
  still have the context. Probes make the call wait until the memory is stored.
- **Spans and atomic.** Sibyl cuts long memories into passages so that search can match one part. To
  set the cuts yourself, give at least two `spans`, as character positions in `content` after
  leading and trailing spaces are removed. They must cover the whole text in order, with no gaps or
  overlaps. Set `atomic` for text that only makes sense whole. You cannot use both. `atomic` holds
  until you remember the same title with `atomic: false`.
- **Expiry.** Use `expires` for something true only for a while, such as an incident or a deploy
  freeze. When the time passes, the memory is marked out of date and stops coming back. An entry
  that it replaced with `supersedes:` then comes back, unless somebody marked the new memory out of
  date before its time. To prolong a freeze, replace it with a new one. The usual entry then stays
  away until the last of them is over. If you remember the same title again without `expires`, the
  entry still ends when it was going to, and the answer names the date in `expires_at`. Send
  `expires` to give it another end, or `never` to keep it for good. In its last minute the entry
  counts as over: what you save then stays, unless you send `expires`.
- **Idempotency key.** Send the same key when you retry after a timeout. If the first call went
  through, you get its response again and nothing is saved twice.

For example, a fix that must be found by its error code:

```json
{
  "name": "remember",
  "arguments": {
    "title": "Login fails with AUTH_4031 after a clock change",
    "content": "Tokens were rejected because the server clock ran five minutes behind. Restarting the time service fixed it.",
    "project": "project_ff36e7926972",
    "retrieval_keys": ["AUTH_4031"],
    "probes": ["why are new tokens rejected right after login"]
  }
}
```

## Result

```typescript
interface RememberResponse {
  success: boolean;
  id: string | null; // The graph entity
  failure: "refused" | "name_taken" | "name_shared" | "unfinished" | null; // Why success is false
  message: string; // "Added: Storefront sessions last 30 days (links and search by meaning follow)"
  timestamp: string;
  conflicts: ConflictWarning[]; // Similar memories. See the add page
  background_jobs: Record<string, any>; // Jobs that finish the write
  revision: number | null;
  raw_memory_id: string; // The raw memory. Use this ID to correct it
  raw_source_id: string; // Where it came from, e.g. "mcp:remember:decision"
  memory_scope: string; // "private" or "project", or what the entry you changed has
  scope_resolution: string | null; // null when you named memory_scope
  policy_reason: string; // The rule that allowed the write
  probe_rehearsal: object | null;
  left_out: Record<string, any> | null; // What was taken off when you shared a private memory
  mutation_receipt: { applied: boolean; revision: number | null /* and more */ };
}
```

The raw memory and the graph entity are both stored when the call returns, and
`mutation_receipt.applied` is `true` only then. Its `revision` is the raw memory's. To mark a memory
wrong or out of date, or to replace it, call `manage` with
[`correct_memory`](./mcp-manage.md#memory-corrections) and the `raw_memory_id`.

When `failure` is `unfinished`, the raw memory is saved and the graph entity may not be. If you sent
an `idempotency_key`, call again with the same one, and the server finishes that memory.
[`add`](./mcp-add.md#result) explains the other values.

## Errors

| [Reason](./index.md#errors-over-mcp)                | Cause                                                        |
| --------------------------------------------------- | ------------------------------------------------------------ |
| `Project is required: pass project=<id>...`         | The call has no `project`. You see this with any credential  |
| `Related entity not found: <id>`                    | An ID in `related_to` does not exist, or you may not read it |
| `Replacing <id> takes the right to correct it, ...` | `supersedes:` names an entry that you may not correct        |
| `unverified_membership`                             | `memory_scope` is `project`, and you cannot write there      |
| `organization_write_forbidden`                      | You are a viewer in this organization                        |
| `api_key_memory_space_denied`                       | The API key is not allowed to write in this memory's scope   |
