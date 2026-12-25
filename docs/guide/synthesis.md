---
title: Synthesis
description: Collect what Sibyl remembers about a subject into one document with sources
---

# Synthesis

Synthesis collects what Sibyl knows about a subject into one document, with a source for every
entry. Use it as the raw material for release notes, a handover, an audit or a guide.

```bash
sibyl synthesis draft "How checkout handles failed payments" --outline
```

No language model writes the text. For each section, Sibyl looks up the memories that fit, and lists
each one with a short preview and its ID. To turn that into finished prose, give the document to
your agent as source material.

## 1. Look at the Outline

`--outline` lists the sections, and how many sources Sibyl has for each. Where there are few or
none, save more memories about it first, or change the goal.

The kind of document sets the sections. You can also name them yourself:

```bash
sibyl synthesis draft "Version 2.4" --type release_notes --outline

sibyl synthesis draft "Payments service handover" --outline \
  --audience "new engineers" \
  --section "How it works::Main components|Known problems::Bugs and workarounds"
```

## 2. Build the Document

Leave out `--outline`, and write the result to a file:

```bash
sibyl synthesis draft "How checkout handles failed payments" > failed-payments.md
```

It uses the project this directory is linked to. Only memories that **you** can read go in, so look
through the document before you send it to somebody else: it can contain your private ones. Hidden
and corrected memories are left out, and a redacted one appears without its text.

## 3. Read the Gaps

Gaps are listed at the end of the document, and in the terminal as well. A gap means one of these:

- a section has no source
- a source you named was not found
- a source has no date
- a source contains a claim that nobody has confirmed or refuted

In a script, `--strict` makes the command exit with code 1 when there is a gap. A document without
gaps has dated sources in every section. The sources can still be wrong, out of date or incomplete,
so read it before you rely on it.

## 4. Save or Share It

```bash
sibyl synthesis draft "How checkout handles failed payments" --save --tags checkout
```

`--save` stores it as an `artifact`, private unless you choose another [scope](./sharing-memory.md).
Everybody who can read that scope can read what the document quotes, also from your private
memories. A document with gaps is saved too, together with its gaps. One without any source, or with
a redacted memory in it, is not saved.

A saved document is never a source for the next one, so summaries do not pile up on summaries. To
use one anyway, name it with `--from`.

To give somebody a page with a link instead, use [`sibyl publish`](../cli/documents.md#publish).

## From the Web App or an Agent

In the [web app](./web-app.md), open **memory**, then **activity**, and choose **write a document**.
Say what you want and choose **plan it**, change the outline if you like, and then **write it**.
**keep it in memory** saves the result.

Over MCP, use `synthesis_plan` for the outline, `synthesis_draft` for the document, and
`synthesis_verify` for the gaps. See the [tool reference](../api/mcp-synthesis.md).

All options of the command are in [Documents](../cli/documents.md#synthesis).
