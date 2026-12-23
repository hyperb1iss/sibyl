# MCP Tool: context

Collects what Sibyl knows that bears on a goal: active tasks, decisions, rules, known problems, and
recent work.

## Overview

Call `context` before starting or resuming a piece of work. Describe the goal in plain words. The
result is called a context pack: memories sorted into sections, with a ready-to-read Markdown
version.

To look for one specific thing, use [`search`](./mcp-search.md). To save what you learn, use
[`remember`](./mcp-remember.md).

## Input Schema

```typescript
interface ContextInput {
  goal: string; // What you are trying to do

  // Where to look. Give one of these two
  project?: string; // Project ID
  all_projects?: boolean; // Every project you can access (default false)

  // What to look for
  intent?: ContextIntent; // Kind of work (default "build")
  layer?: "wake" | "recall" | "deep_search"; // How much to return (default "recall")
  domain?: string; // Subject area to favor
  agent_id?: string; // Also read this agent's private diary

  // How much to return
  limit?: number; // Items, default 24. Capped by the layer
  include_related?: boolean; // Add linked entities (default true)
  related_limit?: number; // Links per item, 0 to 5 (default 3)
  markdown_token_budget?: number | null; // Rough size of `markdown` in tokens (default 4000)
  audit?: boolean; // Return all metadata (default false)
}
```

### Intent Values

The intent decides which sections the pack has, and their order.

| Intent     | Use it for                            |
| ---------- | ------------------------------------- |
| `build`    | Implementing something (default)      |
| `plan`     | Deciding what to do and in what order |
| `ideate`   | Exploring ideas                       |
| `research` | Gathering facts                       |
| `debug`    | Finding out why something fails       |
| `decide`   | Choosing between options              |
| `learn`    | Getting to know an unfamiliar area    |
| `general`  | Anything else                         |

The REST endpoint and the CLI also accept `review`. This tool does not.

### Retrieval Layers

| Layer         | Most items | Use it for                                                     |
| ------------- | ---------- | -------------------------------------------------------------- |
| `wake`        | 8          | A short reminder at the start of a session. No linked entities |
| `recall`      | 24         | Working on a goal (default)                                    |
| `deep_search` | 50         | Research that needs everything relevant                        |

A higher `limit` than the layer allows is lowered to it.

## Response Schema

```typescript
interface ContextPackResponse {
  goal: string;
  intent: string;
  query: string; // The search made from your goal
  domain: string | null;
  project: string | null;
  scope: "project" | "all_projects";
  layer: string;
  sections: ContextSection[];
  total_items: number;
  usage_metadata: Record<string, any>;
  usage_hint: string;
  markdown: string; // The pack as text, ready to give to an agent
  render_receipt: Record<string, any>; // What the Markdown includes and leaves out
}

interface ContextSection {
  facet: string; // See the list below
  title: string;
  items: ContextItem[];
}

interface ContextItem {
  id: string;
  type: string;
  name: string;
  content: string;
  score: number;
  facet: string;
  reason: string; // Why it was selected
  source: string | null;
  quality: {
    origin: string | null;
    source: string | null;
    url: string | null;
    created_at: string | null;
    updated_at: string | null;
    valid_at: string | null;
    project_id: string | null;
  };
  metadata: Record<string, any>;
  related: ContextRelatedItem[];
}

interface ContextRelatedItem {
  id: string;
  type: string;
  name: string;
  relationship: string;
  direction: "outgoing" | "incoming";
  distance: number;
  content: string | null;
  metadata: Record<string, any>;
}
```

`markdown_token_budget` limits only `markdown`. When something is left out, the text ends with a
line that says so, and `sections` still has it. `null` removes the size limit.

### Context Facets

| Facet           | What is in it                                                                |
| --------------- | ---------------------------------------------------------------------------- |
| `active_work`   | Open tasks, epics, and the project                                           |
| `prior_art`     | Finished tasks and epics on the same subject                                 |
| `decisions`     | Decisions                                                                    |
| `constraints`   | Rules and guides                                                             |
| `gotchas`       | Patterns and known errors                                                    |
| `procedures`    | Procedures, templates, and tools                                             |
| `planning`      | Plans                                                                        |
| `ideation`      | Ideas                                                                        |
| `domain`        | Subjects, topics, and claims                                                 |
| `artifacts`     | Work products, documents, and sources                                        |
| `recent_memory` | Sessions, episodes, and notes                                                |
| `verification`  | Claims, rules, and procedures to check against. Only for `review`, over REST |

## Usage Examples

### Start Building

```json
{
  "name": "context",
  "arguments": {
    "goal": "Add refresh-token rotation to the auth service",
    "project": "project_abc123"
  }
}
```

### Resume a Session

```json
{
  "name": "context",
  "arguments": {
    "goal": "Resume work on the crawler import adapter",
    "layer": "wake",
    "project": "project_abc123"
  }
}
```

### Research Across Projects

```json
{
  "name": "context",
  "arguments": {
    "goal": "Evaluate vector index options for document search",
    "intent": "research",
    "layer": "deep_search",
    "all_projects": true,
    "limit": 40
  }
}
```

### Include an Agent's Diary

An agent diary is a private series of notes that one agent keeps under its own `agent_id`. See
[Raw Memory](./rest-memory.md#agent-diary-memory).

```json
{
  "name": "context",
  "arguments": {
    "goal": "Continue the migration rehearsal",
    "intent": "plan",
    "project": "project_abc123",
    "agent_id": "migration-runner"
  }
}
```

## Errors

| Message                                                    | What to do                                                                                                                     |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `Memory retrieval reads one project. Pass project=<id>...` | Give a `project`, or set `all_projects` to `true`                                                                              |
| `Project access denied: <id>`                              | Use a project you can access                                                                                                   |
| `recall_concurrency_limit_exceeded`                        | You have too many context and recall calls running. Try again shortly. By default three run at once and others wait 30 seconds |
| `Organization context required`                            | Sign in to an organization first                                                                                               |

## Related

- [mcp-remember.md](./mcp-remember.md) - Save memories
- [mcp-synthesis.md](./mcp-synthesis.md) - Build a document from memories
- [rest-memory.md](./rest-memory.md#compile-context-pack) - The REST endpoint, which has more
  options
