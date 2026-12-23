# MCP Tools: expand_neighbors and fetch_slice

Two tools for an agent that already holds some memories and needs what is next to them.
`expand_neighbors` finds the entities linked to them. `fetch_slice` reads one memory in full, or the
part around one passage.

A **passage** is a piece of a long memory. Sibyl cuts long memories into passages so that search can
match the part that answers a question. Each passage has its own ID.

## When to Use Them

If the question is "what do we know about X", call [`context`](./mcp-context.md) and read what it
gathers. Use these tools when you hold specific memories and want more: the tasks blocking this one,
the decision a plan replaces, or the rest of a memory that a search matched in part.

A good routine has at most three rounds:

1. `search` or `context` finds a starting set.
2. `expand_neighbors` or `fetch_slice` widens it.
3. Widen once more if you still need to, then answer.

Nothing enforces the three rounds.

## Authorization

Both tools check every row they return against the caller's own access. Being in a project does not
let you read someone else's private memory in it.

An unreadable memory also blocks the path through it. If the only route to a neighbor runs through a
memory you cannot read, you do not get that neighbor, because receiving it would reveal that
something sits between.

A passage is exactly as readable as the memory it was cut from.

An ID that does not exist and an ID you may not read look the same: both land in `unresolved`, or
fail with the same "not found" error from `fetch_slice`.

## expand_neighbors

### Input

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
```

- Leave `include_incoming` on unless you know which way the link points. Passages point at their
  memory, and a task points at the one it depends on, so an outgoing-only walk misses them.
- `types` filters what comes back, and the walk still passes through other types. Asking for
  decisions finds a decision that sits behind a task.

### Output

```typescript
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
    score: number; // Weight of the link, lower for each step away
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

`direction` describes the last link of the path. At `distance` 1 that is the link to your starting
point. Further out, `incoming` means the neighbor points at the entity one step closer.

A neighbor that is itself a passage carries `passage_index`, `parent_entity_id`, and
`widen_with: "fetch_slice"` in its metadata. Pass its ID to `fetch_slice` to read around it.

### Examples

```python
expand_neighbors(["task_abc"], relationship_types=["DEPENDS_ON"])
expand_neighbors(["decision_1", "decision_2"], depth=2, limit=16)
expand_neighbors(["artifact_abc"], relationship_types=["PART_OF"])  # its passages
```

## fetch_slice

### Input

```typescript
interface FetchSliceInput {
  entity_id: string; // A memory, or a passage of one
  window?: number; // Passages to return, 1 to 64, default 3
  content_max_chars?: number; // Limit for all the text together, default 18000
  project?: string; // Read only inside this project
}
```

Given a passage, the window centers on it. Given a memory, the window starts at its first passage.

### Output

```typescript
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

**Cite `parent_id`.** Passage IDs change whenever their memory is edited, so a citation to a passage
goes stale.

A memory that was never cut comes back whole, with `sliced: false`.

`covers_parent` can be `false` even when you have everything, for memories recorded as
[operational experience](./rest-memory.md#operational-experience-capture). It is never `true` when
something is missing.

### Examples

```python
fetch_slice("passage_9f2c1b")  # three passages centered on this one
fetch_slice("decision_abc", window=5)  # the first five passages of this memory
```

## Limits

A `depth`, `limit`, or `window` outside its range is moved to the nearest allowed value, and the
response reports the value it used. A blank `entity_id` is an error.

## REST Equivalents

| Tool               | Endpoint                  |
| ------------------ | ------------------------- |
| `expand_neighbors` | `POST /api/search/expand` |
| `fetch_slice`      | `POST /api/search/slice`  |

Both take the same fields and apply the same limits. See [rest-search.md](./rest-search.md).
