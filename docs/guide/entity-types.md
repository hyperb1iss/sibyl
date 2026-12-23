---
title: Entity Types
description: All entity types available in Sibyl
---

# Entity Types

Everything in the [knowledge graph](./knowledge-graph.md) is an entity, and every entity has one
type. Sibyl has 34 of them. The type decides which section of a context pack a memory lands in, what
a type filter returns, and which commands apply: only a task can be started and completed.

You need about a dozen in practice. This page lists all 34, says who creates each one, and helps you
pick.

## Who Creates Each Type

| Created by                                    | Types                                                                                                                                        |
| --------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| You or an agent, with `sibyl remember --kind` | `episode` (the default), `decision`, `plan`, `idea`, `claim`, `rule`, `procedure`, `error_pattern`, `artifact`, `session`, `note`, `pattern` |
| You or an agent, with a dedicated command     | `task`, `epic`, `project`                                                                                                                    |
| You or an agent, less often                   | `template`, `tool`, `topic`, `guide`, `language`, `domain`, `team`, `milestone`, `person`, `place`, `event`, `preference`                    |
| The server only, in normal use                | `passage`, `document`                                                                                                                        |
| Defined, but no Sibyl feature creates them    | `community`, `source`, `knowledge_source`, `config_file`, `slash_command`                                                                    |

`sibyl remember --help` lists the first row except `pattern`, but `--kind` accepts any type name on
this page. It also accepts a few everyday words: `gotcha` is stored as `error_pattern`, and
`learning`, `insight`, and `discovery` are stored as `episode`.

The server also adds entities on its own from what you write:

- **Facts.** When you store an episode, document, or session, Sibyl looks for short factual
  statements in it and stores what it finds as separate `topic`, `claim`, `event`, and `preference`
  entities linked to the original.
- **Passages.** Longer memories (over 2,000 characters) are also cut into `passage` entities, so
  search can match one section of a long text.
- **Task learnings.** Completing a task with learnings creates an `episode`, and sometimes a
  `procedure`.
