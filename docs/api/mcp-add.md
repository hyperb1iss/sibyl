# MCP Tool: add

Creates an entity in the knowledge graph: a task, an epic, a project, or a piece of knowledge.

## Overview

To save a decision, lesson, or fact, use [`remember`](./mcp-remember.md). It also keeps your exact
words as a separate record that can be corrected and audited. Use `add` for work items, and for
knowledge that needs fields `remember` lacks, such as `languages`.

`add` always needs a `project`, even when it creates another project. Find the ID with
`explore(mode="list", types=["project"])`.

## Input Schema

```typescript
interface AddInput {
  title: string; // Up to 200 characters
  content: string; // Up to 50,000 characters
  project: string; // Project ID. The schema marks it optional, but calls without it are refused

  // For any entity
  entity_type?: string; // Default "episode"
  category?: string;
  languages?: string[]; // Programming languages
  tags?: string[]; // For browsing. Tags do not affect search ranking
  related_to?: string[]; // IDs to link. See "Links" below
  metadata?: Record<string, any>;

  // For tasks and epics
  priority?: string; // critical, high, medium (default), low, or someday
  assignees?: string[];
  due_date?: string; // ISO date
  technologies?: string[];
  depends_on?: string[]; // IDs of tasks that must be done first

  // For projects
  repository_url?: string;

  // Checking for existing knowledge
  check_conflicts?: boolean; // Default true
  skip_conflicts?: boolean; // Default false. true turns the check off
  conflict_threshold?: number; // 0.85 (default and minimum) to 1
}
```

### Entity Types

| Type                                | Use it for                                  |
| ----------------------------------- | ------------------------------------------- |
| `episode` (default)                 | Something learned or observed               |
| `pattern`                           | A reusable approach                         |
| `procedure`                         | Steps to follow                             |
| `rule`                              | Something that must always or never be done |
| `decision`, `plan`, `idea`, `claim` | Thinking worth keeping                      |
| `artifact`, `session`, `domain`     | A work product, a conversation, a subject   |
| `task`                              | One piece of work with a status             |
| `epic`                              | A group of tasks                            |
| `project`                           | A container for tasks and knowledge         |

[Entity Types](../guide/entity-types.md) lists the rest. A type Sibyl does not know is saved as
`episode` without an error.

## Response Schema

```typescript
interface AddResponse {
  success: boolean;
  id: string | null;
  message: string;
  timestamp: string;
  conflicts: ConflictWarning[]; // Existing knowledge that looks similar
  background_jobs: Record<string, any>; // Jobs that finish the write
  probe_rehearsal: object | null; // Used by remember
  revision: number | null;
  policy_reason: string; // The rule that allowed the write
}

interface ConflictWarning {
  existing_id: string;
  existing_name: string;
  existing_content: string;
  similarity_score: number;
  conflict_type: "semantic_overlap" | "potential_contradiction" | "duplicate";
  explanation: string;
}
```

`add` returns before the entity is stored, with a message that starts `Queued:`. The ID is final.
The entity can be read and searched a moment later, once the job finishes. Creating a project is the
exception: it is stored before the call returns.

