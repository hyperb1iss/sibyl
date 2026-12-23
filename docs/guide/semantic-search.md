---
title: Semantic Search
description: How Sibyl's semantic search works
---

# Semantic Search

Sibyl finds memories by meaning as well as by exact words, so a search for "login security" can find
a memory about OAuth tokens. This page covers the commands to search with, what each one looks
through, how to get better results, and what to do when something is missing.

## Which Command to Use

| You want to                                        | Use                                           |
| -------------------------------------------------- | --------------------------------------------- |
| Load what matters for the work you are about to do | `sibyl context "<goal>"`                      |
| Get a short list of matches                        | `sibyl search "<words>"`                      |
| Include crawled documentation                      | The web UI's **Search** page, or MCP `search` |
| List everything of one type or status              | `sibyl entity list`, `sibyl task list`        |
| Follow connections from something you have found   | `sibyl explore`                               |
| Read one result in full                            | `sibyl show <id>`                             |

`sibyl search` is the same as `sibyl context --compact`.

## Using Context Retrieval

Describe what you are doing, and Sibyl returns a **context pack**: the related decisions, rules,
known problems, tasks, and recent memories, grouped into sections.

```bash
sibyl context "implement OAuth login"
```

### Biasing by Intent

`--intent` says what kind of work this is, which decides the sections in the pack:

```bash
sibyl context "add OAuth login" --intent build          # the default
sibyl context "plan the OAuth work" --intent plan       # plans and ideas first
sibyl context "OAuth callback fails" --intent debug     # known errors first
sibyl context "OAuth callback change" --intent review   # rules to check
sibyl context "how authentication works here" --intent general
```

An intent chooses which types of memory to look for. It does not limit the search to documentation
or to memories.

### Scoping the Search Space

