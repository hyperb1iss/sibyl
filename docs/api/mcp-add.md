# MCP Tool: add

Creates a task, an epic, a project, or a piece of knowledge. To save a decision, lesson, or fact,
use [`remember`](./mcp-remember.md), which also keeps your exact words as a separate record that can
be corrected and audited.

```json
{
  "name": "add",
  "arguments": {
    "title": "Handle the OAuth callback",
    "content": "Exchange the code for a token, with PKCE.",
    "entity_type": "task",
    "project": "project_ff36e7926972",
    "priority": "high",
    "metadata": { "epic_id": "epic_23af556f5ca3" }
  }
}
```

`metadata.epic_id` puts a task in an epic of its project. Leave it out for a task on its own. Every
call needs a `project`, except one that creates a project. Find the ID with
`explore(mode="list", types=["project"])`. Viewers cannot add anything.

## Arguments

```typescript
interface AddInput {
  title: string; // Up to 200 characters
  content: string; // Up to 50,000 characters
  project?: string; // Project ID. Calls without it are refused, unless entity_type is "project"
  memory_scope?: "private" | "project"; // Who can read a memory. Default: the project's setting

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

`metadata` can hold a `status` for a task, epic, or project, and a `complexity` for a task. An
`entity_type`, `status`, `priority`, `complexity`, or `due_date` that Sibyl cannot read is an error,
and nothing is saved. So is a key named `metadata` inside it, and one that
[says who can read the entity](./index.md#errors-over-mcp), such as `memory_scope`.
[Knowledge Graph](../guide/knowledge-graph.md#entity-types) lists the types.

To write a note on a task, use [`change_task`](./mcp-change-task.md) with the action `add_note`.
`add` refuses a `note` with a `task_id` in its `metadata`.

### Links

An ID alone in `related_to` makes a plain `RELATED_TO` link. Put a word in front of the ID to say
what the new entity does to the other one:

| Form             | Meaning                                 |
| ---------------- | --------------------------------------- |
| `supersedes:ID`  | Replaces it. The old one is out of date |
| `contradicts:ID` | Says the opposite                       |
| `requires:ID`    | Depends on it                           |
| `supports:ID`    | Is evidence for it                      |
| `decides:ID`     | Settles the question it raises          |

Any other word is read as part of the ID.

`supersedes:` needs the right to correct the old entry, which its author and the maintainers of its
project have ([who can correct what](./rest-memory.md#who-can-correct-what)). An entry that the
whole organization can read takes the right to edit it. In a project that is the same people, and
outside one the organization's owner and admins. Without that right the call is refused, and nothing
is saved.

The old entry then leaves the searches and context packs of everyone who can read the new one, with
the text it was saved with and the facts, passages and names taken from it. A text stays when
another entry was made from it too. Everyone else keeps finding all of it. It comes back for all of
its readers when the new one is deleted, marked wrong, or reaches its
[expiry](./mcp-remember.md#options). It stays away when somebody marks the new one out of date or
hides it, and while an entry that replaced the new one in turn holds.

Sibyl adds links of its own. `depends_on` becomes `DEPENDS_ON`, and everything except a project gets
`BELONGS_TO` to its project. After the entity is stored, Sibyl also links it to up to five existing
patterns, rules, templates, and topics that are close in meaning.

### Create a Project

```json
{
  "name": "add",
  "arguments": {
    "title": "Storefront",
    "content": "The online shop: catalog, checkout, and accounts.",
    "entity_type": "project",
    "repository_url": "https://github.com/example/storefront",
    "project": "project_ff36e7926972"
  }
}
```

`project` can be any project you can already use. An organization with no projects yet needs
`sibyl project create` or [`POST /api/entities`](./rest-projects.md#create-a-project) for the first
one.

## Result

```typescript
interface AddResponse {
  success: boolean;
  id: string | null; // null when success is false
  failure: "refused" | "name_taken" | "name_shared" | "unfinished" | null; // Why success is false
  message: string; // "Added: Handle the OAuth callback (links and search by meaning follow)"
  timestamp: string;
  created_at: string | null; // Earlier than timestamp when you added the title before
  conflicts: ConflictWarning[]; // Existing knowledge that looks similar
  background_jobs: Record<string, any>; // Jobs that finish the write
  probe_rehearsal: object | null; // Used by remember
  revision: number | null;
  content: string | null; // Set when the stored text is not the one this call brought
  description: string | null; // The same for the short description
  left_out: Record<string, any> | null; // What was taken off when you shared a private entity
  policy_reason: string; // The rule that allowed the write
  memory_scope?: string; // Who can read it. Not on projects, epics and tasks
  warnings?: string[]; // Assignees that can't open the new task, and what to do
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

`refused`, `name_taken` and `name_shared` mean that nothing was saved and the same call would be
turned down again. `message` says why. `unfinished` means that something broke, such as the
connection to the database, and the entity may or may not be there. Send the same call again: it
writes the same entity, not a second one.

The entity and the links you named are stored when the call returns, so it can be read and found by
its words. Links that Sibyl discovers, the passages of a long text, and search by meaning follow a
moment later. To wait for them, use REST with [`?sync=true`](./rest-entities.md#create-entity).

Adding the same title again edits your own entity. The new content replaces the old one, and what
you leave out stays: a task keeps its status, assignees, and dates, a project its status and task
counts, and every entity its tags and creation time. An empty list clears a field, and
[the REST page](./rest-entities.md#create-entity) has the rest of the rule. The last call that was
answered is the one you read. If the title belongs to an entity somebody else wrote, you get your
own entity with its own ID. You also get a new one when a correction took yours back, when you
renamed it or gave it another category, or when a newer one that you can open replaced it with
`supersedes:`. In the last case the new one [replaces it as well](./rest-entities.md#create-entity).

## What Sibyl Does With It

- **Similar knowledge.** A new `episode`, `pattern`, `rule`, `template`, or `procedure` is compared
  with others of the same type, and up to three close matches come back in `conflicts`. The new
  entity is saved either way, so read the matches and decide: correct the old one, or link with
  `supersedes:`.
- **The same thing twice.** An entity's ID is worked out from its type, title, and category. If you
  add the same three again, you edit your earlier entity. If someone else already owns a project or
  epic with that name, the call is refused.
- **Task tags.** A new task gets tags from its category, its technologies, and words in its title
  and content. For example, "pytest" adds `testing`, and a title with "fix" adds `bug`. Your own
  `tags` are kept.
- **Who can read it.** Tasks, epics, and projects are visible to everyone with access to the
  project, and a call that sends `memory_scope` for one is refused. For other types, it does what it
  does in [`remember`](./mcp-remember.md#memory-scope). Without it they follow the project's
  default, which is private to you unless the project shares by default. See
  [Project Settings](./auth-authorization.md#project-settings).

## Errors

| [Reason](./index.md#errors-over-mcp)               | Cause                                                                                        |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `Project is required: pass project=<id>...`        | The call has no `project`. An API key limited to projects needs one even to create a project |
| `Title cannot be empty`, `Content cannot be empty` | A required field is blank                                                                    |
| `organization_write_forbidden`                     | You are a viewer in this organization                                                        |
| `bot_forbidden`                                    | A [bot](./auth-api-keys.md#bot-accounts) tried to create a project                           |
