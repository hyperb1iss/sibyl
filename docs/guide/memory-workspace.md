---
title: Memory Workspace
description: The web surface for captures, imports, and synthesis
---

# Memory Workspace

The memory workspace is the **memory** section of the web UI. Use it to read what has been saved,
fix or remove a memory, follow imports, and build documents from memory.

You never have to work through it. Sibyl processes new memories on its own, and nothing waits there
for your approval.

## What's in the Workspace

| Page                 | Address              | Use it to                                                    |
| -------------------- | -------------------- | ------------------------------------------------------------ |
| **latest**           | `/memory`            | Read what was saved most recently                            |
| **browse**           | `/entities`          | Look through every memory, by kind                           |
| **captures**         | `/memory/captures`   | Read the original text of a memory, and correct or remove it |
| **activity**         | `/memory/activity`   | See what came in, who read it, and what changed              |
| **import**           | `/memory/imports`    | Start and follow imports                                     |
| **write a document** | `/memory/synthesize` | Build a document from memory                                 |

The first four are tabs. **import** and **write a document** open from **activity**. Each capture
also has a page of its own at `/memory/sources/<id>`, with its history.

You need to be signed in, and you see only the memories your [scopes](../users/sharing-memory.md)
allow in the current [organization](./multi-tenancy.md).

## Activity

The activity page lists the latest captures and imports, day by day. You can narrow it by who can
read them.

Owners and admins also see activity from the [audit log](../admin/audit-log.md): recent recalls,
inspections, synthesis runs, and which agents have read memory.

## Captures

A **capture** is the original text of something saved with `sibyl remember`, an agent, or an import.
Open one to read it and see where it came from. The page calls them raw notes.

Some captures have not become a memory in the graph yet; the filter calls these **not yet**. They
are still saved, and search still finds them. They are not work to do. The
[dream cycle](./memory-loop.md#the-reflection-dream-cycle) picks out what is worth promoting to the
graph.

### Correcting a Memory

When a memory is wrong, open the capture, choose **correct or hide it**, and say what should change.
Sibyl first shows what the change will affect. Every choice below except **bring it back** stops the
memory from being recalled.

| Choice                   | Action in `sibyl correct` | Use it when                                  |
| ------------------------ | ------------------------- | -------------------------------------------- |
| it's wrong               | `wrong`                   | It is not true                               |
| it's out of date         | `stale`                   | It is not current                            |
| it repeats another note  | `duplicate`               | It is already saved                          |
| another note replaces it | `superseded`              | A newer memory says it better                |
| it's sensitive           | `mark_sensitive`          | It should not be shown                       |
| hide it from agents      | `hide`                    | It is true, but gets in the way              |
| black out the words      | `redact`                  | Nobody should be able to read its text       |
| delete it                | `delete`                  | It should be gone from recall, text included |
| bring it back            | `restore`                 | You want to take back an earlier correction  |

**Black out the words** and **delete it** hide the text from everyone, but the server keeps it, so
you can still bring it back. If a memory holds a password or a key, change that password or key.

[Memory governance](../cli/memory.md) describes the same corrections on the command line.

## Imports

Choose what you are bringing in, say where it is, and pick who can read it. The page then shows
progress, and lets you call the import off or carry on from where it stopped.
[Source Import](./sources.md#source-import) explains what you can import and who may do it.

## Write a Document

Say what you want written, change the outline, and have it written. See
[Source-Grounded Synthesis](./synthesis.md).

## Preview What an Agent Can Recall

A **memory space** is one area of memory with its own readers, such as a team's. Before you give an
agent access to one, check what it would be able to recall:

```bash
sibyl admin memory space preview-agent <agent-id> --space <memory-space-id>
```

## Upgrading From 1.3.1 or Earlier

A memory saved before version 1.3.2 can appear twice in the capture list: once as its original text,
and once as the entry made from it. This is harmless.

To hide the duplicates, an operator can run the `CONTENT_RAW_CAPTURE_PROJECTION_FOLD_BACKFILL` query
from `sibyl_core.backends.surreal.content_schema` against the content database. It deletes nothing.
It reads every stored capture, so run it when the server is quiet.

## Next Steps

- [The Memory Loop](./memory-loop.md): context, act, remember, reflect
- [External Sources](./sources.md): crawling and importing
- [Synthesis](./synthesis.md): building documents
