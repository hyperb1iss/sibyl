# MCP Tool: context

Collects what Sibyl knows that bears on a goal: active tasks, decisions, rules, known problems, and
recent work. Call it before you start or resume a piece of work, with the goal in plain words.

```json
{
  "name": "context",
  "arguments": {
    "goal": "Change how session cookies work",
    "project": "project_ff36e7926972"
  }
}
```

The result is a context pack: memories sorted into sections, and a ready-to-read Markdown version of
the same. To look for one specific thing, use [`search`](./mcp-search.md). Everyone who can read a
project can use both.

## Arguments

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

`markdown_token_budget` limits only `markdown`. When something is left out, the text ends with a
line that says so, and `sections` still has it. `null` removes the limit. An
[agent diary](./rest-memory.md#agent-diary-memory) is a private series of notes that one agent keeps
under its own `agent_id`.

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

The [REST endpoint](./rest-memory.md#compile-context-pack) and the CLI also accept `review`. This
tool does not.

### Retrieval Layers

| Layer         | Most items | Use it for                                                     |
| ------------- | ---------- | -------------------------------------------------------------- |
| `wake`        | 8          | A short reminder at the start of a session. No linked entities |
| `recall`      | 24         | Working on a goal (default)                                    |
| `deep_search` | 50         | Research that needs everything relevant                        |

A higher `limit` than the layer allows is lowered to it.

## Result

```typescript
interface ContextPackResponse {
  goal: string;
  intent: string;
  query: string; // The search made from your goal
  domain: string | null;
  project: string | null;
  scope: "project" | "all_projects";
  layer: string;
  sections: {
    facet: string; // See the list below
    title: string;
    items: ContextItem[];
  }[];
  total_items: number;
  usage_metadata: Record<string, any>;
  usage_hint: string;
  markdown: string; // The pack as text, ready to give to an agent
  render_receipt: Record<string, any>; // What the Markdown includes and leaves out
}

interface ContextItem {
  id: string; // Cite this
  type: string;
  name: string;
  content: string;
  score: number;
  facet: string;
  reason: string; // Why it was selected
  source: string | null;
  quality: Record<string, string | null>; // Where it is from, its dates, and its project
  metadata: Record<string, any>;
  related: ContextRelatedItem[]; // Entries it links to
}
```

`metadata.raw_memory_id` is the ID that [corrects a memory](./mcp-manage.md#memory-corrections). One
memory can come back twice, as an entry such as `decision_1f7b35da8d5d` and as `raw_memory:<uuid>`,
when its saved text matches as well.

[The REST page](./rest-memory.md#compile-context-pack) has a real response.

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

## Errors

| [Reason](./index.md#errors-over-mcp)                       | What to do                                                                                   |
| ---------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `Memory retrieval reads one project. Pass project=<id>...` | Give a `project`, or set `all_projects` to `true`                                            |
| `Choose project or all_projects, not both.`                | Remove one                                                                                   |
| `Project access denied: <id>`                              | Use a project you can access                                                                 |
| `recall_concurrency_limit_exceeded`                        | Too many of your calls are running. Try again shortly. See [Limits](./rest-memory.md#limits) |
| `Organization context required`                            | Sign in to an organization first                                                             |
