# MCP Tools: expand_neighbors and fetch_slice

Two tools for an agent that already holds some memories and needs what is next to them.
`expand_neighbors` finds the entries linked to them. `fetch_slice` reads one memory in full, or the
part around one passage.

```json
{
  "name": "expand_neighbors",
  "arguments": { "entity_ids": ["pattern_ba58fa50370f"], "depth": 2 }
}
```

```json
{
  "name": "fetch_slice",
  "arguments": { "entity_id": "decision_1f7b35da8d5d" }
}
```

Where these tools and [`explore`](./mcp-explore.md) take an ID, `raw_memory:<uuid>` stands for the
entry made from that memory. So does the `raw_memory_id` that `remember` returns.

A **passage** is a piece of a long memory. Sibyl cuts long memories into passages so that search can
match the part that answers a question. Each passage has its own ID.

If the question is "what do we know about X", call [`context`](./mcp-context.md) and read what it
gathers. Use these tools when you hold specific memories and want more. A good routine has at most
three rounds: find a starting set with `search` or `context`, widen it, and widen once more if you
still need to. Nothing enforces the three rounds.

## expand_neighbors

```typescript
interface ExpandNeighborsInput {
  entity_ids: string[]; // Where to start, at most 8
  relationship_types?: string[]; // Follow only these links, e.g. ["DEPENDS_ON"]
  types?: string[]; // Return only these entity types
  depth?: number; // Links to follow, 1 to 3, default 1
  limit?: number; // 1 to 24, default 8
  content_max_chars?: number; // Preview characters per neighbor, default 500
  include_incoming?: boolean; // default true
  project?: string; // Stay inside one project
}

interface ExpandNeighborsOutput {
  origins: string[]; // The IDs it started from
  unresolved: string[]; // IDs that do not exist, that you may not read, or past the first 8
  neighbors: {
    id: string;
    type: string;
    name: string;
    relationship: string; // Link type, SHARES_COMMUNITY, or MENTIONS
    direction: "outgoing" | "incoming";
    distance: number; // Links from the nearest starting point
    score: number; // Weight of the link, lower for each step away. Highest first
    content: string; // Preview
    project_id: string | null;
    metadata: Record<string, unknown>;
  }[];
  total: number;
  depth: number;
  limit: number;
  truncated: boolean; // There were more neighbors than limit
  filters: Record<string, unknown>;
  usage_hint: string;
}
```

- `types` filters what comes back, and the walk still passes through other types. Asking for
  decisions finds a decision that sits behind a task.
- `direction` describes the last link of the path. At `distance` 1 that is the link to your starting
  point. Further out, `incoming` means the neighbor points at the entry one step closer.
- A neighbor that is itself a passage has `passage_index`, `parent_entity_id`, and
  `widen_with: "fetch_slice"` in its metadata. Pass its ID to `fetch_slice` to read around it.

### What It Follows

Some links are followed in one direction only:

| Link                              | Followed                                                      |
| --------------------------------- | ------------------------------------------------------------- |
| `SUPPORTS`, `REQUIRES`, `DECIDES` | From the entry that has the link to the one it names          |
| `SUPERSEDES`                      | From the old entry to the one that replaced it                |
| All others                        | Both ways. With `include_incoming: false`, only away from you |

So a pattern that supports a decision leads to the decision, and the decision does not lead back to
the pattern. To see every direct link of an entry, use [`explore`](./mcp-explore.md) with
`mode: "related"`.

Leave `include_incoming` on unless you know which way the link points. Passages point at their
memory, and a new memory points at the one it replaces.

## fetch_slice

```typescript
interface FetchSliceInput {
  entity_id: string; // A memory, or a passage of one
  window?: number; // Passages to return, 1 to 64, default 3
  content_max_chars?: number; // Limit for all the text together, default 18000
  project?: string; // Read only inside this project
}

interface FetchSliceOutput {
  entity_id: string; // What you asked for
  parent_id: string; // The memory. Cite this
  parent_name: string;
  parent_type: string;
  passages: {
    id: string;
    name: string;
    content: string;
    passage_index: number | null;
    passage_total: number | null;
    breadcrumb: string | null; // Headings above the passage
    truncated: boolean;
  }[];
  window: number;
  sliced: boolean; // false when the memory was short enough to stay whole
  total: number; // Passages in this response
  window_start: number | null;
  passage_total: number | null; // Passages in the whole memory
  covers_parent: boolean; // true when these passages are the whole memory
  project_id: string | null;
  content_chars: number;
  filters: Record<string, unknown>;
  usage_hint: string;
}
```

- Given a passage, the window centers on it. Given a memory, it starts at the first passage.
- **Cite `parent_id`.** Passage IDs change whenever their memory is edited, so a citation to a
  passage goes stale.
- `covers_parent` can be `false` even when you have everything, for memories recorded as
  [operational experience](./rest-memory.md#operational-experience-capture). It is never `true` when
  something is missing, such as the end of a passage that `content_max_chars` cut. `truncated` marks
  that passage.

## What You Can Read

Both tools check every entry they return against your own access. Being in a project does not let
you read someone else's private memory in it, and a passage is exactly as readable as its memory.

A memory you cannot read also blocks the path through it. If the only route to a neighbor runs
through one, you do not get that neighbor, because receiving it would reveal that something sits
between.

## Limits and Errors

A `depth`, `limit`, or `window` outside its range is moved to the nearest allowed value, and the
response reports the value it used.

An ID that does not exist and an ID you may not read look the same. `expand_neighbors` lists both in
`unresolved`. `fetch_slice` fails with [`Entity not found: <id>`](./index.md#errors-over-mcp). A
memory that was marked out of date is treated the same way.

[`POST /api/search/expand`](./rest-search.md#expand-neighbors) and
[`POST /api/search/slice`](./rest-search.md#fetch-slice) do the same over REST.
