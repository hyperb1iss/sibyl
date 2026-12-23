---
title: Capturing Knowledge
description: How to effectively capture learnings in Sibyl
---

# Capturing Knowledge

This page covers what is worth saving in Sibyl, how to save it, how to write it so a later search
finds it, and what the server does with it afterwards. Capture is the **remember** step of the
[memory loop](./memory-loop.md).

## The Basics

Save something with a title and a body:

```bash
sibyl remember "Embedded SurrealDB is single-writer" "Fine for local dev, not for shared servers"
```

That stores an `episode`, the default kind. Pass `--kind` when the memory is something more
specific:

```bash
sibyl remember "Chose SurrealDB" "One engine replaces three backends" --kind decision
sibyl remember "Never commit .env" "Environment files must be gitignored" --kind rule
```

You can also capture without writing a memory yourself:

- **Finish a task with learnings.** `sibyl task complete task_xyz --learnings "..."` saves the
  learnings as their own memory.
- **Reflect on notes.** `sibyl reflect` picks likely memories out of a longer set of raw notes. See
  [The Memory Loop](./memory-loop.md).
- **Import what already exists.** `sibyl ingest` imports past Claude Code and Codex sessions and the
  memory files those tools keep. `sibyl docs` imports documents. [Crawling](./sources.md) brings in
  documentation sites.

## Who Can See It