To wait for the write, use the REST endpoint with [`?sync=true`](./rest-entities.md#create-entity).

## Examples

### Create a Task

```json
{
  "name": "add",
  "arguments": {
    "title": "Implement GitHub OAuth callback",
    "content": "Handle the OAuth callback from GitHub:\n1. Validate state parameter\n2. Exchange code for access token\n3. Fetch user profile\n4. Create or link user account",
    "entity_type": "task",
    "project": "project_abc123",
    "priority": "high",
    "technologies": ["python", "fastapi"],
    "depends_on": ["task_oauth_setup"]
  }
}
```

**Response:**

```json
{
  "success": true,
  "id": "task_abc123def",
  "message": "Queued: Implement GitHub OAuth callback (processing in background)",
  "timestamp": "2026-12-30T10:30:00Z",
  "conflicts": []
}
```

### Create an Epic

```json
{
  "name": "add",
  "arguments": {
    "title": "OAuth Integration",
    "content": "Sign-in through GitHub, Google, and Microsoft, including token refresh and account linking.",
    "entity_type": "epic",
    "project": "project_abc123",
    "priority": "high"
  }
}
```

MCP cannot attach a task to an epic. Use the REST API:
[`PATCH /api/tasks/{task_id}`](./rest-tasks.md#update-task) with `epic_id`.

### Create a Pattern

```json
{
  "name": "add",
  "arguments": {
    "title": "Error Boundary Pattern",
    "content": "Wrap each critical part of the page in a React error boundary, so one failing component does not take down the whole app.",
    "entity_type": "pattern",
    "category": "error-handling",
    "languages": ["typescript"],
    "project": "project_abc123"
  }
}
```

### Create a Project

```json
{
  "name": "add",
  "arguments": {
    "title": "Billing Service",
    "content": "Invoices, subscriptions, and payment webhooks.",
    "entity_type": "project",
    "repository_url": "https://github.com/org/billing",
    "project": "project_abc123"
  }
}
```

`project` can be any project you can already use. An organization with no projects yet needs
`sibyl project create` or [`POST /api/entities`](./rest-projects.md#create-project) for the first
one.

## Links

An ID alone in `related_to` makes a plain `RELATED_TO` link. Put a word in front of the ID to say
what the new entity does to the other one:

| Form             | Meaning                                     |
| ---------------- | ------------------------------------------- |
| `supersedes:ID`  | Replaces it. The old one is now out of date |
| `contradicts:ID` | Says the opposite                           |
| `requires:ID`    | Depends on it                               |
| `supports:ID`    | Is evidence for it                          |
| `decides:ID`     | Settles the question it raises              |

Any other word is read as part of the ID.

Sibyl adds links of its own. `depends_on` becomes `DEPENDS_ON`, and everything except a project gets
`BELONGS_TO` to its project. After the entity is stored, Sibyl also links it to up to five existing
patterns, rules, templates, and topics that are close in meaning.

## Similar Knowledge

Adding an `episode`, `pattern`, `rule`, `template`, or `procedure` compares it with others of the
same type. Up to three close matches come back in `conflicts`. The new entity is saved either way,
so read the matches and decide: correct the old one, or link with `supersedes:`.

## Adding the Same Thing Twice

An entity's ID is worked out from its type, title, and category. If you add the same title, type,
and category again, your earlier entity is updated. If someone else already owns a project or epic
with that name, the call is refused.

## Automatic Task Tags

A new task gets tags from its category, its technologies, and words in its title and content. For
example, "pytest" adds `testing`, and a title with "fix" adds `bug`. Your own `tags` are kept.

## Who Can Read It

Tasks, epics, and projects are visible to everyone with access to the project. Other types follow
the project's default memory scope, which is private to you unless the project shares by default.
See [Project Settings](./auth-authorization.md#project-settings).

## Errors

| Message                                                        | Cause                                                              |
| -------------------------------------------------------------- | ------------------------------------------------------------------ |
| `Project is required when MCP credentials are project-scoped.` | The call has no `project`. You see this with any credential        |
| `Title cannot be empty`, `Content cannot be empty`             | A required field is blank                                          |
| `organization_write_forbidden`                                 | You are a viewer in this organization                              |
| `bot_forbidden`                                                | A [bot](./auth-api-keys.md#bot-accounts) tried to create a project |

An invalid `priority` becomes `medium`, and an unreadable `due_date` is dropped. Neither is an
error.

## Related

- [mcp-remember.md](./mcp-remember.md) - Save knowledge word for word
- [mcp-manage.md](./mcp-manage.md) - Move tasks through their workflow
- [mcp-explore.md](./mcp-explore.md) - Find projects and epics
- [rest-entities.md](./rest-entities.md) - Create entities over REST
