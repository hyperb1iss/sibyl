---
title: Sources
description: Import a document, or crawl a website, from the command line
---

# Sources

Import a document into a project with `sibyl docs add`, or crawl a website for everybody with
`sibyl crawl`. [Outside Sources](../guide/sources.md) compares all ways to bring something in. For
the memory files of your coding agents, see [Agent Memories](./ingest.md).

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

## A Website: `sibyl crawl` {#crawl}

```bash
sibyl crawl add https://docs.example.com --name "Example docs" --include "/guide/*"
sibyl crawl ingest <source-id> --max-pages 200
sibyl crawl status <source-id>
sibyl crawl documents list --source <source-id>
```

`crawl add` registers the site and prints its ID. `crawl ingest` starts the crawl on the server.
Every ID here has to be given in full. Four things surprise people:

- `sibyl context` does not search crawled pages. They are on the web app's **Search** page.
- `crawl ingest` has its own `--depth`, and ignores the one given to `crawl add`.
- Crawling again does not update a page that is already stored.
- `sibyl crawl delete` removes a source and its pages without asking.

[Crawl a Website](../guide/sources.md#crawl-a-website) explains these, and
[Graph Linking](../guide/sources.md#graph-linking) explains `sibyl crawl link-graph`.
