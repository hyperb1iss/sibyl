# MCP Tool: crawl_docs

Reads a documentation site into Sibyl, so that search can quote it. See
[Sources](../guide/sources.md). You must be an organization owner, admin, or member, and an API key
must be [allowed to write over MCP](./auth-api-keys.md#scopes). A key bound to projects or memory
spaces can only run `link_graph_status`.

```json
{
  "name": "crawl_docs",
  "arguments": {
    "action": "crawl",
    "url": "https://docs.example.com",
    "depth": 3,
    "patterns": ["/api/*", "/guides/*"],
    "exclude": ["/api/old/*"],
    "max_pages": 200
  }
}
```

```typescript
interface CrawlDocsInput {
  action: "crawl" | "sync" | "refresh" | "link_graph" | "link_graph_status";
  url?: string;
  depth?: number;
  max_pages?: number;
  patterns?: string[];
  exclude?: string[];
  name?: string;
  description?: string;
  generate_embeddings?: boolean;
  source_id?: string;
  max_chunks?: number;
  create_new_entities?: boolean;
  idempotency_key?: string;
}
```

| `action`            | `source_id`                         | Does                                                                 |
| ------------------- | ----------------------------------- | -------------------------------------------------------------------- |
| `crawl`             | -                                   | Reads a site, or reads it again                                      |
| `sync`              | The source                          | Recounts its stored pages and corrects its status. Visits no website |
| `refresh`           | -                                   | Runs `sync` for every source                                         |
| `link_graph`        | The source, or none for all sources | Finds the entities that crawled pages mention, and links them        |
| `link_graph_status` | -                                   | Says how many passages are still waiting                             |

An argument that the action does not take is an error, and nothing is done. `idempotency_key`, up to
255 characters, works with every action: send the same one when you retry.

## Arguments for a crawl

| Argument              | Default                        | Description                                        |
| --------------------- | ------------------------------ | -------------------------------------------------- |
| `url`                 | Required                       | Where to start                                     |
| `depth`               | 2, or the depth the source has | Links to follow from there, 1 to 5                 |
| `max_pages`           | 50                             | Up to 500                                          |
| `patterns`            | -                              | Follow only pages that match at least one of these |
| `exclude`             | -                              | Skip pages that match any of these                 |
| `name`, `description` | From the site                  | How the source is listed                           |
| `generate_embeddings` | true                           | Make the pages searchable by meaning               |

A pattern that starts with `/` is compared with the path of a page, and any other with its whole
address. If the URL is already a source, it is crawled again and keeps the patterns and the depth
from the first time. A `depth` you give then counts for this crawl only. The result has `source_id`,
`status: "queued"`, `job_id`, and `created` in `data`.

`link_graph` takes `max_chunks` (default 1000), the number of passages to process in this call, and
`create_new_entities` (default false), which also creates entities for things the graph does not
have yet.

## Result

```typescript
interface CrawlDocsResult {
  success: boolean; // false when it was refused. `message` says why
  action: string;
  entity_id?: string; // The source, for sync and link_graph
  message: string;
  data: Record<string, any>;
  timestamp?: string;
}
```
