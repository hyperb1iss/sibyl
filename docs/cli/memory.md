---
title: Memory
description: Find, save, read and correct memories from the command line
---

# Memory

Look something up, read it in full, save what you learned, and fix what is wrong.

```bash
sibyl context "fix the auth token refresh bug" --intent debug
sibyl show decision_4594f4330e39
sibyl remember "Token refresh fails after a cache flush" "The key type changes..." --kind error_pattern
sibyl correct decision_4594f4330e39 --action stale --reason "Replaced in 1.6"
```

## Find: `sibyl context` {#context}

`sibyl context "<goal>"` searches one project's memories, decisions, tasks and documents. It prints
a short preview of each result: its ID, kind, title, first words and, when known, its date. The
whole answer stays near 800 tokens.

| Add                      | To get                                                                                                                                   |
| ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `--intent debug`         | Results ranked for that kind of work: `build` (default), `plan`, `review`, `debug`, `decide`, `research`, `ideate`, `learn` or `general` |
| `--limit 5 --budget 400` | A shorter answer                                                                                                                         |
| `--full`                 | The whole text as Markdown, with linked memories. Add `--budget 1500` to paste it into another agent's prompt                            |
| `--json`                 | The same as JSON                                                                                                                         |
| `--raw`                  | A search of the original text, as it was captured or imported                                                                            |
| `--diary --agent <name>` | One agent's private diary                                                                                                                |

A preview does not count as using a memory. `--full` and `--json` do.

### Which project it reads {#project-scope}

