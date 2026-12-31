---
title: Migrate to a Team
description: Copy a project from your own Sibyl to a server you share
---

# Migrate to a Team

`sibyl migrate to-team` copies one project from the Sibyl on your machine to a team server. It
writes as you, the way your other commands do, so you need a login there and the contributor role in
the project. Your local copy does not change.

```bash
# Sign in to the team server, and create the project if it does not exist there
sibyl auth login https://sibyl.example.com --context acme
sibyl -C acme project create --name "Backend API"      # prints <team-id>

# See what would move, then move it
sibyl migrate to-team --target-context acme --project <local-id> --target-project <team-id> --dry-run
sibyl migrate to-team --target-context acme --project <local-id> --target-project <team-id>
```

Without `--target-project`, the command looks on the team server for a project with the same ID, and
then for one with the same name. The name works only while your own server is still the one in use.
Upgrade the team server first; the command checks what it supports and refuses one that is too old.
It also refuses your personal organization, unless you pass `--allow-personal-org`.

## What moves

- The original text of memories shared with the project.
- Tasks with their status, epic, dependencies and learnings, and epics, milestones, decisions,
  procedures, notes and the rest, with the links between them. `--no-graph` leaves these out.

The team server builds topics, passages and extracted facts again by itself. Memories you took out
of recall stay behind, and so does anything scoped to a team or an agent, because those exist only
on your server. The dry run counts them.

Raw memories that are not shared with the project stay behind too, and the dry run does not count
them. The same goes for memories without a project, channels, documentation sources and published
artifacts.

A memory saved with `--expires` ends on the team server at the same time. One that has already ended
stays behind, and so does an item other than a memory that has an end date.

**Your private records stay private** on the team server. `--share-private` shows them to everyone
in the project. Records flagged as holding a credential always arrive private, and those of a team
or an agent stay behind like the rest. An old memory without a scope arrives shared with the
project, whose members can already read it on your server.

A moved item can get a new ID, and its creation time is the time of the migration. The original ID
and times are kept in its metadata.

## Finding your local database

The command reads your local SurrealDB directly, at `ws://localhost:8000/rpc`. It finds the password
of a server started with `sibyl up`, and knows the development server's. For any other, pass
`--source-surreal-user` and set `SIBYL_SOURCE_SURREAL_PASS`.

## Running it again

Run the same command to finish an interrupted migration. Items that already moved are skipped, and
`--limit N` moves a project in batches. The command exits 1 when an item failed.

A later run also carries over new task statuses, unless somebody changed the task on the team
server. Other local edits stay local, so once a project has moved, work on it there.

Progress is kept under `~/.sibyl/migrations`. Keep those files until you are sure you will not undo
the migration. Deleting them can make the next run write everything a second time.

If the command stops with `idempotency_reconciliation_required`, the server cannot say whether it
saved one of the items. Ask its administrator to check that operation.

## Several people, one project

The command saves everything it copies under your account. If other people used your server too,
what they shared with the project arrives as yours. Their private records stay on your server, with
or without `--share-private`, and the dry run counts them.

Let one person move the project. A second run from another account copies what the project shares
once more. The command also needs the login of your server's database, which opens everybody's
records, so don't pass it on. The others can save their private records again on the team server.

To tell whose records are private to you, the command looks for the email you use on the team
server. When no user on your server has it, and there is more than one, the command stops before it
writes anything. Pass `--source-user` with your email or user ID on your own server.

Releases up to 1.7.0 did move other people's private records. If you migrated a shared server with
one of them, run the same command with `--dry-run` again. It names the ones that reached the team
server by their ID there, as long as they still exist on yours.

If a teammate already has an epic or milestone with the same name, your tasks join it. Your
migration updates your own memories that have the same title there, and never replaces a teammate's.
A private memory can't take the title of an entry that others read. The run skips it, goes on, and
names it at the end. Give it another title and run the command again.

## Undo

Add `--undo` to the command you migrated with, and try `--dry-run` first:

```bash
sibyl migrate to-team --target-context acme --project <local-id> --target-project <team-id> --undo --dry-run
sibyl migrate to-team --target-context acme --project <local-id> --target-project <team-id> --undo
```

Undo needs maintainer access to the project. It removes what the migration created and nobody has
touched since. It keeps, and lists, items that somebody edited, items that others now depend on, and
anything those link to. A write that was never confirmed is sent again first, so that undo can
remove it too. Run it while nobody is working in the project.

The original texts are removed the way [`sibyl correct --action delete`](./memory.md#correct) does
it: nobody finds them, but the server keeps a copy.
