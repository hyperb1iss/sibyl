---
title: Documents
description: Build, export and publish documents from what Sibyl remembers
---

# Documents

Three commands turn memory into something you can hand to somebody else.

| Command                 | What you get                                                    |
| ----------------------- | --------------------------------------------------------------- |
| `sibyl synthesis draft` | One document about a goal, with a source for every line         |
| `sibyl export memory`   | A folder of Markdown files an agent can search without a server |
| `sibyl publish`         | A page on the Sibyl server with a link you can share            |

## A cited document: `sibyl synthesis draft` {#synthesis}

```bash
sibyl synthesis draft "How Sibyl isolates organizations" --outline
sibyl synthesis draft "How Sibyl isolates organizations" --type report > isolation.md
sibyl synthesis draft "How Sibyl isolates organizations" --save --scope project
```

No model writes the text: each section lists the memories that fit it, with a short preview and an
ID. [Synthesis](../guide/synthesis.md) shows how to go from a goal to a finished document, and what
a gap means.

- **What it reads.** The project this directory is linked to, or `--project <id>`. `--all` reads
  every project you can access. Without any of these, it refuses.
- **`--outline`** prints only the sections and how many sources each has. It cannot be combined with
  `--save` or `--strict`.
- **`--type`** picks the default sections: `documentation`, `report`, `briefing`, `roadmap`,
  `release_notes`, `audit_packet`, `handbook` or `custom`.
- **`--section "Title::Prompt::source-id,source-id"`** sets your own sections. Separate them with
  `|`. A source named here is either used or listed as a gap.
- **`--from`** lets the search use a document you saved before, which it otherwise skips. It takes
  the ID that `--save` prints.
- **`--save`** also stores the result, private unless you add `--scope`. `--scope project` needs a
  linked project or `--project`. Everybody in the project can then read what the document quotes,
  also from your private memories.
- **`--strict`** exits with code 1 when there is a gap.

## Files for agents: `sibyl export memory` {#export}

```bash
sibyl export memory                       # writes .sibyl/memory/
sibyl export memory --project <id> --output ./notes
```

Agents read and search the folder like any other file in the repository, without a login or a
connection. Start with `README.md` and `handbook.md`. Search `index.md`, `recent.md` and `tasks.md`
to find a memory, then open its file in `notes/`.

The files are a copy, and the next export overwrites them. Change the memory in Sibyl instead.
Exporting an unchanged project writes the same bytes, so you can keep the folder in git and a diff
shows only what changed.

**Your own private memories of the project are included**, so look through the folder before you
commit or share it. The command says how many there are, and each one's file in `notes/` has
`sibyl_memory_scope: "private"` in its front matter. `index.md`, `recent.md` and `handbook.md` can
quote them as well.

Files you add under other names stay. The command refuses to write into a folder that has files but
no `manifest.json`, unless you pass `--force`.

Every file starts with front matter that follows version 0.1 of the Open Knowledge Format. The files
cannot be imported back. To move or back up a whole graph, use `sibyld migrate export` on the
server.

## A page with a link: `sibyl publish` {#publish}

```bash
sibyl publish report.md --title "Release report"
sibyl artifact view <artifact-id> <revision>
```

`sibyl publish` takes Markdown or plain text from a file or stdin, and prints the link. The page is
private to you, unless you add `--visibility org`. Then everyone in the organization who has the
link can read it. `sibyl artifact visibility` changes that later.

To add a new version, pass `--artifact-id` with the `--expected-revision` you last saw. Each version
has its own address and its own visibility, so send out the new link.

In the browser, a reader gets the formatted page and its plain text, and two more views when they
apply:

- **Data**, when the page has a table. Rows can be filtered and sorted, and a column of numbers is
  drawn as a chart.
- **Compare**, from the second version on. It shows what changed since the version before, if the
  reader may open that one too.

::: warning Making a page private does not recall copies

It stops people from opening the page from then on. Whoever saved or copied the text still has it.

:::

Publishing, reading and changing a page need a login, or an API key without project or memory-space
limits. A key that is limited to projects or memory spaces gets
`Accessing artifacts needs a session or an unrestricted API key.`
