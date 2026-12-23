---
title: External Sources
description: Ingest external documentation and make it searchable
---

# External Sources

Sibyl can store outside material next to your memories. There are two ways to bring it in:

- **Crawl a website**, such as a framework's documentation or an internal wiki. Sibyl follows links
  and stores each page it finds. Most of this page is about crawling.
- **Import records**, such as documents, agent transcripts, or a mailbox. Each becomes a raw memory.
  See [Source Import](#source-import).

The main difference is where you search for them afterwards. Crawled pages appear in the web UI's
search and the MCP `search` tool, and are shared with your whole organization. Imported records are
memories with a [scope](../users/sharing-memory.md), and `sibyl context` finds them.

## Adding Sources

### Via CLI

Adding a source and crawling it are two steps:

```bash
# 1. Register the site. This prints the source ID
sibyl crawl add "https://react.dev/reference/react" --name "React Reference"

# 2. Crawl it
sibyl crawl ingest source_abc123
```

To crawl only part of a site, give the paths you want:

```bash
sibyl crawl add "https://nextjs.org/docs" \
  --name "Next.js Docs" \
  --include "/docs/*"
```

A page is crawled when its path matches any pattern you give. If the site has an `llms.txt` or
`llms-full.txt` file, Sibyl reads that file and the pages it links to instead, and your patterns and
`--depth` do not apply.

Choose how much to crawl with `crawl ingest`:

| Option        | Default | Meaning                                                |
| ------------- | ------- | ------------------------------------------------------ |
| `--max-pages` | 50      | Stop after this many pages (at most 500)               |
| `--depth`     | 3       | How many links away from the start page to go (1 to 5) |
| `--no-embed`  | off     | Skip embeddings, so only word matches find these pages |

`crawl add` has a `--depth` option too, but `crawl ingest` does not read it. Set the depth on
`crawl ingest`.

### Via Web UI

Open **sources** and click **add a source**. Enter the site's address and click **read it**. Under
**more** you can name it, choose how many links deep to go, and limit which pages it reads. The web
UI reads the first 50 pages of a site; use `sibyl crawl ingest` with `--max-pages` for more. The
same dialog can read a folder of Markdown files on the server. See [Local Folders](#local-folders).

![Managing Sources](/screenshots/web-sources.png)

### Via MCP

```python
manage("crawl", data={"url": "https://react.dev/reference/react", "depth": 2})
```

This registers the source and starts the crawl. Do not use `add` with `entity_type="source"`: it
stores a note about the site and crawls nothing.

### Local Folders

In the same dialog, choose **a folder** and enter a path on the server. Sibyl reads the `.md` and
`.template` files in that folder, and creates a `guide` entity for each one so that `sibyl context`
can find it.

The folder must be inside the server's import folder, which `SIBYL_SOURCE_IMPORT_DIR` sets
(`./source-imports` by default). Symlinks are refused.

## Crawling Process

When a crawl starts, Sibyl:

1. **Looks for a page list** such as `llms.txt`. If the site has a usable one, Sibyl reads the pages
   it lists instead of following links.
2. **Follows links** from the start page, within the same site, up to the depth and page limits. It
   loads pages in a headless browser, so pages built with JavaScript work.
3. **Splits** each page into chunks.
4. **Embeds** each chunk with your configured
   [embedding provider](../deployment/environment.md#embeddings).
5. **Stores** the pages and chunks.

Pages behind a login cannot be crawled.

### Crawl Depth

| Depth | Pages crawled                                           |
| ----- | ------------------------------------------------------- |
| 1     | The start page and the pages it links to                |
| 2     | Those, and the pages they link to                       |
| 3     | One link further, which covers most documentation sites |

::: warning Crawl responsibly

Each extra level can multiply the number of pages. Sibyl does not read the crawl rules in a site's
`robots.txt`, so check that you are allowed to crawl a site, and start with a small `--max-pages`.

:::

## Searching Documents

Crawled pages appear on the search page in the web UI, under **docs** and **code**, and in the MCP
`search` tool:

```python
# Only this source
search(
    "useState dependency array",
    types=["document"],
    source_name="React Reference",
    all_projects=True,
)
```

`sibyl context` and `sibyl search` do not include crawled pages. To bring a page's knowledge into
context packs, [link the source to the graph](#graph-linking).

After you change the embedding model, only word matches find crawled pages until they are embedded
again. During that time the vector-only endpoints `/api/rag/search` and `/api/rag/code-examples`
return nothing for them. See
[Changing the Embedding Model](../deployment/environment.md#changing-the-embedding-model).

## Managing Sources

```bash
sibyl crawl list                                      # sources and page counts
sibyl crawl status source_abc123                      # running, done or failed
sibyl crawl documents list --source source_abc123     # stored pages
```

You can change a source's name and settings in the web UI.

### Keep Sources Updated

Crawling a source again adds pages that are new. It **skips every page that is already stored**,
even if the page has changed. To pick up changes, delete the source and crawl it from the start:

```bash
sibyl crawl delete source_abc123
sibyl crawl add "https://react.dev/reference/react" --name "React Reference"
sibyl crawl ingest source_def456
```

### Delete Source

::: danger Deleting is permanent

`sibyl crawl delete` removes the source with all its pages and chunks. There is no undo.

For a [local folder](#local-folders), it leaves behind the `guide` entities that Sibyl made from the
files. Find them with `sibyl entity list --type guide` and delete them one by one.

:::

## Graph Linking

Graph linking reads the crawled chunks with a language model, finds what they talk about, and
connects matching entities in your graph to the page. For example, your "OAuth token refresh"
pattern gets a `DOCUMENTED_IN` relationship to the documentation page that covers it.

```bash
# See how much is waiting
sibyl crawl link-graph source_abc123 --dry-run

# Link one source, or use "all"
sibyl crawl link-graph source_abc123
```

By default, linking only connects entities that already exist. Add `--create-new` to also create
entities for things that are not in the graph yet.

## Source Import

Importing brings records you already have into raw memory. Pick the command for the kind of record:

| To import                                             | Use                                                       |
| ----------------------------------------------------- | --------------------------------------------------------- |
| A document, a web page, or text                       | [`sibyl docs`](../cli/sources.md#docs)                    |
| Claude Code or Codex transcripts                      | [`sibyl ingest claude-code` or `codex`](../cli/ingest.md) |
| The memory files those agents keep on your machine    | [`sibyl ingest memories`](../cli/ingest.md)               |
| A mailbox (mbox file, Maildir folder, or IMAP server) | **import** on the memory page in the web UI               |

Each email, document, memory file, or transcript turn becomes one raw memory that keeps its text and
where it came from.

Except for memory files, which the CLI sends itself, imports run in the background and save their
progress after every batch, so a large one can stop and resume without storing anything twice.
Follow one on the import page of the [memory workspace](./memory-workspace.md).

The server reads files from its own disk, and only inside the folder that `SIBYL_SOURCE_IMPORT_DIR`
names. Put a mailbox archive there first.

For an IMAP mailbox, enter an address such as `imaps://ana@imap.example.com/INBOX`. TLS is required.
The password never goes in the form: set it on the server in an environment variable named after the
host, port, and user, here `SIBYL_SOURCE_IMPORT_IMAP_IMAP_EXAMPLE_COM_993_ANA_PASSWORD`.

### Who Can Import

An import writes as the person who started it, so it needs the same access as saving a memory
directly:

- the member, admin, or owner role in the organization
- for an import into a project, the contributor role on that project
- for an import started with an API key, a key with write access that covers the target memory space

Sibyl checks this again before every batch. The import stops with the status `failed`, and shows the
reason, if the person leaves the organization or loses the role, if they are a bot whose sponsor
left, or if the API key is revoked or expires. Batches that already finished are kept, and nothing
more is written.

## Troubleshooting

### The Crawl Does Not Finish

Run `sibyl crawl status source_abc123` to see whether it is still running. You can cancel a running
crawl with **stop** on the **sources** page. If the status is wrong after a server restart, open
**more** on the source and choose **count pages again** (**count files again** for a folder), which
works it out from the stored pages.

### No Documents After a Crawl

- Did you run `sibyl crawl ingest`? `crawl add` alone does not crawl.
- Do your `--include` patterns match? They are compared with the path, such as `/docs/*`, and a page
  must match one of them.
- Does the site need a login, or block automated visitors?
- Is it on `localhost`? Sibyl does not crawl local addresses.

Errors from the crawl are in the server log: `sibyl logs tail -l error`.

### Search Does Not Find a Page

1. Check that the page was stored: `sibyl crawl documents list --source source_abc123`.
2. Search in the web UI or with MCP `search`. `sibyl context` does not cover crawled pages.
3. With MCP `search`, a `project` filter leaves crawled pages out. Name the source or add
   `types=["document"]`.

## Next Steps

- [Semantic Search](./semantic-search.md): searching documents and memories
- [Memory Workspace](./memory-workspace.md): following imports in the web UI
- [`sibyl crawl`](../cli/sources.md#crawl): the crawl commands
