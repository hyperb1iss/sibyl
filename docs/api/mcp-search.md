# MCP Tool: search

Searches by meaning across everything the caller can read: memories and tasks in the knowledge
graph, imported documentation, and the caller's own raw captures.

## Overview

`search` returns short previews ranked by relevance. To read one result in full, pass its `id` to
[`fetch_slice`](./mcp-traverse.md).

Every search names its reach. Pass `project` to search one project, or `all_projects: true` to
search every project you can access. A call with neither, or with both, is refused.

## Input Schema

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
  since?: string; // ISO timestamp with a timezone, e.g. 2026-01-01T00:00:00Z
  temporal_decay_days?: number; // Half-life, in days, of the boost for recent items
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

::: warning Write `since` with a time and a timezone

`2026-01-01T00:00:00Z` works. A date alone (`2026-01-01`) or a relative value (`7d`) is ignored
without an error, and the results are not filtered.

:::

### Entity Types

Any [entity type](../guide/entity-types.md) works in `types`. Common ones:

| Type         | What it holds                                 |
| ------------ | --------------------------------------------- |
| `episode`    | Something learned or observed                 |
| `decision`   | A choice and its reasons                      |
| `pattern`    | A reusable approach                           |
| `rule`       | Something that must always or never be done   |
| `procedure`  | Steps to follow                               |
| `task`       | Work with a status                            |
| `document`   | A passage from an imported documentation site |
| `raw_memory` | Text saved word for word                      |

Unknown types are ignored.

### Task Status Values

```
backlog, todo, doing, blocked, review, done, archived
```

## Response Schema

```typescript
interface SearchResponse {
  results: SearchResult[];
  total: number; // Candidates found for this request, not a count of everything stored
  query: string;
  filters: Record<string, any>; // Filters that applied, and details about how the search ran
  graph_count: number; // Results on this page from the knowledge graph
  document_count: number; // Results on this page from imported documents
  raw_memory_count: number; // Results on this page from raw memories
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
  score: number; // Orders the results of this search. Do not compare it across searches
  source?: string; // Where the item came from
  url?: string; // For documents
  result_origin: "graph" | "document" | "raw_memory";
  metadata: Record<string, any>;
  source_revision?: number;
}
```

## Usage Examples

### Search One Project

```json
{
  "name": "search",
  "arguments": {
    "query": "OAuth implementation patterns",
    "project": "project_abc123"
  }
}
```

**Response:**

```json
{
  "results": [
    {
      "id": "pattern_abc123",
      "type": "pattern",
      "name": "OAuth 2.0 PKCE Flow",
      "content": "The recommended OAuth flow for SPAs and mobile apps uses PKCE...",
      "score": 0.92,
      "result_origin": "graph",
      "metadata": {
        "category": "authentication",
        "languages": ["typescript", "python"]
      }
    }
  ],
  "total": 1,
  "query": "OAuth implementation patterns",
  "filters": { "scope": "project", "project": "project_abc123" },
  "graph_count": 1,
  "document_count": 0,
  "raw_memory_count": 0,
  "limit": 10,
  "offset": 0,
  "has_more": false,
  "usage_hint": "Results show previews. To get full content, use: sibyl show <id>"
}
```

### Search Tasks by Status

```json
{
  "name": "search",
  "arguments": {
    "query": "authentication",
    "types": ["task"],
    "project": "project_abc123",
    "status": "todo,doing"
  }
}
```

If you do not know the project's ID, find it with `explore(mode="list", types=["project"])`.

### Search Documentation Only

```json
{
  "name": "search",
  "arguments": {
    "query": "Next.js middleware configuration",
    "types": ["document"],
    "source_name": "next-docs",
    "all_projects": true
  }
}
```

### Search Recent Knowledge

```json
{
  "name": "search",
  "arguments": {
    "query": "debugging insights",
    "types": ["episode"],
    "all_projects": true,
    "since": "2026-12-01T00:00:00Z"
  }
}
```

## What Gets Searched

- **Knowledge graph:** entities in the projects you named.
- **Documents:** pages imported into the organization. Documents belong to the whole organization,
  so `project` does not narrow them. When you filter by `category`, `status`, `project`, `assignee`,
  `source`, or `since`, documents are left out unless `types` includes `document` or you name a
  document source.
- **Raw memories:** your own private captures. They are searched when you give no `types`, or when
  `types` includes `raw_memory`. The REST endpoint can search
  [other scopes and imported mail](./rest-search.md#raw-memory-filters).

If one of the three fails or runs out of time, the others still answer, and `filters` records the
failure.

## Error Handling

| Message                                                     | What to do                             |
| ----------------------------------------------------------- | -------------------------------------- |
| `Memory retrieval reads one project. Pass project=<id> ...` | Add `project`, or `all_projects: true` |
| `Choose project or all_projects, not both.`                 | Remove one                             |

`search` has no `offset`. To page through results, use
[`POST /api/search`](./rest-search.md#pagination).

## Related

- [mcp-context.md](./mcp-context.md) - Gather context for a goal in one call
- [mcp-explore.md](./mcp-explore.md) - Browse without a query
- [mcp-traverse.md](./mcp-traverse.md) - Read a result in full, or find what surrounds it
- [rest-search.md](./rest-search.md) - The REST endpoints
