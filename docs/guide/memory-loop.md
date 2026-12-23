---
title: The Memory Loop
description: The four steps that make Sibyl useful, for you and for your agents
---

# The Memory Loop

Sibyl gets useful through a habit of four steps: look up what is known, do the work, save what you
learned, and turn loose notes into memories. This page shows the whole loop once, for a person at
the command line. An agent with the [Sibyl skill](./skills.md) does the same by itself.

```mermaid
flowchart LR
    C(["CONTEXT<br/>What is already known?"])
    A(["ACT<br/>Do the work"])
    M(["REMEMBER<br/>Save what you learned"])
    R(["REFLECT<br/>Sort the loose notes"])
    C --> A --> M --> R
    R -.->|the next session starts here| C
```

Before you start, link the repository to a project once: `cd ~/code/storefront`, then
`sibyl project link`. See
[Create and Link a Project](./projects-and-tasks.md#create-and-link-a-project).

## Context: Look It Up First

Say what you are about to do, in the words you would use with a colleague:

```bash
sibyl context "payments fail after a deploy" --intent debug
```

```
project=project_4f1d7a20c9be
No matching memories.
```

Nobody has met this problem yet, so you investigate. When there are matches, Sibyl prints a short
preview of each. Read one in full with `sibyl show <id>`. [Finding It Again](./semantic-search.md)
explains the options and the output.

## Act: Do the Work

Track the work as a task, so that others see what is taken and where it stands:

```bash
sibyl task start <task-id>
sibyl task note <task-id> "The worker log says 'connection refused: queue:5672'"
```

[Projects and Tasks](./projects-and-tasks.md) has the rest.

## Remember: Save What You Learned

Save it as soon as you are sure, while you still know the details:

```bash
sibyl remember "Checkout returns 502 when the payment worker starts before its queue" \
  "The worker connects once at startup and never retries, so every payment fails until it is
restarted. Fix: start the queue first, or set WORKER_RETRY=true. The worker log says
'connection refused: queue:5672'." \
  --kind error_pattern --scope project
```

`--scope project` lets your colleagues find it. Without it, the memory is private to you, unless the
project [shares new memories](./sharing-memory.md#project-default-scope). A lesson that belongs to a
task can go into the task instead, with `sibyl task complete --learnings`.
[Capturing Knowledge](./capturing-knowledge.md) shows what makes a memory worth finding.

## Reflect: Sort the Loose Notes

After a long session you may have pages of notes. `sibyl reflect` splits them into separate
memories:

```bash
sibyl reflect < session-notes.md                      # shows what it found, saves nothing
sibyl reflect --persist < session-notes.md            # saves it, with the original notes
sibyl reflect --persist --review < session-notes.md   # puts it in the review queue instead
```

It looks for wording such as "decided" or "we will", without calling a model. So write notes in
plain sentences, and check the preview first.

## Check That the Loop Closes

Ask again, as the next session would:

```bash
sibyl context "payments fail after a deploy" --intent debug
```

```
project=project_4f1d7a20c9be
error_pattern_9c2f61d0a7e4 error_pattern src=0b7c1f7e-6a5d-4c0e-9a86-1d5f0f3f9c11 rev=1
  as_of=2026-03-02 scope=project | Checkout returns 502 when the payment worker starts before its
  queue | The worker connects once at startup and never retries, so every payment fails until it is
  restarted. Fix: start the queue first, or set WORKER_RETRY=true. The worker log says 'connection
  refused: queue:5672'.
```

Each result is one line. Here it is wrapped to fit the page. If it does not come back right away,
wait a moment: indexing finishes in the background after `remember` returns. When the next command
has to find it, save with `--wait-searchable`.

## The Reflection Dream Cycle

The server tidies memory by itself. Every night at 03:30, server time, a job called the dream cycle
goes through each organization:

1. It reads recent raw memories, such as imported transcripts, and drafts **candidates** from them.
   A candidate is a suggested memory that is not saved yet.
2. It checks each candidate against the text it came from.
3. It saves the ones that hold up, and archives the others with the reason. When it cannot tell, it
   leaves the candidate in the queue for a later night or for a person.

It uses the [language model](../deployment/environment.md#consolidation-input-budget) set up on the
server, within a budget. It never shares anything with a team, and it refuses candidates that look
sensitive, that repeat or contradict something known, or that have lost their source. Every decision
leaves a receipt.

Any member can work through the queue by hand. Running the whole job, or reading its history, takes
an owner or admin. Nothing changes until you add `--apply`:

```bash
sibyl admin memory review drain            # preview the review of waiting candidates
sibyl admin memory review drain --apply    # review them now
sibyl admin memory review dream --apply    # run the whole nightly job now
sibyl admin memory review status           # past runs and what they decided
```

## When the Server Is Away

The CLI keeps what you save in a queue on your machine, and sends it when the server is back. The
queue is plain text, readable only by your user account. See
[Pending Writes](../cli/pending-writes.md).
