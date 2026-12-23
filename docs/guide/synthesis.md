---
title: Source-Grounded Synthesis
description: Build cited documents from your own remembered memory
---

# Source-Grounded Synthesis

Synthesis collects what Sibyl remembers about a subject into one document, with a source for every
line. Use it as the starting point for release notes, a handover, an audit packet, or a guide.

No language model writes the text. For each section, Sibyl recalls the memories that fit and lists
them with a short preview and an ID. The result is a well-sourced collection of notes. To turn it
into finished prose, hand it to your agent as source material.

## Start With the Outline

See whether Sibyl knows enough about the subject before you build the document:

```bash
sibyl synthesis draft "How our auth system handles token refresh" --outline
```

It lists the sections and how many sources each one has. If a section has few or none, save more
memories about it, or change the goal.

You can choose the kind of document, which sets its default sections, or name the sections yourself:

```bash
sibyl synthesis draft "Version 2.4" --type release_notes

sibyl synthesis draft "Payments service handover" \
  --audience "new engineers" \
  --section "How it works::Main components|Known problems::Bugs and workarounds"
```

The kinds are `documentation` (the default), `report`, `briefing`, `roadmap`, `release_notes`,
`audit_packet`, `handbook`, and `custom`.

## Build the Document

```bash
sibyl synthesis draft "How our auth system handles token refresh" > token-refresh.md
```

The document uses the memories of the project this directory is linked to, or of `--project`. With
`--all` it uses every project you can read. `--seed` searches with other words than the goal, and
`--from` names memories or tasks to start from.

Sibyl only uses memories you can read. It leaves out hidden and corrected ones, and lists a redacted
one without its text.

## Read the Gaps

The command lists the gaps it finds at the end of the document and on stderr. A gap means:

- a section has no source
- a source you named was not found
- a source has no date
- a source contains a claim that is still unresolved

Add `--strict` in a script, and the command exits with code 1 when there are any. No gaps means that
every section has dated sources. It does not mean that the sources are right, up to date, or
complete, so read the document before you rely on it.

## Save It

Save a document that is worth finding again:

```bash
sibyl synthesis draft "Auth token refresh design" --save --tags auth,design
```

It is stored as an `artifact`, private unless you choose another
[scope](../users/sharing-memory.md). A document with gaps is saved too, and records them. One that
has no sources at all, or that lists a redacted memory, is not saved.

Later synthesis does not use saved documents as sources, so a document never builds on its own
summaries. To include one anyway, name it with `--from`.

## From an Agent

Over MCP the same steps are three tools: `synthesis_plan` for the outline, `synthesis_draft` for the
document, with `remember=True` to save it, and `synthesis_verify` for the gaps. See the
[tool reference](../api/mcp-synthesis.md).

## Synthesis in the Web UI

Open **memory**, then **activity**, and choose **write a document**. Say what you want written,
click **plan it**, change the sections, and have it written. To save the result, use **keep it in
memory** below it.

## Next Steps

- [Capturing Knowledge](./capturing-knowledge.md): better memories make better documents
- [Memory Workspace](./memory-workspace.md): the web pages for memory
- [`sibyl synthesis draft`](../cli/documents.md#synthesis): choosing sections and sources
