# MCP Tool: explore

Browses the knowledge graph without a search query: list what exists, see what one entry links to,
and order a task's dependencies. To find something by what it says, use [`search`](./mcp-search.md).

```json
{
  "name": "explore",
  "arguments": {
    "mode": "list",
    "types": ["task"],
    "project": "project_ff36e7926972",
    "status": "todo,doing"
  }
}
```

| `mode`         | Answers                                                                                                |
| -------------- | ------------------------------------------------------------------------------------------------------ |
| `list`         | Which entries match these filters? Archived tasks are left out                                         |
| `related`      | What does this entry link to directly?                                                                 |
| `dependencies` | What must be done before this task?                                                                    |
| `traverse`     | The same direct links as `related`. For links further out, use [`expand_neighbors`](./mcp-traverse.md) |

Everyone can call it, and it shows only what you may read. To find the ID of a project, which most
other tools need, list them with `"types": ["project"]`.

## Arguments

```typescript
interface ExploreInput {
  mode?: "list" | "related" | "traverse" | "dependencies"; // default "list"

  // For list
  types?: string[]; // Default: pattern, rule, template, and topic
  project?: string;
  status?: string; // One status, or several separated by commas
  language?: string;
  category?: string;

  // For related, traverse, and dependencies
  entity_id?: string; // Where to start
  relationship_types?: string[]; // Follow only these links
  depth?: number; // Accepted, 1 to 3, but it changes no mode's results

  limit?: number; // 1 to 1000, default 50
}
```

`types` takes any [entity type](../guide/knowledge-graph.md#entity-types).
[The REST endpoint](./rest-search.md#graph-exploration) can also filter by epic, priority,
complexity, feature, and tags, and can page through long lists.

### Relationship Types

Each link in the graph has a type. These are the ones you are most likely to filter by. Unknown
types are ignored.

| Type                              | Links                                         |
| --------------------------------- | --------------------------------------------- |
| `BELONGS_TO`                      | An entity to its project, a task to its epic  |
| `CONTAINS`                        | A project to its epics, an epic to its tasks  |
| `DEPENDS_ON`                      | A task to one that must be done first         |
| `RELATED_TO`, `REFERENCES`        | Knowledge to what it mentions                 |
| `SUPERSEDES`, `CONTRADICTS`       | A memory to one it replaces or disagrees with |
| `REQUIRES`, `SUPPORTS`, `DECIDES` | A claim or decision to what it rests on       |
| `PART_OF`                         | A passage to the memory it was cut from       |
| `DERIVED_FROM`, `DOCUMENTED_IN`   | Knowledge to its source                       |

## Result

```typescript
interface ExploreResponse {
  mode: string;
  entities: EntitySummary[] | RelatedEntity[];
  total: number; // How many are in this response
  filters: Record<string, any>;
  limit: number;
  offset: number;
  has_more: boolean;
  actual_total?: number; // Everything that matches, when one page holds it all
  next_offset?: number; // Where the next page starts. Used by the REST endpoint
}

// From list and dependencies
interface EntitySummary {
  id: string;
  type: string;
  name: string;
  description: string; // Cut to 200 characters
  metadata: Record<string, any>;
  revision?: number; // Goes up with every change. Send it as expected_revision
}

// From related and traverse
interface RelatedEntity {
  id: string;
  type: string;
  name: string;
  relationship: string;
  direction: "outgoing" | "incoming";
  distance: number; // Always 1
}
```

- `outgoing` means that the link starts at the entry you asked about. `incoming` means that it
  points there.
- A page of `list` can hold fewer than `limit` entries while `has_more` is true, because entries you
  may not read are removed after the page is fetched.

### Dependencies

`dependencies` lists a task and everything it depends on, however long the chain. The task you asked
about comes first, and the tasks it rests on come later, so read the list from the end to get a
working order. `metadata` says how far away each one is:

```json
{
  "mode": "dependencies",
  "entities": [
    {
      "id": "task_72ce6db8bb63",
      "type": "task",
      "name": "Handle the OAuth callback",
      "description": "Exchange the code for a token, with PKCE.",
      "metadata": { "status": "doing", "depth": 0, "is_root": true, ... },
      "revision": 3
    },
    {
      "id": "task_653a9c5403fb",
      "type": "task",
      "name": "Register the app with the provider",
      "description": "Ask for a client ID and a redirect address.",
      "metadata": { "status": "done", "depth": 1, "is_root": false, ... },
      "revision": 5
    }
  ],
  "total": 2,
  ...
}
```

If tasks depend on each other in a circle, `filters.circular_dependencies` names the links that
close it.

## When Nothing Comes Back

`explore` answers with an empty list where you might expect an error:

- The `entity_id` does not exist, or you may not read it.
- `related`, `traverse`, or `dependencies` was called without an `entity_id`. `filters.error` says
  `entity_id required for related/traverse mode`.
- `list` was called without `types`. It then looks only for patterns, rules, templates, and topics.