A new memory is private to you, unless its project has been set to
[share captures by default](./project-organization.md#where-captures-land). To share one, name the
scope:

```bash
sibyl remember "API response format" "Every endpoint returns data, error, and meta" \
  --kind pattern --scope project
```

`--scope` accepts `private`, `project`, or `team`. Team scope also needs the team's ID in
`--scope-key`. [Sharing Memory](../users/sharing-memory.md) explains who can read each one.

## What to Capture

**Always capture:**

- Solutions that took debugging to find
- Settings or requirements that surprised you
- Recurring errors and their fixes
- Decisions, with the reasons behind them
- How two systems connect

**Consider capturing:**

- Code structures that work well
- Performance findings
- Useful flags and library features
- Workarounds, with the reason they are needed

**Skip:**

- Anything the official documentation already explains well
- Progress updates on a task. Use `sibyl task note` for those
- Secrets, tokens, and passwords

If something is only true for a while, such as an ongoing incident, add `--expires 2h`. Sibyl
retires the memory after that time, up to 30 days.

## Quality Guidelines

A useful memory still makes sense to someone who was not there. Cover:

1. **What** happened or was discovered
2. **Why**: the root cause or reasoning
3. **How** you fixed it or what to do
4. **When** it applies
5. **Caveats**: edge cases and limits

### Examples

**Bad:**

```bash
sibyl remember "Fixed the bug" "It works now"
```

**Good:**

```bash
sibyl remember "JWT refresh fails when the Redis key expires" \
  "Root cause: the token service does not handle the WRONGTYPE error Redis returns when the
refresh key has expired and been reused for another type.

Fix: catch the error when reading the key, and issue a new token.

Affects: every service that refreshes tokens through the shared auth client." \
  --kind error_pattern
```

For a longer memory, write it in a file and pass `--content-file ./notes.md`.

### Template

```
**Problem or discovery:**
[What you encountered]

**Root cause:**
[Why it happened]

**Solution:**
[How to fix or implement it]

**Context:**
[When this applies]

**Caveats:**
[Edge cases, limitations]
```

## Search-Friendly Content

Search matches both meaning and exact words, so include the words someone would search for.

**Name the technology and the synonyms:**

```bash
sibyl remember "Connection pool exhaustion" \
  "Also known as pool starvation or a connection leak. In SQLAlchemy, it happens when..."
```

**Quote error messages exactly:**

```bash
sibyl remember "Redis WRONGTYPE error on key reuse" \
  "WRONGTYPE Operation against a key holding the wrong kind of value. This happens when..." \
  --kind error_pattern
```

**Add an exact key** for a string that should always find this memory, such as an error code, a
config flag, or a function name. `--key` can be repeated up to 16 times:

```bash
sibyl remember "Rebuild the search index after changing dimensions" "..." \
  --key SIBYL_GRAPH_EMBEDDING_DIMENSIONS
```

**Check that it can be found** by asking for it the way somebody else would:

```bash
sibyl context "why do requests hang under load"
```

## Task Learnings

When you complete a task, record what the next person would want to know:

```bash
sibyl task complete task_xyz --learnings "OAuth redirect URIs must match exactly, including
trailing slashes. The provider returns a generic error on a mismatch, so test with the exact
production URL."
```

Good things to include are what was harder than expected, what you would do differently, and which
documentation helped.

Use task learnings for what the task taught you. Use `sibyl remember` for a discovery that stands on
its own, or when you want to choose its kind.

## Auto-Linking

When you save a memory, Sibyl looks for similar patterns, rules, templates, guides, and topics, and
links up to five close matches to it.

You can also link memories yourself, and say how they relate:

```bash
sibyl remember "Use rotating refresh tokens" "..." --kind decision \
  --related-to supersedes:decision_abc,supports:plan_xyz
```

The prefixes are `supersedes:`, `contradicts:`, `requires:`, `supports:`, and `decides:`. An ID
without a prefix creates a general link. Search stops returning a memory once another one supersedes
it, so use `supersedes:` when you replace something. MCP tools take the same values in `related_to`.

## Choosing a Kind

| Situation                       | Kind            | Example                          |
| ------------------------------- | --------------- | -------------------------------- |
| Figured out why something broke | `episode`       | "Redis WRONGTYPE on TTL expiry"  |
| Found a reusable approach       | `pattern`       | "Retry with exponential backoff" |
| Chose between options           | `decision`      | "Chose SurrealDB"                |
| Discovered a constraint         | `rule`          | "Never store PII in logs"        |
| Hit a recurring error           | `error_pattern` | "CORS preflight fails on POST"   |
| Wrote down repeatable steps     | `procedure`     | "Rotate the signing key"         |

[Entity Types](./entity-types.md) lists the rest.

## Tags

`--tags` adds comma-separated labels for browsing and filtering. Tags do not affect how search ranks
a memory, so put important words in the title or body too.

## Capturing Through MCP

Agents connected over MCP use `remember` for memories:

```python
remember(
    title="Chose SurrealDB for the runtime",
    content="One engine replaces three backends...",
    kind="decision",
    project="proj_abc",
)
```

`reflect` picks likely memories out of raw notes. Without `persist` it only returns them:

```python
# Save the results to the graph
reflect(content="Long session notes...", project="proj_abc", persist=True)

# Or hold them for review first
reflect(content="Long session notes...", project="proj_abc", persist=True, persist_review=True)
```

Completing a task records its learnings:

```python
manage(
    action="complete_task",
    entity_id="task_xyz",
    data={"learnings": "Key insight about the OAuth implementation..."},
)
```

## What Happens After a Capture

You do not need to do anything after saving a memory. The server does the rest:

**Right away,** it links the memory to related ones, cuts a long text into searchable passages, and
checks for near-duplicates. If it finds a close match or a possible contradiction, it stores the
memory anyway and returns a warning.

**Every night at 03:30,** a job called the dream cycle looks through each organization's memories:

1. It reads recent raw memories that have not been processed and drafts candidate memories from
   them.
2. It checks each candidate against the sources it came from.
3. It adds the ones that pass to the graph, and archives the ones that fail with the reason.
   Candidates it is unsure about stay pending for a later run.

The dream cycle promotes memories only within private, delegated, or project scope. It never shares
anything with a team or the organization. It also refuses candidates that look sensitive, duplicate
or contradict something already known, or have lost their source.

Combining related memories and checking candidates use the language model configured on the server.

Organization owners and admins can see what each run did, and run one by hand:

```bash
# Recent runs and the decisions they made
sibyl admin memory review status

# Preview a run, then run it for real
sibyl admin memory review dream
sibyl admin memory review dream --apply
```

[The Memory Loop](./memory-loop.md#the-reflection-dream-cycle) has more on reflection and review.

## Review Checklist

- [ ] The title says what the memory is about
- [ ] The body explains why as well as what
- [ ] The kind fits
- [ ] The scope lets the right people see it
- [ ] It contains the words someone would search for
- [ ] It links to anything it replaces

## Next Steps

- [The Memory Loop](./memory-loop.md): where capture fits in daily work
- [Entity Types](./entity-types.md): choosing the right kind
- [Semantic Search](./semantic-search.md): finding what you saved
- [Task Management](./task-management.md): recording learnings on tasks
