---
title: Agent Memories
description: Import what Claude Code and Codex already remember
---

# Agent Memories

Claude Code and Codex keep their own memory files on your machine. `sibyl ingest memories` copies
them into Sibyl, where every agent you use can find them.

```bash
sibyl ingest memories --dry-run           # what would be imported
sibyl ingest memories                     # shows the same summary, then asks
sibyl ingest memories --keep-synced       # and keeps importing from now on
```

The CLI reads the files and sends their text, so this works with any server. Only you can see the
imported memories, unless you pass `--share`. With `--yes` or `--json`, or in a script, it writes
without asking.

## What it reads

| Agent       | Files                                      | What they become                                                                                                  |
| ----------- | ------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| Claude Code | `~/.claude/projects/*/memory/*.md`         | By the `type` in the file: `feedback` → rule, `reference` → artifact, `user` → private note, anything else → note |
| Codex       | `~/.codex/memories/rollout_summaries/*.md` | One session memory per session, tied to the repository it ran in                                                  |
| Codex       | `~/.codex/memories/memory_summary.md`      | Your Codex profile, as a private note                                                                             |

It also reads `~/.codex/memories_v2`, where newer versions of Codex keep the same files, and takes
the newer copy of each session. It skips index files, symlinks, empty files and files over 256 KiB.

## Where memories go

They go to the server in use, or to the one you name with `sibyl -C <context> ingest memories`. The
repository each memory came from decides the rest:

- **Linked to a [project](./projects.md#link-a-directory):** the memory is attached to that project.
  `--share` also lets everyone in the project read it.
- **Pinned to another [context](./setup.md#contexts):** the memory is not imported here. The summary
  prints the command that imports it there.
- **About you** (Claude Code `user` memories and the Codex profile): never attached to a project,
  and always private.
- **From a repository the CLI cannot identify:** the memory is imported here, private and without a
  project.

`--share` counts when a memory is first attached to a project, so it also shares one you imported
before you linked its repository. Once shared, a memory follows its file only when you import with
`--share` again. To share a private one later, see [Who Can Read It](../guide/sharing-memory.md).

## Running it again

A second run sends only what differs. A changed file updates its memory, and the earlier text stays
in the revision history. A repository you link to a project takes its memories along.

A memory you hid, deleted, or marked wrong or stale in Sibyl is left alone, even when its file
changes. `restore` it with [`sibyl correct`](./memory.md#correct), and the import follows the file
again. To fix the text, edit the file: the next import undoes a `revise`.

A Claude Code file is recognized by its path, and a Codex session by its ID. If you keep a
repository at the same path on two machines, both share one memory for each file.

The command exits 1 if anything failed. Run it again to retry.

## Keeping it in sync

With `--keep-synced`, each new Claude Code session imports new and changed files from both agents in
the background. It needs a named context and the hook that [`sibyl setup`](./setup.md) installs.
`--no-keep-synced` turns it off.

You agree to one server, organization and account. If the context later leads anywhere else, the
sync stops until you run `--keep-synced` again.

If you use Codex without Claude Code, call the sync from a Codex `SessionStart` hook in
`~/.codex/hooks.json`. Codex waits for a hook to finish, so keep the `&` at the end:

```bash
sibyl ingest memories --sync >/dev/null 2>&1 &
```

## Whole transcripts

`sibyl ingest claude-code <path>` and `sibyl ingest codex <path>` import session transcripts, one
`.jsonl` file or a folder of them. Each turn becomes a raw memory that only you can read.

```bash
sibyl ingest claude-code /srv/sibyl/source-imports/claude --drain
```

::: warning A path is read by the server

These two send the path, not the contents. The server opens it on its own disk, and only inside the
folder that its `SIBYL_SOURCE_IMPORT_DIR` setting names. Copy the transcripts there first. The CLI
also looks for the path, so run it where the folder has the same path as on the server.

:::

Without `--drain` the command queues the import and returns. `--source-identity` gives an export a
fixed name, so that importing it from another path does not store it twice, as long as the files in
it keep their names.