1. The project in `--project`.
2. The project this directory is [linked to](./projects.md#link-a-directory).
3. The default project of the [context](./setup.md#contexts) in use, or else of the config file. A
   notice says so, because nothing in the directory chose it.

With none of these, the command reads nothing and exits 1. Pass `--all` to read every project you
can access.

## Read: `sibyl show` {#show}

`sibyl show <id>` prints anything that has an ID: a memory, task, project, epic, document or raw
capture. The first few characters are enough when only one record matches. It prints the status,
project, scope and tags, then the full text, then the records linked to it. `--json` prints it as
JSON.

To follow the links further:

```bash
sibyl explore related <id>          # what it is linked to, and how
sibyl entity history <id>           # its links on an earlier date
sibyl entity list --type decision   # everything of one kind
```

## Save: `sibyl remember` {#remember}

`sibyl remember "<title>" "<body>"` saves one memory. Leave the body out to read it from stdin, or
use `--content-file`.

[Capturing Knowledge](../guide/capturing-knowledge.md) shows how to write one that is found again.

**What it is.** `--kind` takes the kinds in the help text, and every other
[entity type](../guide/knowledge-graph.md#entity-types). `gotcha` is stored as `error_pattern`, and
`learning`, `insight` and `discovery` as `episode`.

**Who can read it.** Without `--scope`, the project's default decides. That is private, unless the
project's owner or a maintainer [changed it](./projects.md#default-scope). The output says which
scope was used. Name one to decide yourself: `--scope private` or `--scope project`. For a team, use
`--scope team --scope-key <team-uuid>`; `sibyl team list` shows the UUID. See
[Who Can Read It](../guide/sharing-memory.md).

**What it changes.** `--related-to` takes the whole IDs of tasks, memories or other records. A
prefix says what this memory does to that one: `supersedes:`, `contradicts:`, `requires:`,
`supports:` or `decides:`. A superseded memory leaves the recall of everyone who can read the new
one, and nobody else's. You need the right to correct it: you saved it, or you are a maintainer of
its project.

```bash
sibyl remember "Tokens live 30 days" "Raised from 14 after the support review." \
  --kind decision --related-to supersedes:decision_4594f4330e39
```

**How to find it again.** `--key` adds an exact string the memory should answer to, such as an error
message or a config flag. Repeat it for more, up to 16.

**Something true only for now.** `--expires 2h` retires the memory by itself, after at most 30 days.
Use it for a live incident, never for lasting knowledge. End it early with
`sibyl correct <id> --action stale --reason resolved`. It cannot be combined with `--key` or
`--related-to`. An agent can also give a normal entry an end, and saving its title again leaves that
as it is. `--expires never` keeps such an entry for good.

**Text for later.** `--raw` stores the words without adding them to the graph.
`--diary --agent <name>` files them in one agent's private diary.

Saving works offline. The CLI keeps the text and sends it when the server is back, but `--key` and
`--related-to` are not applied then. See [Pending Writes](./pending-writes.md).

## Split notes: `sibyl reflect` {#reflect}

`sibyl reflect` reads rough notes from stdin or its argument and splits them into separate memories:
decisions, plans, ideas, claims, procedures and tasks. It matches wording such as "decided" or "we
will", without calling a model. It only prints them. `--persist` saves them with the original notes,
and `--persist --review` puts them in the review queue instead.

```bash
sibyl reflect --persist < session-notes.md
```

## Say what helped: `sibyl cite` {#cite}

`sibyl cite <id>` records that a memory shaped your result, and Sibyl ranks it higher later. Add
`--misled` when it led you to a wrong one. Leave out memories that were only irrelevant.

## Fix: `sibyl correct` {#correct}

With only an ID, `sibyl correct` prints the memory's revisions, corrections and what it came from.
Add `--action` and `--reason` to change it:

| Action           | When                                                                       |
| ---------------- | -------------------------------------------------------------------------- |
| `wrong`          | It was never true                                                          |
| `stale`          | It was true and no longer is                                               |
| `superseded`     | A newer memory for the same readers replaces it. Name it: `--replacement`  |
| `duplicate`      | Another memory says the same. Name the one to keep with `--duplicate-of`   |
| `revise`         | The text needs fixing. Give the new text with `--content`, a file or stdin |
| `hide`           | It is noise in recall                                                      |
| `mark_sensitive` | It should stay out of recall because of what it contains                   |
| `redact`         | The text should be hidden                                                  |
| `delete`         | It should leave recall, and its text should be hidden                      |
| `restore`        | It belongs in recall after all. This does not undo a `revise`              |

After a `revise`, people find the memory by its new text and under the same ID. The names and facts
that Sibyl drew from the old text leave with it, and new ones are drawn from the new text. Some
entries stay hidden, and `sibyl correct` tells you when there are any, also with `--preview`:

- **The memory's own entry, if it has a text or readers of its own.** Somebody edited it who may not
  correct the memory, or edited it on version 1.8.0 or earlier, or moved it. It stays as it is,
  because that text is nowhere else. To show the new one to the readers of the memory, share the
  memory with the scope that it has. `sibyl correct` prints the complete command, which you can run
  in any directory.
- **Copies that were promoted or shared.** Sharing the memory again publishes the new text, so you
  decide who can read it, and fill in the scope and the key yourself.
- **All of them, if the new text is longer than 50,000 characters.** Revise the memory to a shorter
  one.

```bash
sibyl admin memory share <id> --scope project --scope-key <project-id> --apply
sibyl admin memory share <id> --scope team --scope-key <team-uuid> --apply
sibyl admin memory share <id> --scope private --apply
```

Always name the key. Without it, `--scope project` means the project that your directory is linked
to, and its members would get the text.

If `sibyl correct` says that a correction was partially applied, the memory changed, and the server
finishes the rest by itself, usually within a minute. You don't have to run it again. An entry that
you may not change stays as it is.

`redact` and `delete` ask first. Pass `--yes` with `--json` or without a terminal.

::: warning The server keeps the text

`redact` and `delete` hide the text from recall and from `sibyl show`, and `restore` brings it back.
Whoever saved the memory with the CLI has a private copy, which they can delete in the web app under
[captures](../guide/web-app.md#correct-a-memory). The organization's owner can still read the text
with `sibyl debug query`.

If a memory holds a password or a key, `redact` or `delete` it, and the private copy as well. A
`revise` or an edit isn't enough, because the old text stays in the memory's history, which
`sibyl correct <id>` prints. Change the password or key either way.

:::

You can correct memories you captured. For someone else's memory in a project, you need to be a
maintainer of the project. A memory distilled from others names its sources, and those are the ones
to correct.

## Review and audit

Any member can use `drain`, `promote` and `share` for the projects and teams they may write to. The
rest are for organization owners and admins. Each command that changes something previews first and
needs `--apply`.

```bash
sibyl admin memory review drain              # what a review would do
sibyl admin memory review drain --apply
sibyl admin memory promote <id> --scope project --apply
sibyl admin memory share <id> <id> --scope team --scope-key <team-uuid> --apply
sibyl admin memory review dream              # queue the job that tidies memory
sibyl admin memory review status             # what past runs decided
sibyl admin memory audit --policy denied     # who read, wrote or was refused what
```

- **Promote** moves one candidate into the graph at a scope. **Share** does it for memories you
  already have, for a project or a team.
- The nightly job also works through the review queue, so an empty queue is normal.
- The audit filters search the most recent events only, 100 to 500 depending on `--limit`.
- `sibyl admin memory space preview-agent <agent-id> --space <space-id>` lists what an agent could
  recall from a [memory space](../api/rest-memory.md#memory-space-administration), before you grant
  it.
