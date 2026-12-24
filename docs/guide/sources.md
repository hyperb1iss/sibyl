---
title: Outside Sources
description: Bring websites, documents, transcripts and mail into Sibyl
---

# Outside Sources

Sibyl can hold material from elsewhere next to your memories: the documentation of a framework, a
design document, old agent transcripts, a mailbox. This page helps you choose the way in, and
explains crawling a website in full.

| You have                                          | Use                                        | Who can read it afterwards                            | Found with                                  |
| ------------------------------------------------- | ------------------------------------------ | ----------------------------------------------------- | ------------------------------------------- |
| A website with documentation                      | [`sibyl crawl`](#crawl-a-website)          | Everyone in the organization                          | The web app's **search** page, MCP `search` |
| One document, web page or text                    | [`sibyl docs add`](../cli/sources.md#docs) | Everyone in the organization                          | `sibyl context`                             |
| A folder of Markdown files on the server          | [A local folder](#local-folders)           | Everyone in the organization                          | `sibyl context`                             |
| Claude Code or Codex transcripts and memory files | [`sibyl ingest`](../cli/ingest.md)         | You, unless you choose a project                      | `sibyl context`                             |
| A mailbox: an mbox file, a Maildir folder or IMAP | [The web app](#import-mail)                | You, unless you choose a [scope](./sharing-memory.md) | `sibyl context`                             |

## Crawl a Website

Adding a site and crawling it are two steps:

```bash
sibyl crawl add "https://react.dev/reference/react" --name "React Reference"   # prints the source ID
sibyl crawl ingest <source-id>
sibyl crawl status <source-id>
```

You need the owner, admin or member role in the organization. In the web app, open **sources** and
click **add a source**. An MCP client starts a crawl with
`manage("crawl", data={"url": "...", "depth": 2})`.

![The sources page, with a row for each site and how much of it was read](/screenshots/web-sources.png)

::: warning Check that you may crawl the site

Sibyl does not read the crawl rules in a site's `robots.txt`, and each extra level of depth can
multiply the number of pages. Start with a small `--max-pages`.

:::

### Choose What to Crawl

| Option on `crawl ingest` | Default         | Meaning                                                                                       |
| ------------------------ | --------------- | --------------------------------------------------------------------------------------------- |
| `--max-pages`            | 50              | Stop after this many pages, at most 500                                                       |
| `--depth`                | From the source | How many links to follow from the start page, 1 to 5. With 1, only the pages that it links to |
| `--no-embed`             | off             | Skip embeddings, so that only exact words find these pages                                    |

To crawl only part of a site, name the paths when you add it. A page is crawled when its path
matches any pattern:

```bash
sibyl crawl add "https://nextjs.org/docs" --name "Next.js Docs" --include "/docs/*"
```

`crawl add` has a `--depth` option too, 2 unless you say otherwise. The source keeps it, and every
crawl uses it unless you give `crawl ingest` another one.

### What Happens During a Crawl

1. Sibyl looks for a page list, such as `llms.txt` or `llms-full.txt`. If the site has a usable one,
   Sibyl reads that and the pages it links to, and `--depth` does not apply. Each part of
   `llms-full.txt` counts as a page. Your patterns decide about the list by its own address, such as
   `/llms-full.txt`, and about every page in it.
2. Otherwise, or when your patterns leave nothing of the list, it follows links from the start page,
   within the same site. It loads pages in a headless browser, so pages built with JavaScript work.
3. It cuts each page into parts, and embeds each part with your
   [embedding provider](../deployment/environment.md#embeddings).

Pages behind a login and addresses on `localhost` cannot be crawled.

### Search the Pages

Use the **search** page of the web app, or the MCP `search` tool:

```python
search("useState dependency array", source_name="React Reference", all_projects=True)
```

`sibyl context` does not search crawled pages, because they belong to no project. For the same
reason, an MCP `search` with a `project` leaves them out, unless you name the source or add
`types=["document"]`. To read a page in the terminal, run `sibyl crawl documents list`, then
`sibyl crawl documents show <document-id>`.

### Update or Delete a Site

Crawling a source again adds the pages that are new. It **skips every page that is already stored**,
even if the page has changed. To pick up changes, delete the source and start over:

```bash
sibyl crawl delete <source-id>
sibyl crawl add "https://react.dev/reference/react" --name "React Reference"
sibyl crawl ingest <new-source-id>
```

::: danger `sibyl crawl delete` does not ask first

It removes the source with all its pages, and there is no undo. For a
[local folder](#local-folders), it leaves the `guide` entities behind. Find them with
`sibyl entity list --type guide`, and delete them one by one.

:::

## Graph Linking

Graph linking connects crawled pages to what is already in your
[knowledge graph](./knowledge-graph.md). A language model on the server finds what each page talks
about. Your pattern "OAuth token refresh" then gets a `DOCUMENTED_IN` link to the page that covers
it, and `sibyl context` can follow that link.

```bash
sibyl crawl link-graph <source-id> --dry-run       # how much is waiting
sibyl crawl link-graph <source-id>                 # link one source, or "all"
```

A crawl does this for its own pages when it ends. Run the command after you change the model, or to
continue: it handles up to 10 batches per run. Repeat it while the number of remaining parts goes
down. A text that names nothing always counts as remaining.

Only entities that exist get linked. `--create-new` also creates entities for what the graph does
not know yet.

## Local Folders

The server can read a folder of Markdown files from **its own** disk, for example a
[team knowledge repository](./knowledge-repository.md). It creates one `guide` for each `.md` and
`.template` file, and everyone in the organization can read it.

1. Put the folder inside the server's import folder. The setting `SIBYL_SOURCE_IMPORT_DIR` names it,
   `./source-imports` by default. Symbolic links are refused.
2. In the web app, open **sources**, click **add a source**, and choose the **a folder** tab.
3. Enter the path on the server, and choose **read it**.

## Import Mail

In the web app, open **memory**, then **activity**, and choose **import a mailbox or archive**. Each
message becomes one memory that keeps its text and says where it came from.

- **An mbox file or a Maildir folder** has to be on the server's disk first, inside the import
  folder that `SIBYL_SOURCE_IMPORT_DIR` names.
- **An IMAP mailbox** has an address such as `imaps://ada@imap.example.com/INBOX`. TLS is required.
  The password never goes in the form. Set it on the server, in an environment variable named after
  the host, port and user: here `SIBYL_SOURCE_IMPORT_IMAP_IMAP_EXAMPLE_COM_993_ADA_PASSWORD`.

## How Imports Run {#source-import}

Mail, documents and transcripts are imported in the background. Progress is saved after every batch,
so a large import can stop and go on without storing anything twice. Follow it on the import's page
in the [web app](./web-app.md).

An import writes in the name of the person who started it, so it needs the same access as saving a
memory:

- the member, admin or owner role in the organization
- for an import into a project, the contributor role there
- with an API key, a key that can write and that covers the place it writes to

Sibyl checks this again before every batch. The import stops with the status `failed` and the reason
when the person leaves the organization or loses the role, when the person is a bot whose sponsor
left, or when the API key is revoked or expires. Finished batches are kept.

## When Something Does Not Work

**The crawl found nothing.** `sibyl crawl status <source-id>` shows the state. Check these:

- `crawl add` alone does not crawl. Run `crawl ingest`.
- The patterns are compared with the path, such as `/docs/*`, and a page has to match one.
- The site may need a login, or block automated visitors.

The server's administrator sees the errors from the crawl with `sibyl logs tail -l error`.

**The crawl does not end.** Choose **stop** beside it on the **sources** page. If the state is wrong
after the server was restarted, **count pages again**, under **more**, works it out again from the
stored pages.

**Search does not find a page.** See whether it was stored, with
`sibyl crawl documents list --source <source-id>`. Then search in the web app, not with
`sibyl context`. After a change of the embedding model, only exact words find crawled pages until
[they are embedded again](../deployment/environment.md#changing-the-embedding-model).
