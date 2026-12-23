---
title: Knowledge Graph
description: Understanding Sibyl's graph architecture
---

# Knowledge Graph

Sibyl stores what it knows as a graph: memories, tasks, and projects are the nodes, and typed
relationships connect them. Those connections let Sibyl answer questions plain text search cannot,
such as which decision replaced this one, or what a task depends on. This page explains what is in
the graph, how the pieces connect, and how to look around in it.

## What Is in the Graph

### Entities

Every node is an **entity** with an ID, a name, a type, and some content. The type says what kind of
thing it is:

| Type       | Description                        |
| ---------- | ---------------------------------- |
| `episode`  | Something learned, the default     |
| `decision` | A choice and its reasons           |
| `pattern`  | A reusable approach                |
| `rule`     | A constraint that must always hold |
| `task`     | A work item with a status          |
| `project`  | A container for tasks and memories |
| `document` | A page of linked documentation     |

[Entity Types](./entity-types.md) lists all 34 and says who creates each one.

### Raw Memories

Sibyl also keeps the original text of what you capture as a **raw memory**, outside the graph.
Entities refer back to the raw memories they came from, so you can always check the source. Search
covers both.

## Relationships

A relationship has a direction and a type. These are the ones you are most likely to see:

### Between Memories

| Type            | Meaning                                | Created by                                       |
| --------------- | -------------------------------------- | ------------------------------------------------ |
| `RELATED_TO`    | The two are connected                  | Automatic linking, or `--related-to <id>`        |
| `SUPERSEDES`    | A replaces B. Search stops returning B | `--related-to supersedes:<id>`                   |
| `CONTRADICTS`   | A disagrees with B                     | `--related-to contradicts:<id>`                  |
| `REQUIRES`      | A needs B                              | `--related-to requires:<id>`                     |
| `SUPPORTS`      | A is evidence for B                    | `--related-to supports:<id>`                     |
| `DECIDES`       | A settles the question in B            | `--related-to decides:<id>`                      |
| `PART_OF`       | A is a passage of B                    | The server, when it cuts up a long memory        |
| `DERIVED_FROM`  | A was produced from B                  | The server                                       |
| `MENTIONS`      | A mentions B                           | The server, when it extracts facts from a memory |
| `DOCUMENTED_IN` | A is covered by documentation page B   | [Graph linking](./sources.md#graph-linking)      |

`--related-to` is an option on `sibyl remember`. See
[Auto-Linking](./capturing-knowledge.md#auto-linking).

### Between Tasks, Epics, and Projects

| Type             | Meaning                                                        |
| ---------------- | -------------------------------------------------------------- |
| `BELONGS_TO`     | A task belongs to its epic and project, an epic to its project |
| `DEPENDS_ON`     | A task needs another one finished first                        |
| `REFERENCES`     | A task uses a pattern, rule, or template                       |
| `USES_PROCEDURE` | A task follows a procedure                                     |

Sibyl defines more types than this for less common cases. If you filter by relationship type, use
the names as written here, in capitals.

## Exploring the Graph

```bash
# What is directly connected to this entity?
sibyl explore related pattern_abc

# Only certain kinds of connection
sibyl explore related pattern_abc --rel SUPERSEDES,CONTRADICTS

# What does this task wait for, in the order to do it?
sibyl explore dependencies task_xyz

# What was it connected to on an earlier date?
sibyl entity history pattern_abc --as-of 2026-03-01
```

The web UI draws the same graph on its **graph** page, and groups closely connected entities into
areas, named after the projects in them. Agents use the MCP `explore` tool.

## How Search Uses the Graph

When you run `sibyl context`, Sibyl finds matches by meaning and by exact words, then follows
relationships from the best matches to pull in connected memories that did not match on their own.
Some relationships count for more than others: a `DECIDES` or `DEPENDS_ON` link raises a memory
further than a `MENTIONS` link does.

[Semantic Search](./semantic-search.md) explains how to use search, and
[Retrieval System Architecture](../architecture/retrieval-system.md) covers the ranking in detail.

## Where It Is Stored

Sibyl keeps everything in one SurrealDB database, which handles the graph, full-text search, and
vector search. [Storage Modes](./storage-modes.md) covers how to connect to it, and
[Why SurrealDB](./why-surreal.md) explains the choice.

Each organization's graph has its own SurrealDB namespace, so a query for one organization cannot
return another's entities. See [Multi-Tenancy](./multi-tenancy.md).

## Querying the Database Directly

Organization owners can run read-only SurrealQL against their own organization's graph:

```bash
# Count entities by type
sibyl debug query "SELECT entity_type, count() AS count FROM entity GROUP BY entity_type;"

# Tasks in progress
sibyl debug query "SELECT uuid, name FROM entity WHERE entity_type = 'task' AND status = 'doing';"
```

Entities are in the `entity` table and relationships in `relates_to`. An entity's ID is its `uuid`
field. Fields without a column of their own are in `attributes`.

## Using the Graph From Python

Code that runs inside the Sibyl server can use the graph through `sibyl-core`:

```python
from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.services.graph import get_surreal_graph_runtime

runtime = await get_surreal_graph_runtime(str(org.id))

# Find entities, each with its score
results = await runtime.entity_manager.search(query="OAuth patterns", limit=10)

# Read one
entity = await runtime.entity_manager.get("pattern_abc")

# Follow its relationships
related = await runtime.relationship_manager.get_related_entities(
    entity_id="pattern_abc",
    relationship_types=[RelationshipType.RELATED_TO],
)
```

The organization ID is always required, because it selects the namespace. The managers are safe to
call concurrently: each organization has its own pool of connections. The exception is an embedded
database, which Sibyl limits to one connection because the embedded engine does not detect
conflicting writes.

## Troubleshooting

### A Memory Is Missing

1. Read it by ID: `sibyl show <id>`. If that works, the memory exists and the question is why search
   did not rank it. See [Semantic Search](./semantic-search.md#troubleshooting).
2. Check the organization with `sibyl org list`, and the project with `sibyl project links`.
3. Check the scope. You cannot see another person's private memories.
4. Check whether another memory supersedes it: `sibyl explore related <id> --rel SUPERSEDES`.

### The Graph Looks Damaged

Do not delete the organization's namespace. That deletes every entity and relationship it has. Check
the server first with `sibyl doctor` and `sibyl logs tail -l error`, then follow
[Backup and Restore](../admin/backup-restore.md).

## Next Steps

- [Entity Types](./entity-types.md): every type and who creates it
- [Semantic Search](./semantic-search.md): finding things in the graph
- [Multi-Tenancy](./multi-tenancy.md): how organizations are kept apart
