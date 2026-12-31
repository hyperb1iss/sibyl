---
title: Sources
description: Import a document, and manage the folders the server reads
---

# Sources

Import a document into a project with `sibyl docs add`, and manage the folders that the server reads
with `sibyl sources`. [Outside Sources](../guide/sources.md) compares all ways to bring something
in. For the memory files of your coding agents, see [Agent Memories](./ingest.md).

## One Document: `sibyl docs add` {#docs}

```bash
sibyl docs add https://example.com/guide
sibyl docs add - --title "Release checklist" < checklist.md
sibyl docs list
```

[`sibyl context`](./memory.md#context) finds an imported document next to your memories.

A document goes to the project this directory is [linked to](./projects.md#link-a-directory), or to
`--project`. You need to be a contributor there. **Everyone in the organization can read it**, even
when the project's memories are private by default. `--collection` gives a group of documents a
label.

The command queues the import and returns. Add `--drain` to wait for it. It then exits 1 if the
import fails. If `--timeout` runs out first, the import goes on and the exit code is 0.

::: warning A path is read by the server

`sibyl docs add ./notes.md` sends the path. The server opens it on its own disk, and only inside the
folder that its `SIBYL_SOURCE_IMPORT_DIR` setting names. The file must have the same path on your
machine. From another machine, or with a server in Docker, send the text on stdin as shown above.

:::

The server refuses web addresses on private networks, such as `localhost` or `10.0.0.5`.

## Folders on the Server: `sibyl sources` {#folders}

```bash
sibyl sources list
sibyl sources status <source-id>
sibyl sources read <source-id>
sibyl sources documents list --source <source-id>
sibyl sources delete <source-id>
```

A source is a folder of Markdown files that the server reads for everybody. You add one in the
[web app](../guide/sources.md#local-folders). Every ID here has to be given in full. Two things
surprise people:

- `sibyl sources read` adds new files, and does not update a file that is already stored.
- `sibyl sources delete` removes a source and its documents without asking.

[Local Folders](../guide/sources.md#local-folders) explains these, and
[Graph Linking](../guide/sources.md#graph-linking) explains `sibyl sources link-graph`.

Up to version 1.11 this command was called `crawl`, and it could crawl a website. The
[websites that were crawled](../guide/sources.md#websites) are sources too. You can read and delete
their pages, but not crawl them again.
