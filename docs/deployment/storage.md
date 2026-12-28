---
title: How Sibyl Stores Data
description: One SurrealDB database, three ways to connect to it, and why
---

# How Sibyl Stores Data

A Sibyl server needs one database, SurrealDB, and keeps everything in it: memories, the knowledge
graph, documents, tasks, and accounts. This page is for whoever runs the server and has to choose
how it connects. `sibyl up`, the Helm chart, and the Ansible role each choose the right mode for
you.

## Choose a Mode

| Mode         | Setting                                | Use it for                                         |
| ------------ | -------------------------------------- | -------------------------------------------------- |
| **Server**   | `SIBYL_SURREAL_URL=ws://host:8000/rpc` | Teams, production, and more than one Sibyl process |
| **Embedded** | `SIBYL_SURREAL_DATA_DIR=<directory>`   | One Sibyl process on one machine, without Docker   |
| **Memory**   | Neither one                            | Tests. Everything is lost when the process stops   |

Set only one of the two: Sibyl does not start with both.
[SurrealDB URL Forms](./environment.md#surrealdb-url-forms) lists every scheme it accepts.

### Server

SurrealDB runs as its own service, and Sibyl connects to it:

```bash
SIBYL_SURREAL_URL=ws://surrealdb:8000/rpc
SIBYL_SURREAL_USERNAME=root
SIBYL_SURREAL_PASSWORD=<password>
```

Run SurrealDB 4.0.1 and pin that version. A store that a 3.x server wrote needs the one-way
[SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md) first.

### Embedded

The database runs inside the Sibyl process and keeps its files in the directory you name.
[`sibyl serve`](../cli/server.md#serve) works this way, with its data in `~/.sibyl/data/surreal`.

- **Only one Sibyl process may use the directory.** The embedded engine does not notice two writes
  that conflict, so Sibyl also limits itself to one connection. A server locks the directory while
  it runs, and so do the commands `sibyld migrate scope-backfill` and `collapse-epics`, and
  `sibyld db backfill-revised-entries` and `rebuild-search`. Whoever comes second is refused. To run
  several processes or serve many people, run SurrealDB as a server.
- **Give it a directory of its own.** Never point it at the files of a SurrealDB server. The
  embedded engine is a different SurrealDB release.
- **In production** it also needs `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER=1`. Without it, startup fails.
- **After Sibyl 1.9.0 or an earlier version, its search indexes are built again, once.** See below.

#### Repair the Search Indexes

Sibyl 1.9.0 and earlier versions damaged the search indexes of an embedded database when they saved
many entries at once. A search misses some entries and can find others that don't match, and saving
or changing an entry can fail with a server error. The entries themselves are all there.

With up to 2,000 entries, counting links, raw memories and document passages, the server builds the
indexes again at its first start after the upgrade. It answers when that is done, after about two
minutes with 2,000 entries. If a service or a container gives up on a slow start, run the server by
hand once.

With more entries, the server starts with the damaged indexes. At every start it logs
`embedded_search_incomplete`, with the number of rows, about how many minutes the repair takes, and
the command for it with the folder of your database. Run that soon, at a time when you can do
without Sibyl for as long. It repairs saving as well as search. For the folder that `sibyl serve`
uses by default:

```bash
sibyl down    # or stop the service that you installed
SIBYL_SURREAL_DATA_DIR=~/.sibyl/data/surreal sibyld db rebuild-search
sibyl serve --background
```

It takes about 3 minutes for 3,000 entries, and 15 minutes and 1 GB of memory for 10,000. On a busy
machine it takes longer. The files grew by about a quarter in a test, so have some disk space free.
It shows how far it is, and you can stop it with Ctrl-C. Search then finds less than before until
you run it again, and it goes on with the rest.

A `sibyld` command that changes many entries, such as `sibyld migrate scope-backfill --apply`, could
stop halfway at a damaged index. So it refuses to write until the database is repaired. This is the
order for an upgrade from 1.9.0 or earlier, whatever the size of the database:

1. Run `sibyl down`, and copy the folder of the database.
2. Upgrade `sibyld`, and run `sibyld db rebuild-search` as above.
3. From 1.7.2 or earlier, [apply the scopes](../guide/sharing-memory.md#old-memories-upgrade).
4. Start the server.

When the server restarted, those versions could also lose a part of an edit. A task could show its
new description while search still found the old text, and a backup could fail with
`archive source revision does not match retained ledger`. The first start after the upgrade puts
this right, whatever the size of the database. If a damaged index prevents that, the server logs
`embedded_rows_not_finished`, and the command above does it. With hundreds of such entries that
takes about a minute, once, before the server answers. It then gives them new vectors within about
an hour. A task that somebody edited again in the meantime can still have its old text. To replace
that, save its description once more.

### Memory

With neither setting, or with `memory://`, the database lives in memory. Sibyl refuses to start this
way when `SIBYL_ENVIRONMENT=production`.

## What Is Kept Where

| Data                                     | Place                                                          |
| ---------------------------------------- | -------------------------------------------------------------- |
| Each organization's knowledge graph      | A SurrealDB namespace of its own, `org_<id>`, database `graph` |
| Raw memories and documents               | Namespace `sibyl_content`, database `content`, shared by all   |
| Accounts, members, projects, API keys    | Namespace `sibyl_auth`, database `auth`, shared by all         |
| Backup archives                          | A directory or S3 bucket, `SIBYL_BACKUP_DIR` or its S3 setting |
| Model results waiting for the database   | A directory or S3 bucket, `SIBYL_VALIDATION_RECEIPT_DIR` or S3 |
| Keys generated for a server without them | `~/.sibyl/jwt.key` and `~/.sibyl/settings.key` on the server   |

[Multi-Tenancy](../guide/multi-tenancy.md) explains how organizations are kept apart, and
[Back Up and Restore](../admin/backup-restore.md) what to save.

Redis is not on this list. It carries jobs, locks, and live updates when you run more than one API
process or a separate worker, and Sibyl's own Compose files run it without saving anything to disk.
See [Redis or Valkey](./environment.md#redis-valkey-coordination).

## Why SurrealDB

A memory system needs a graph, a vector index, full-text search, account records, and a place for
documents. A separate database for each would mean separate upgrades, backups, and health checks for
everyone who runs Sibyl. SurrealDB does all of these jobs, so there is one database to run and one
to back up, and on a single machine it can run inside Sibyl's own process.

The price:

- **Fewer operating options than Postgres.** Plan backups around Sibyl's own exports and storage
  snapshots. Do not expect the point-in-time recovery, managed hosting, or read replicas you may
  know from Postgres.
- **Fewer tools.** Fewer dashboards and migration tools support it.
- **One server pod.** Sibyl runs against a single SurrealDB server. The replicated TiKV build is not
  tested with it.
