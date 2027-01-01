---
title: Outside Sources
description: Bring documents, folders, transcripts and mail into Sibyl
---

# Outside Sources

Sibyl can hold material from elsewhere next to your memories: a design document, a folder of
runbooks, old agent transcripts, a mailbox. This page helps you choose the way in, and explains
folders and mail in full.

| You have                                          | Use                                        | Who can read it afterwards                            |
| ------------------------------------------------- | ------------------------------------------ | ----------------------------------------------------- |
| One document, web page or text                    | [`sibyl docs add`](../cli/sources.md#docs) | Everyone in the organization                          |
| A folder of Markdown files on the server          | [A local folder](#local-folders)           | Everyone in the organization                          |
| Claude Code or Codex transcripts and memory files | [`sibyl ingest`](../cli/ingest.md)         | You, unless you choose a project                      |
| A mailbox: an mbox file, a Maildir folder or IMAP | [The web app](#import-mail)                | You, unless you choose a [scope](./sharing-memory.md) |

[`sibyl context`](../cli/memory.md#context) finds all of it.

## Local Folders

The server can read a folder of Markdown files from **its own** disk, for example a
[team knowledge repository](./knowledge-repository.md). It reads every `.md` and `.template` file in
it, and creates one `guide` for each. Everyone in the organization can read them.

You need the owner, admin or member role in the organization.

1. Put the folder inside the server's import folder. The setting `SIBYL_SOURCE_IMPORT_DIR` names it,
   `./source-imports` by default. Symbolic links are refused.
2. In the web app, open **sources**, and click **add a source**.
3. Enter the path on the server, and choose **read it**.

![The sources page, with a row for each source and how much of it was read](/screenshots/web-sources.png)

Sibyl cuts each file into parts, and embeds each part with your
[embedding provider](../deployment/environment.md#embeddings). Besides `sibyl context`, the
**search** page of the web app and the MCP `search` tool find these parts:

```python
search("rollback after a failed migration", source_name="Runbooks", all_projects=True)
```

The parts belong to no project, so an MCP `search` with a `project` leaves them out, unless you name
the source or add `types=["document"]`.

### Read or Delete a Folder From the Terminal

```bash
sibyl sources list
sibyl sources status <source-id>
sibyl sources read <source-id>
sibyl sources documents list --source <source-id>
sibyl sources documents show <document-id>
```

If a folder takes the server more than about an hour, reading stops, and the source says so. Read it
again, and it goes on with the files that are missing.

To leave files out, add the folder through the [API](../api/index.md) with `exclude_patterns`, and
start with `sibyl sources read`. With `include_patterns` it reads only the files that match. Both
are lists of regular expressions for the path of a file:

```bash
curl -X POST https://sibyl.example.com/api/sources \
  -H "Authorization: Bearer $SIBYL_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "Runbooks", "url": "/srv/import/runbooks", "exclude_patterns": ["/drafts/"]}'
```

`sibyl sources read` adds the files that are new. It **skips every file that is already stored**,
even if the file has changed. To pick up changes, delete the source and add it again in the web app.
With `--no-embed`, only exact words find the new files.

::: danger `sibyl sources delete` does not ask first

It removes the source with all its documents and their `guide` entities, and there is no undo.

:::

## Graph Linking

Graph linking connects the documents of your sources to what is already in your
[knowledge graph](./knowledge-graph.md). A language model on the server finds what each document
talks about. Your pattern "OAuth token refresh" then gets a `DOCUMENTED_IN` link to the document
that covers it, and `sibyl context` can follow that link.

```bash
sibyl sources link-graph <source-id> --dry-run       # how much is waiting
sibyl sources link-graph <source-id>                 # link one source, or "all"
```

The server does this for every file as it reads it. Run the command after you change the model, or
to continue: it handles up to 10 batches per run. Repeat it while the number of remaining parts goes
down. A text that names nothing always counts as remaining.

Only entities that exist get linked. `--create-new` also creates entities for what the graph does
not know yet.

## Websites From Earlier Versions {#websites}

Up to version 1.11, Sibyl could crawl a whole website. It no longer does. For one page, give its
address to [`sibyl docs add`](../cli/sources.md#docs).

What was crawled stays. The pages are listed on the **sources** page, you can read, link and delete
them like the files of a folder, and they are part of every [backup](../admin/backup-restore.md).
The web app's **search** page and the MCP `search` tool find them, but `sibyl context` does not.
They can't be read again from the site, so they keep the text of the last crawl.

A crawl that was waiting or running during the upgrade ends. The source then says so, and keeps the
pages that were stored.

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

**Sibyl found no files in the folder.** The path is a path on the server, not on your machine, and
the folder has to be inside the import folder that `SIBYL_SOURCE_IMPORT_DIR` names. The server's
administrator sees the reason with `sibyl logs tail -l error`.

**The server does not stop reading.** Choose **stop** beside the source on the **sources** page. If
the state is wrong after the server was restarted, **count files again**, under **more**, works it
out again from the stored files.

**Search does not find a file.** See whether it was stored, with
`sibyl sources documents list --source <source-id>`. After a change of the embedding model, only
exact words find its parts until
[they are embedded again](../deployment/environment.md#changing-the-embedding-model).
