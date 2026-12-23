---
title: The Memory Loop
description: Context, act, remember, reflect - the cycle Sibyl is built around
---

# The Memory Loop 🔮

People and AI agents use Sibyl through the same four steps: **context, act, remember, reflect.** You
load what is already known, do the work, save what you learned, and turn the session's notes into
memories the next session can find.

```mermaid
flowchart LR
    R(["CONTEXT<br/>Load what is already known"])
    A(["ACT<br/>Do the work"])
    M(["REMEMBER<br/>Save decisions and lessons"])
    RF(["REFLECT<br/>Turn session notes into memories"])
    R --> A --> M --> RF
    RF -.->|the next session starts here| R
```

The examples below use the CLI. The same steps exist as [MCP tools](./claude-code.md).

## Context

`sibyl context` takes a goal and lists the memories that bear on it, with a short preview of each.
It searches by meaning and by keyword. Read one in full with `sibyl show <id>`.

```bash
# Load context for a goal
sibyl context "implement OAuth refresh"

# Tell Sibyl what kind of work this is
sibyl context "design the rate limiter" --intent plan

# Get the whole text, to paste into another agent's prompt
sibyl context "why is login flaky" --full --budget 1500
```

The command reads one project: the one linked to the current directory, or the one you name with
`--project`. With neither, it uses your context's default project, or stops if there is none. Link a
repository once with `sibyl project link`, or pass `--all` to read every project you can access.
[The `context` reference](../cli/memory.md#context) covers the rest.

## Act

The middle of the loop is the work itself. Track it as a task so the next session can see where it
stands:

```bash
sibyl task start <task_id>
sibyl task note <task_id> "Found the root cause in the token service"
```

See [Task Management](./task-management.md) for the full lifecycle.

## Remember

`sibyl remember` saves one memory: a title, a body, and a kind that says what sort of knowledge it
is.

```bash
# The default kind is episode: something that happened or that you learned
sibyl remember "Embedded Surreal is single-writer" "Fine for local dev, not for shared servers"

# A decision, with its reason
sibyl remember "Chose SurrealDB" "One engine replaces three backends" --kind decision

# A plan
sibyl remember "Q3 reflection rollout" "Enable one organization at a time" --kind plan
```

The kinds are `episode`, `decision`, `procedure`, `error_pattern`, `rule`, `plan`, `idea`, `claim`,
`artifact`, `session` and `note`. See [Entity Types](./entity-types.md) for what each one means.

`remember` returns as soon as the server accepts the memory, and indexing finishes in the
background. Add `--wait-searchable` when the next command has to find it.

A memory is private to you unless you or the project's settings share it. See
[Sharing Memory](../users/sharing-memory.md).

## Reflect

`sibyl reflect` reads a session's worth of notes and extracts the parts worth keeping. Each
extracted part is a **candidate**: a suggested memory that has not been saved yet.

```bash
# Show the candidates without saving them
cat session-notes.md | sibyl reflect

# Save the candidates as memories
sibyl reflect --persist < session-notes.md

# Save them to the review queue, for someone to check first
sibyl reflect --persist --review < session-notes.md
```

## The Reflection Dream-Cycle 🌙

The server also reflects on its own. Every night at 03:30 server time, a job called the dream cycle
works through each organization's pending candidates. It saves those that pass automatic review,
archives those it cannot support, and leaves the rest in the queue. It records a receipt for every
decision.

You can also start this work yourself. `drain` reviews the pending candidates; `dream` runs the
whole nightly job and needs an organization owner or admin. Both change nothing until you add
`--apply`:

```bash
sibyl admin memory review drain            # preview the review
sibyl admin memory review drain --apply    # review them now

sibyl admin memory review dream            # queue a dry run of the whole job
sibyl admin memory review dream --apply    # queue a real run

sibyl admin memory review status           # past runs and their receipts
```

## Inspecting Memory

These commands show where a memory came from and what happened to it:

```bash
sibyl correct <id>                       # its revisions, corrections and sources
sibyl context "<words>" --raw            # the original text, as it was captured
sibyl admin memory promote <candidate>   # what promoting a candidate would do
sibyl admin memory audit                 # who read, saved or changed what
```

## Offline Writes

When the CLI cannot reach the server, it keeps your writes in a local queue and sends them later.

```bash
sibyl pending-writes list            # what is queued, without the contents
sibyl pending-writes retry           # send the queue now
sibyl pending-writes discard <id>    # drop a queued write without sending it
```

Queued writes are plain JSON files under `~/.config/sibyl/pending_writes`. They are not encrypted;
file permissions limit them to your user account. See
[`sibyl pending-writes`](../cli/pending-writes.md).

## The Loop in Other Surfaces

- **MCP tools:** `context`, `remember` and `reflect` match the CLI commands. See
  [Agents & MCP](./claude-code.md).
- **Claude Code hook:** when a session starts or resumes, the SessionStart hook prints the linked
  project's active tasks and a few related memories. See [Skills & Hooks](./skills.md).
- **Web app:** the [memory workspace](./memory-workspace.md) shows captures, imports, and synthesis.

You can also add knowledge in bulk: `sibyl ingest claude-code` and `sibyl ingest codex` import past
agent transcripts, and [`sibyl docs`](../cli/sources.md#docs) imports reference documents.

## Next Steps

- [Capturing Knowledge](./capturing-knowledge.md): how to write a memory that is useful later
- [Task Management](./task-management.md): the act step in detail
- [Synthesis](./synthesis.md): draft verified documents from memory
- [Memory Workspace](./memory-workspace.md): the loop in the web app