By default, `sibyl context` reads the project your directory is
[linked to](./project-organization.md#directory-linking): that project's shared memories, plus your
private memories and your teams'. If no project is set, the command fails and tells you how to
choose one.

| Option         | Effect                                                |
| -------------- | ----------------------------------------------------- |
| `--project`    | Read another project                                  |
| `--all`        | Read every project you can access                     |
| `--domain`     | Add an area such as `database` to the search          |
| `--limit`      | Maximum items (default 12, at most 50)                |
| `--compact`    | Short previews with IDs, about 800 tokens             |
| `--budget`     | Limit the output to roughly this many tokens          |
| `--no-related` | Leave out memories that are only connected to a match |
| `--raw`        | Search only the original text of your captures        |
| `--as-of`      | With `--raw`, show what was valid at a given time     |
| `--audit`      | Show how each item was ranked and why you can see it  |
| `--json`       | Print structured output                               |

[The `context` reference](../cli/memory.md#context) lists the rest.

## Document Search

`sibyl context` and `sibyl search` do not search pages from [crawled sources](./sources.md). For
those, use the **Search** page in the web UI, or the MCP `search` tool:

```python
# Only crawled documentation
search("middleware configuration", include_graph=False, all_projects=True)

# Only one source
search("middleware configuration", source_name="Next.js Docs", all_projects=True)
```

Crawled pages belong to the whole organization instead of a project. A `search` limited to one
project leaves them out unless you add `types=["document"]` or name a source.

Documents imported with `sibyl docs` are different: they are stored as memories, so `sibyl context`
does find them.

## Search Through MCP

Agents call `context` for a context pack and `search` for a flat list. Both need either a `project`
or `all_projects=True`:

```python
search(
    query="OAuth implementation patterns",
    types=["pattern", "episode"],
    project="proj_abc",
    limit=10,
)
```

`search` can also filter by `language`, `category`, `status`, `assignee`, and `since`. Give `since`
a full timestamp with a time zone, such as `2026-03-15T00:00:00Z`. Other forms, including `7d` and a
plain date, are ignored without an error. The [MCP `search` reference](../api/mcp-search.md) lists
every option.

### Understanding Results

| Field           | Description                                     |
| --------------- | ----------------------------------------------- |
| `id`            | Pass this to `sibyl show` to read the full text |
| `type`          | The entity type, `document`, or `raw_memory`    |
| `name`          | Title                                           |
| `content`       | A preview, 500 characters by default            |
| `score`         | How well it matched                             |
| `source`        | Where it came from                              |
| `result_origin` | `graph`, `document`, or `raw_memory`            |

Trust the order of the results over their scores. Scores from the three origins are on different
scales, and none of them is a percentage.

## Search Tips

**Describe the problem in a sentence.** "How do we handle database connection timeouts" gives Sibyl
more to match than "database timeout".

**Be specific.** "Python asyncio task cancellation" beats "async tasks".

**Paste exact strings.** Error messages, function names, and config flags are matched word for word
as well as by meaning.

**Say when.** A phrase such as "last month" or "3 weeks ago" favors memories from around that time.

**List instead of searching** when you want everything:

```bash
sibyl entity list --type decision
sibyl task list --status todo --project proj_abc
```

## How It Works

Each search runs several lookups at once and combines the results.

**By meaning.** Sibyl turns each memory into a list of numbers called an **embedding**. Texts with
similar meanings get similar numbers, so it can compare your question with every memory. An
embedding provider, OpenAI by default, does the conversion.

**By words.** Full-text search finds memories that contain the words you typed, and gives more
weight to rare ones.

**By exact key.** In a context pack, a memory saved with `--key` is found directly when your
question contains that key.

**By connection.** Sibyl follows [relationships](./knowledge-graph.md#relationships) from the best
matches to related memories.

A memory that ranks well in several lookups rises to the top. Sibyl then adjusts the order:

- Newer memories get a boost. The boost fades with age, and an old memory never loses more than 90%
  of its score. If your question names a time, memories from around that time are favored instead.
- Memories from the current project, and tasks in progress, get a boost in a context pack.
- Results that cover more of the words in your question move up.
- Memories that have been superseded or retired are removed.

[Retrieval System Architecture](../architecture/retrieval-system.md) has the full details.

## Embedding Settings

Memories and crawled documents are embedded separately, so they have separate settings:

| What                    | Setting                            | Default                  |
| ----------------------- | ---------------------------------- | ------------------------ |
| Memories and graph      | `SIBYL_GRAPH_EMBEDDING_MODEL`      | `text-embedding-3-small` |
|                         | `SIBYL_GRAPH_EMBEDDING_DIMENSIONS` | `1024`                   |
| Crawled document chunks | `SIBYL_EMBEDDING_MODEL`            | `text-embedding-3-small` |
|                         | `SIBYL_EMBEDDING_DIMENSIONS`       | `1536`                   |

Sibyl re-embeds existing memories in the background after you change a model. Read
[Changing the Embedding Model](../deployment/environment.md#changing-the-embedding-model) before you
do.

## Troubleshooting

### Nothing Comes Back

1. Check the project. Add `--all` to search every project you can read.
2. Remove filters such as `--domain` or `types`.
3. Try words that you expect to appear in the memory.
4. Check that you are in the right organization with `sibyl org list`.

### The Memory Exists but Is Not Found

1. Run `sibyl show <id>` to confirm you can read it.
2. Check whether something superseded it: `sibyl explore related <id> --rel SUPERSEDES`.
3. If you just saved it, it may still be processing. `sibyl remember --wait-searchable` waits until
   a new memory can be found.
4. Run your question with `--audit` to see what outranked it.

### Results Are Off Topic

1. Say more about what you are doing.
2. Pick the intent that fits the work.
3. Add `--no-related` to drop memories that are only connected to a match.

### Search Is Slow

Run `sibyl debug status` to check the server. A slow embedding provider slows every search. If the
provider fails or times out, Sibyl continues with word matches only, so results may also look less
relevant than usual.

## Next Steps

- [Capturing Knowledge](./capturing-knowledge.md): writing memories that are easy to find
- [Entity Types](./entity-types.md): what the types mean
- [External Sources](./sources.md): adding documentation to search