- **Graph linking.** [Linking crawled documentation](./sources.md#graph-linking) can create
  `document`, `topic`, `pattern`, `tool`, `language`, `person`, `project`, and `error_pattern`
  entities.
- **Local guidance.** Crawling a [knowledge repository](./knowledge-repository.md) on the server's
  disk creates a `guide` for each Markdown file.
- **Synthesis.** Saving a [synthesized document](./synthesis.md) creates an `artifact`.

## Fields

Every entity has an ID, name, description, content, timestamps, and a free-form `metadata` object.
Names are limited to 200 characters and content to 50,000.

Many types also define their own optional fields, listed below. Some have a matching option on a
command or an argument on the MCP `add` tool. Put the rest in `metadata`.

## Core Knowledge Types

### Episode

Something learned at a point in time. This is the default for `sibyl remember`.

```bash
sibyl remember "Redis timeout root cause" "Connection pool exhaustion happens when..."
```

**When to use:**

- Debugging discoveries
- One-time learnings
- Insights that only hold in a particular context or period

**Fields:** `episode_type`, `source_url`, `valid_from` (when it became true), `valid_to` (when it
was superseded).

### Pattern

A reusable approach or best practice.

```bash
sibyl remember "Retry with exponential backoff" \
  "Wrap calls to flaky services in a retry that doubles its delay, up to 30 seconds" \
  --kind pattern
```

**When to use:**

- Code patterns you reuse
- Standard solutions to common problems

**Fields:** `category` (for example `error-handling`), `languages`, `confidence` (0 to 1).

### Rule

A constraint that must always hold.

```bash
sibyl remember "Never commit secrets" \
  "API keys and passwords must never be committed to git" \
  --kind rule
```

**When to use:**

- Security requirements
- Architectural constraints
- Team agreements and code review checks

**Fields:** `severity` (error, warning, or info), `enforcement` (how it is enforced), `exceptions`.

### Template

Boilerplate code, a configuration example, or a project scaffold.

**Fields:** `template_type` (code, config, or project), `file_extension`, `variables`.

### Tool

A CLI tool, library, or service, and how you use it.

**Fields:** `tool_type` (cli, library, or service), `installation`, `version`.

### Topic

A concept or technology that other memories are about. Most topics are extracted from memories
rather than written by hand.

**Fields:** `parent_topic`.

## Memory Loop Types

These types capture the thinking behind your work, and are the ones the
[memory loop](./memory-loop.md) uses most.

### Decision

A choice and the reasoning behind it.

```bash
sibyl remember "Chose SurrealDB for the runtime" \
  "One engine replaces three backends, which leaves less to operate" \
  --kind decision
```

**When to use:**

- Architectural choices
- Tool and library selections
- Tradeoffs you may have to explain later

### Plan

An intended approach or sequence of work.

```bash
sibyl remember "Search rollout" "Enable it one organization at a time" --kind plan
```

### Idea

A possibility worth keeping that nobody has acted on yet.

```bash
sibyl remember "Memory diff view" "Show what changed between two recalls" --kind idea
```

### Claim

A statement about how something behaves. [Synthesis](./synthesis.md) can cite claims and check them.

```bash
sibyl remember "Embedded SurrealDB is single-writer" \
  "Only one process can open an embedded data directory at a time" --kind claim
```

### Session

A summary of a working session, usually written at the end as a handoff.

```bash
sibyl remember "Auth implementation session" "Completed OAuth callback..." --kind session
```

`sibyl reflect --persist` also stores the notes you pass it as a session, unless you add
`--no-source`.

### Artifact

A finished output, such as a report or a generated document. `sibyl synthesis draft --save` creates
one.

### Note

A short free-form note, either attached to a task or on its own.

```bash
# Attached to a task
sibyl task note task_xyz "Found the root cause of the bug"

# On its own
sibyl remember "SurrealDB RPC path" "The RPC path is /rpc, easy to forget" --kind note
```

**Fields (task notes):** `task_id`, `author_type` (agent or user), `author_name`.

## Task Management Types

These three have their own commands and lifecycle. See [Task Management](./task-management.md) and
[Project Organization](./project-organization.md).

### Task

A work item with a status. Every new task needs a project.

```bash
sibyl task create --title "Implement OAuth" --project proj_abc --priority high
```

**Fields:**

| Field                             | Description                                           |
| --------------------------------- | ----------------------------------------------------- |
| `status`                          | backlog, todo, doing, blocked, review, done, archived |
| `priority`                        | critical, high, medium, low, someday                  |
| `complexity`                      | trivial, simple, medium, complex, epic                |
| `project_id`                      | The project it belongs to                             |
| `epic_id`                         | The epic it belongs to (optional)                     |
| `assignees`                       | People or agents assigned                             |
| `due_date`                        | Due date                                              |
| `estimated_hours`, `actual_hours` | Effort estimate and time spent                        |
| `technologies`, `tags`            | Labels for filtering                                  |
| `learnings`                       | What was learned, recorded on completion              |
| `branch_name`, `pr_url`           | Git branch and pull request                           |

### Project

The container for tasks and epics, and for the memories shared within that project.

```bash
sibyl project create --name "Auth System" --description "Authentication and authorization"
```

**Fields:** `status` (planning, active, on_hold, completed, archived), `repository_url`,
`tech_stack`, `features`, `tags`.

### Epic

A group of related tasks inside one project.

```bash
sibyl epic create --title "OAuth Integration" --project proj_abc
```

**Fields:** `status` (planning, in_progress, blocked, completed, archived), `priority`, `project_id`
(required), `start_date`, `target_date`, `assignees`.

## Documentation Types

### Source

A place documentation is crawled from. To add one, use the crawler:

```bash
sibyl crawl add "https://docs.example.com" --name "Example Docs"
```

::: warning Creating a `source` entity does not crawl anything

The crawler keeps its sources and pages in a separate document store. An entity you create with type
`source` is only a note in the graph. See [External Sources](./sources.md).

:::

### Document

A page of documentation in the graph. Crawled pages live in the document store, and a `document`
entity appears in the graph when you [link a source to it](./sources.md#graph-linking).

**Fields:** `source_id`, `url`, `title`, `headings`, `has_code`, `language`.

## Specialized Types

### Error Pattern

A recurring error and its fix.

```bash
sibyl remember "ECONNREFUSED on port 8000" \
  "SurrealDB is not running. Start it, then restart the API." --kind error_pattern
```

**Fields:** `error_message`, `root_cause`, `solution`, `prevention`, `occurrence_count`.

### Team

A group of people and what they look after. This is a graph entity for reference. It grants no
access; teams that share memory are managed with `sibyl team`.

**Fields:** `members`, `focus_areas`.

### Milestone

A release target or deadline.

**Fields:** `project_id`, `start_date`, `end_date`, `target_date`.

### Guide

Longer guidance on how your team does things.

### Procedure

A repeatable sequence of steps, such as a runbook or checklist.

```bash
sibyl remember "Rotate the signing key" "1. Generate a key. 2. Deploy it. 3. Retire the old one." \
  --kind procedure
```

**Fields:** `steps`, `required_tools`, `category`, `estimated_minutes`, `automation_level`.

### Domain

A broad problem space, such as billing or authentication.

### Person, Place, Event, and Preference

Facts about the world outside the code: who someone is, where something is, what happened, and what
someone prefers. Sibyl extracts events and preferences from episodes and sessions, and you can store
any of the four yourself with `--kind`.

### Passage

One section of a longer memory, stored so search can find it directly. The server creates and
manages passages. To keep a long memory in one piece, pass `--atomic` to `sibyl remember`.

### Community

A cluster of closely connected entities. The graph view in the web UI computes clusters when you
open it, and does not store them as entities.

## Infrastructure Types

| Type               | Meant for                              |
| ------------------ | -------------------------------------- |
| `language`         | A programming language                 |
| `knowledge_source` | The file or place a memory came from   |
| `config_file`      | A configuration file worth remembering |
| `slash_command`    | A slash command definition             |

Most people never use these.

## Type Selection Guide

| You want to record                            | Type            |
| --------------------------------------------- | --------------- |
| "I just figured something out"                | `episode`       |
| "This is how we always do X"                  | `pattern`       |
| "This must never happen"                      | `rule`          |
| "We chose A over B, here's why"               | `decision`      |
| "Here's the approach I'll take"               | `plan`          |
| "Worth trying later"                          | `idea`          |
| "X behaves like this"                         | `claim`         |
| "This error keeps happening"                  | `error_pattern` |
| "Follow these steps every time"               | `procedure`     |
| "Use this as the starting point for services" | `template`      |
| "I need to implement X"                       | `task`          |
| "X is a feature with several tasks"           | `epic`          |
| "X is a whole initiative"                     | `project`       |

For useful external documentation, [crawl it](./sources.md) instead of storing it by hand.

## Creating Entities

### Via CLI

```bash
# Episode (the default)
sibyl remember "Title" "Content"

# Any other type
sibyl remember "Title" "Content" --kind rule
```

### Via MCP Tools

An agent uses `remember` for memories and `add` for everything else, including tasks and projects:

```python
remember(
    title="Never commit secrets",
    content="API keys and passwords must never be committed to git",
    kind="rule",
    project="proj_abc",
)

add(
    title="Retry with exponential backoff",
    content="Wrap calls to flaky services in a retry...",
    entity_type="pattern",
    languages=["python"],
    category="error-handling",
)
```

`remember` accepts these kinds: `episode`, `decision`, `plan`, `idea`, `claim`, `artifact`,
`procedure`, `domain`, `session`, `pattern`, and `rule`. `add` accepts every type. If you misspell
one, `add` stores an `episode` and does not report an error. Tasks and epics need a `project`.

### Via REST API

```bash
curl -X POST http://localhost:3334/api/entities \
  -H "Authorization: Bearer $SIBYL_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Entity name",
    "content": "Entity content",
    "entity_type": "pattern"
  }'
```

The key needs the `api:write` scope. The API rejects an unknown `entity_type` with a 422 error. To
create a task, use `POST /api/tasks`.

## Next Steps

- [The Memory Loop](./memory-loop.md): when to remember each type
- [Task Management](./task-management.md): the task lifecycle
- [Capturing Knowledge](./capturing-knowledge.md): writing memories that are easy to find
- [Semantic Search](./semantic-search.md): finding entities
