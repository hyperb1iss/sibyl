# MCP Tool: explore

Browses the knowledge graph without a search query. Use it to list what exists, see what one entity
links to, and order a task's dependencies.

## Overview

| Mode           | Answers                                                                                                |
| -------------- | ------------------------------------------------------------------------------------------------------ |
| `list`         | Which entities match these filters?                                                                    |
| `related`      | What does this entity link to directly?                                                                |
| `dependencies` | What must be done before this task?                                                                    |
| `traverse`     | The same direct links as `related`. For links further out, use [`expand_neighbors`](./mcp-traverse.md) |

To find something by what it says, use [`search`](./mcp-search.md).

## Input Schema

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

The REST endpoint can also filter by epic, priority, complexity, feature, and tags, and can page
through long lists. See [rest-search.md](./rest-search.md#graph-exploration).

### Entity Types

Any [entity type](../guide/entity-types.md) works. Common ones:

```
project, epic, task, decision, episode, pattern, rule, procedure, template, topic, note, source
```

### Relationship Types

Each link in the graph has a type. These are the ones you are most likely to filter by:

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

Unknown types are ignored.

### Task Status Values

```
backlog, todo, doing, blocked, review, done, archived
```

## Response Schema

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

interface EntitySummary {
  id: string;
  type: string;
  name: string;
  description: string; // Cut to 200 characters
  metadata: Record<string, any>;
}

interface RelatedEntity {
  id: string;
  type: string;
  name: string;
  relationship: string;
  direction: "outgoing" | "incoming";
  distance: number; // Always 1
}
```

## Mode: list

### List All Projects

```json
{
  "name": "explore",
  "arguments": {
    "mode": "list",
    "types": ["project"]
  }
}
```

**Response:**

```json
{
  "mode": "list",
  "entities": [
    {
      "id": "project_abc123",
      "type": "project",
      "name": "Auth System",
      "description": "Authentication and authorization services",
      "metadata": {
        "status": "active",
        "repository_url": "github.com/org/auth"
      }
    }
  ],
  "total": 1,
  "filters": { "types": ["project"] },
  "limit": 50,
  "offset": 0,
  "has_more": false,
  "actual_total": 1,
  "next_offset": null
}
```

A page can hold fewer than `limit` entities while `has_more` is true, because rows the caller cannot
read are removed after the page is fetched.

### List Tasks by Status

```json
{
  "name": "explore",
  "arguments": {
    "mode": "list",
    "types": ["task"],
    "project": "project_abc123",
    "status": "todo,doing"
  }
}
```

### List Patterns by Language

```json
{
  "name": "explore",
  "arguments": {
    "mode": "list",
    "types": ["pattern"],
    "language": "typescript",
    "limit": 20
  }
}
```

## Mode: related

```json
{
  "name": "explore",
  "arguments": {
    "mode": "related",
    "entity_id": "pattern_oauth",
    "relationship_types": ["REQUIRES", "RELATED_TO"]
  }
}
```

**Response:**

```json
{
  "mode": "related",
  "entities": [
    {
      "id": "rule_jwt_validation",
      "type": "rule",
      "name": "JWT Validation Rules",
      "relationship": "REQUIRES",
      "direction": "outgoing",
      "distance": 1
    }
  ],
  "total": 1
}
```

`outgoing` means the link starts at the entity you asked about. `incoming` means it points there.

## Mode: dependencies

Lists a task and everything it depends on, however long the chain. The task you asked about comes
first and the tasks it rests on come later, so read the list from the end to get a working order.

```json
{
  "name": "explore",
  "arguments": {
    "mode": "dependencies",
    "entity_id": "task_123"
  }
}
```

**Response:**

```json
{
  "mode": "dependencies",
  "entities": [
    {
      "id": "task_123",
      "type": "task",
      "name": "Implement auth flow",
      "description": "Add login and registration",
      "metadata": { "status": "doing", "depth": 0, "is_root": true, "project_id": "project_abc123" }
    },
    {
      "id": "task_110",
      "type": "task",
      "name": "Create user model",
      "description": "Define user entity and migrations",
      "metadata": { "status": "done", "depth": 1, "is_root": false, "project_id": "project_abc123" }
    },
    {
      "id": "task_100",
      "type": "task",
      "name": "Set up database",
      "description": "Initialize the schema",
      "metadata": { "status": "done", "depth": 2, "is_root": false, "project_id": "project_abc123" }
    }
  ],
  "total": 3
}
```

If tasks depend on each other in a circle, `filters` names the links that close it:

```json
{
  "filters": {
    "circular_dependencies": [{ "from": "task_123", "to": "task_100" }],
    "warning": "Circular dependencies detected"
  }
}
```

## When Nothing Comes Back

`explore` answers with an empty list where you might expect an error:

- The `entity_id` does not exist, or the caller cannot read it.
- `related`, `traverse`, or `dependencies` was called without an `entity_id`. `filters.error` says
  so.
- The lookup failed. The server log has the reason.

## Related

- [mcp-search.md](./mcp-search.md) - Search by meaning
- [mcp-traverse.md](./mcp-traverse.md) - Follow links further, and read one memory in full
- [mcp-manage.md](./mcp-manage.md) - Change tasks and epics
- [rest-search.md](./rest-search.md) - The REST endpoint, with more filters
