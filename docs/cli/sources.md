---
title: Sources
description: Bring documents and websites into Sibyl
---

# Sources

Import documents into a project, or crawl a website for reference. To import what your coding agents
already know, see [Agent Memories](./ingest.md).

## One document: `sibyl docs add` {#docs}

```bash
sibyl docs add https://example.com/guide
sibyl docs add - --title "Release checklist" < checklist.md
sibyl docs list
```

[`sibyl context`](./memory.md#context) finds an imported document next to your memories.

A document goes to the project this directory is [linked to](./projects.md#link-a-directory), or to
`--project`. You need to be a contributor there. Everyone who can read the project can read the
document, even when the project's memories are private by default. `--collection` gives a group of
documents a label.

The command queues the import and returns. Add `--drain` to wait for it. It then exits 1 if the
import fails. If `--timeout` runs out first, the import goes on and the exit code is 0.

::: warning A path is read by the server

`sibyl docs add ./notes.md` sends the path. The server opens it on its own disk, and only inside the
folder that its `SIBYL_SOURCE_IMPORT_DIR` setting names. The file must have the same path on your
machine. From another machine, or with a server in Docker, send the text on stdin as shown above.

:::

The server refuses web addresses on private networks, such as `localhost` or `10.0.0.5`.

## A website: `sibyl crawl` {#crawl}

```bash
sibyl crawl add https://docs.example.com --name "Example docs" --pattern "/guide/*"
sibyl crawl ingest <source-id> --max-pages 200
sibyl crawl status <source-id>
sibyl crawl documents list
```

`crawl add` registers the site, and `crawl ingest` starts the crawl on the server. You need the
owner, admin or member role in the organization.

Crawled pages are on the **Search** page of the web app and in the MCP `search` tool.
`sibyl context` does not search them. It finds what they say only through the graph entities they
are linked to, as described below.

- A page is crawled when its path matches any `--pattern`.
- `crawl ingest` takes its own `--depth` and does not use the one given to `crawl add`.
- Crawling again adds new pages. A page Sibyl already has keeps its earlier text, even if the site
  changed. To pick up changes, delete the source, then add and crawl it again.
- `sibyl crawl delete <source-id>` removes a source and all its pages. It does not ask first.

A crawl links each page to graph entities it mentions, when they already exist.
`sibyl crawl link-graph <source-id> --create-new` also creates entities for things the graph does
not know yet. It needs a language model on the server, and handles up to 10 batches per run. Repeat
it while the number of remaining pages goes down; text that names nothing always counts as
remaining.

[External Sources](../guide/sources.md) explains crawling in more depth and shows it in the web app.
