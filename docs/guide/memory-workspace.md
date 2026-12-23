---
title: Memory Workspace
description: The web surface for captures, imports, and synthesis
---

# Memory Workspace

The memory workspace is the **Memory** section of the web UI. Use it to see what has been saved, fix
or remove a memory, follow imports, and build documents from memory.

You never have to work through it. Sibyl processes new memories on its own, and nothing waits there
for your approval.

## What's in the Workspace

| Page           | Address                | Use it to                                        |
| -------------- | ---------------------- | ------------------------------------------------ |
| **Overview**   | `/memory`              | See recent captures, imports, and activity       |
| **Captures**   | `/memory/captures`     | Browse saved memories, and correct or remove one |
| **Imports**    | `/memory/imports`      | Start and follow imports                         |
| **Sources**    | `/memory/sources/<id>` | Inspect one memory's source and history          |
| **Synthesize** | `/memory/synthesize`   | Build a document from memory                     |

You need to be signed in, and you see only the memories your [scopes](../users/sharing-memory.md)
allow in the current [organization](./multi-tenancy.md).

## Overview

The overview lists the latest captures and imports, and the candidates that reflection found. You
can filter it by scope.

Owners and admins also see activity from the [audit log](../admin/audit-log.md): recent recalls,
inspections, synthesis runs, and which agents have read memory. For everyone else those panels stay
empty, and a notice says that some panels are not available for their role.

## Captures

A **capture** is the original text of something saved with `sibyl remember`, an agent, or an import.
Open one to read it, see where it came from, and see which entities it is linked to.

An **unlinked** capture has no entity in the graph. It is still saved, and search still finds it.
The unlinked count is not a list of work to do. The
[dream cycle](./memory-loop.md#the-reflection-dream-cycle) picks out what is worth promoting to the
graph.

### Correcting a Memory

When a memory is wrong, open the capture, choose **Inspect source or make a correction**, and pick
an action. Sibyl first shows what the change will affect. Every action below except **Restore**
stops the memory from being recalled.

| Correction                      | Use it when                                   |
| ------------------------------- | --------------------------------------------- |
| Mark wrong, stale, or duplicate | It is not true, not current, or already saved |
| Supersede                       | Another memory replaces it                    |
| Hide                            | It is true, but gets in the way               |
| Mark sensitive                  | It should not be shown                        |
| Redact                          | Nobody should be able to read its text        |
| Delete                          | It should be gone from recall, text included  |
| Restore                         | You want to take back an earlier correction   |

Redact and Delete hide the text from everyone, but the server keeps it, so Restore can bring it
back. If a memory holds a password or a key, change that password or key.

[Memory governance](../cli/memory.md) describes the same corrections on the command line.

## Imports

Choose the kind of source, give its location, and pick the scope the memories should have. The page
then shows progress, and lets you resume or cancel the import.
[Source Import](./sources.md#source-import) explains what you can import and who may do it.

## Synthesize

Set a goal, adjust the outline, and draft. See [Source-Grounded Synthesis](./synthesis.md).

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
