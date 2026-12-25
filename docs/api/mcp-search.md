# MCP Tool: search

Searches by meaning across everything you can read: memories and tasks, imported documentation, and
your own raw memories. It returns short previews. To read one result in full, pass its `id` to
[`fetch_slice`](./mcp-traverse.md#fetch-slice).

```json
{
  "name": "search",
  "arguments": {
    "query": "database pool",
    "project": "project_ff36e7926972"
  }
}
```

Every search names its reach. Pass `project` to search one project, or `all_projects: true` to
search every project you can access. A call with neither, or with both, is refused. If you do not
know the project's ID, find it with `explore(mode="list", types=["project"])`.

## Arguments

```typescript
interface SearchInput {
  query: string; // What you are looking for, in plain words

  // Reach: exactly one of these
  project?: string; // Search this project
  all_projects?: boolean; // Search every project you can read (default false)

  // Narrow by kind
  types?: string[]; // Entity types, "document", or "raw_memory"
  language?: string; // Programming language
  category?: string; // Matches any part of the category

  // Narrow tasks
  status?: string; // One status, or several separated by commas
  assignee?: string;

  // Narrow documents
  source?: string; // Entities imported from this source ID
  source_id?: string; // Documents from this source UUID
  source_name?: string; // Documents whose source name contains this

  // Time
  since?: string; // An age ("24h", "7d", "2w"), or an ISO date or time
  temporal_decay_days?: number; // Age in days at which the boost for recent items has fallen to 37%
  boost_recent?: boolean; // Rank recent items higher (default true)

  // Output
  limit?: number; // 1 to 50, default 10
  include_content?: boolean; // Default true
  content_max_chars?: number; // Preview length, 0 to 50000, default 500

  // What to search
  include_documents?: boolean; // Default true
  include_graph?: boolean; // Default true
  use_enhanced?: boolean; // Combine meaning, keywords, and graph links (default true)
}
```

- `types` takes any [entity type](../guide/knowledge-graph.md#entity-types). Unknown ones are
  ignored.
- `status` takes `backlog`, `todo`, `doing`, `blocked`, `review`, `done`, and `archived`.
- There is no `offset`. To page through results, use
  [`POST /api/search`](./rest-search.md#search-by-meaning).

Open work about a subject, for example:

```json
{
  "name": "search",
  "arguments": {
    "query": "sign-in",
    "types": ["task"],
    "status": "todo,doing",
    "since": "7d",
    "all_projects": true
  }
}
```

## Result

```typescript
interface SearchResponse {
  results: SearchResult[];
  total: number; // Candidates found for this request, not a count of everything stored
  query: string;
  filters: Record<string, any>; // Filters that applied, and details about how the search ran
  graph_count: number; // Results from the knowledge graph
  document_count: number; // Results from imported documents
  raw_memory_count: number; // Results from raw memories
  limit: number;
  offset: number; // Always 0 over MCP
  has_more: boolean;
  usage_hint: string;
}

interface SearchResult {
  id: string;
  type: string;
  name: string;
  content: string; // Cut to content_max_chars
  score: number; // Orders the results of this search. It has no fixed range
  source?: string; // Where the item came from
  url?: string; // For documents
  result_origin: "graph" | "document" | "raw_memory";
  metadata: Record<string, any>;
  source_revision?: number;
}
```

To [correct a memory](./mcp-manage.md#memory-corrections), take `metadata.raw_memory_id`, or the
`id` itself when it starts with `raw_memory:`.

[The REST page](./rest-search.md#search-by-meaning) has a real response.

## What Gets Searched

- **Knowledge graph:** entities in the projects you named.
- **Documents:** pages imported into the organization. They belong to the whole organization, so
  `project` does not narrow them. When you filter by `category`, `status`, `project`, `assignee`,
  `source`, or `since`, documents are left out unless `types` includes `document` or you name a
  document source.
- **Raw memories:** your own private ones. They are searched when you give no `types`, or when
  `types` includes `raw_memory`. The REST endpoint can search
  [other scopes and imported mail](./rest-search.md#raw-memory-filters).

If one of the three fails or runs out of time, the others still answer, and `filters` records the
failure.

## Errors

| [Reason](./index.md#errors-over-mcp)                        | What to do                             |
| ----------------------------------------------------------- | -------------------------------------- |
| `Memory retrieval reads one project. Pass project=<id> ...` | Add `project`, or `all_projects: true` |
| `Choose project or all_projects, not both.`                 | Remove one                             |
| `since must be a date such as 2026-03-15, or an age...`     | Write `since` as in the example above  |
