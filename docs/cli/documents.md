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

For each section, the command recalls the memories that fit it and lists each one with a short
preview and its ID. No model writes the text. If you want prose, give the result to an agent as its
source material.

It reads the project this directory is linked to, or `--project <id>`. `--all` reads every project
you can access. `--outline` prints only the sections and how many sources each has. `--save` also
stores the result as a memory; `--scope project` needs a linked project or `--project`.

Gaps are listed at the end of the document and on stderr. A gap is a section without a source, a
source without a date, or a source that carries an unresolved claim. With `--strict`, a gap makes
the command exit with code 1.

`--type` picks the default sections: `documentation`, `report`, `briefing`, `roadmap`,
`release_notes`, `audit_packet`, `handbook` or `custom`. To choose your own, pass
`--section "Title::Prompt::source-id,source-id"` and separate sections with `|`. `--from` names
memories or tasks to start from, though a section can still leave one out. A source ID in
`--section` is either used or listed as a gap.

Earlier synthesis documents are never sources, unless you name one with `--from`.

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
shows only what changed. It includes your own private memories of the project, so look through it
before you commit it. Files you add under other names stay. The command refuses to write into a
folder that has files but no `manifest.json`, unless you pass `--force`.

Every file starts with front matter that follows version 0.1 of the Open Knowledge Format. The files
cannot be imported back. To move or back up a whole graph, use `sibyld migrate export` on the
server.

## A page with a link: `sibyl publish` {#publish}

```bash
sibyl publish report.md --title "Release report"
sibyl artifact view <artifact-id> <revision>
```

`sibyl publish` takes Markdown or plain text from a file or stdin. The page is private to you,
unless you add `--visibility org`. `sibyl artifact visibility` changes that later.

To add a new version, pass `--artifact-id` with the `--expected-revision` you last saw. Each version
has its own address and its own visibility, so send out the new link.
