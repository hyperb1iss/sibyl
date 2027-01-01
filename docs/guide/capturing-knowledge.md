---
title: Capturing Knowledge
description: Write a memory that somebody finds and understands months later
---

# Capturing Knowledge

This page shows how to write a memory that comes back when it is needed. It is for anyone who saves
to Sibyl, and for anyone who tells an agent what to save. Saving is the third step of the
[memory loop](./memory-loop.md).

```bash
sibyl remember "<what is true>" "<why, and what to do about it>" --kind decision
```

## A Weak Memory and a Strong One

Two people fix the same problem in a shop called Storefront. The first saves this:

```bash
sibyl remember "Fixed the checkout bug" "It works now. See my PR."
```

The second saves this:

```bash
sibyl remember "Checkout returns 502 when the payment worker starts before its queue" \
  "The worker connects once at startup and never retries, so every payment fails until it is
restarted. Fix: start the queue first, or set WORKER_RETRY=true. The worker log says
'connection refused: queue:5672'." \
  --kind error_pattern
```

Months later, somebody meets the problem again. Here is what each memory gives them, on a server
that searches by words only:

| They ask `sibyl context`                  | The weak one          | The strong one |
| ----------------------------------------- | --------------------- | -------------- |
| `"payments fail after a deploy"`          | No matching memories. | Found          |
| `"connection refused: queue:5672"`        | No matching memories. | Found          |
| `"WORKER_RETRY"`                          | No matching memories. | Found          |
| `"make the payment worker more reliable"` | No matching memories. | Found          |
| `"why does checkout return 502"`          | Found, but no help    | Found          |

The last row shows the real difference. The weak memory shares the word "checkout", so it comes
back:

```
episode_4be1c07a9d2f episode … | Fixed the checkout bug | It works now. See my PR.
```

A reader learns nothing from it. The strong one answers the question in the preview, before anyone
opens it:

```
error_pattern_9c2f61d0a7e4 error_pattern … | Checkout returns 502 when the payment worker starts
before its queue | The worker connects once at startup and never retries, so every payment fails
until it is restarted. Fix: start the queue first, or set WORKER_RETRY=true. The worker log says …
```

A server with an [embedding provider](../deployment/environment.md#embeddings) also matches by
meaning, which forgives other words. It cannot add what the memory never said.

## How to Write One

**State the finding in the title.** "Checkout returns 502 when the payment worker starts before its
queue" is an answer. "Checkout bug" is a topic. A preview shows about 100 characters of the title.

**Put the most important sentence first.** A preview shows at most 240 characters of the body, so
that is what an agent reads before it decides to open the memory.

**Say why.** A rule with its reason still helps when the situation changes. For a problem, give the
symptom, the cause and the fix. For a decision, name what you rejected.

**Quote what people will paste.** Put error messages, settings and function names in the text
exactly as they appear. To make a string find this memory every time, add it as a key, up to 16 of
them:

```bash
sibyl remember "Rebuild the search index after changing dimensions" "..." \
  --key SIBYL_GRAPH_EMBEDDING_DIMENSIONS
```

**Say when it applies, and when it does not.** Versions, environments and exceptions belong in the
memory. "Seen on staging only" can save the next person an hour.

**Keep one finding per memory.** Two findings are two memories. For a long one, write a file and
pass `--content-file notes.md`.

Then ask for it the way somebody else would, and see whether it comes back:

```bash
sibyl context "why do payments fail"
```

## What to Save, and What Not To

| Save                                          | Leave out                                                                                    |
| --------------------------------------------- | -------------------------------------------------------------------------------------------- |
| The cause of a problem that took time to find | What the code, the diff or the official documentation says                                   |
| A decision and its reason                     | Progress on a task. That is a [note](./projects-and-tasks.md#leave-a-note)                   |
| A setting or a requirement that surprised you | A guess you have not checked, unless you mark it with `--basis inferred`                     |
| A workaround, and why it is needed            | Passwords, tokens and keys, [not even privately](./sharing-memory.md#who-can-read-what)      |
| Steps you will want to repeat                 | News that is over tomorrow. Give it [an expiry](./sharing-memory.md#time-boxed-team-notices) |

## Pick a Kind

The kind tells a reader what they are looking at, and `--intent` uses it to rank results. Without
`--kind`, a memory is an `episode`. If none fits, that is fine too.

| You want to save                              | Kind                                     |
| --------------------------------------------- | ---------------------------------------- |
| A choice between options, and why             | `decision`                               |
| An error that can come back, and its fix      | `error_pattern`                          |
| Steps to repeat, in order                     | `procedure`                              |
| Something everyone must or must not do        | `rule`                                   |
| What you intend to do                         | `plan`                                   |
| Something worth trying                        | `idea`                                   |
| A statement you believe but cannot prove yet  | `claim`                                  |
| Anything else that happened or that you noted | `episode`, `note`, `session`, `artifact` |

A procedure is the only kind that a preview prints whole, so its steps are never cut in half.
[The Knowledge Graph](./knowledge-graph.md#entity-types) lists every type.

## Replace, Do Not Repeat

When something changes, say what the new memory does to the old one. Otherwise both come back, and
the reader has to guess:

```bash
sibyl remember "Storefront sessions last 14 days again" "30 days failed the security review." \
  --kind decision --related-to supersedes:decision_7be2140c55d8
```

The words are `supersedes:`, `contradicts:`, `requires:`, `supports:` and `decides:`, each followed
by a whole ID. An ID alone makes a general link. You can supersede what you saved yourself, and what
others saved in a project that you maintain. Outside a project, what the whole organization can read
takes the owner or an admin. The old memory then leaves recall for everyone who can read the new
one. If the new one is private, the others go on with the old one. To fix or retire a memory without
a new one, use [`sibyl correct`](../cli/memory.md#correct).

You do not need to link everything by hand. Sibyl links each new memory to the task you have in
progress, and to up to five close matches among your patterns, rules, templates, guides and topics.

## Other Ways to Save

- **Finish a task** with `sibyl task complete <id> --learnings "..."`. See
  [Finish With a Lesson](./projects-and-tasks.md#finish-with-a-lesson).
- **Split a page of notes** with [`sibyl reflect`](./memory-loop.md#reflect-sort-the-loose-notes).
- **From an MCP client**, call [`remember`](../api/mcp-remember.md). Its `memory_scope` says who can
  read the memory, and without it the project's default decides.
- **Import** what you have: [agent memories](../cli/ingest.md), or
  [documents, folders and mail](./sources.md).

`--tags` adds labels for browsing. They do not change how a memory ranks, so put the words that
matter in the text.
