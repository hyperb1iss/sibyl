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

- **Only one Sibyl process may use the directory,** and it keeps to one connection. A server locks
  the directory while it runs, and so do the commands `sibyld migrate scope-backfill` and
  `collapse-epics`. Whoever comes second is refused. To run several processes or serve many people,
  run SurrealDB as a server.
- **Give it a directory of its own.** Never point it at the files of a SurrealDB server. The
  database is in the folder `surrealdb-4` of your directory. A question mark can't be in its path.
- **In production** it also needs `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER=1`. Without it, startup fails.
- **To copy it,** stop Sibyl and copy the whole directory. A [backup](../admin/backup-restore.md)
  works while Sibyl runs.
- **After Sibyl 1.10.0 or an earlier version, the server converts the files once.** See below.

#### The First Start After an Upgrade {#first-start}

Sibyl 1.10.0 and earlier versions kept the database in files that later versions don't read. The
first start converts them, and the server answers when that is done. The log says how many rows it
converted and how long that took. In tests, 2,100 rows took less than 10 seconds, and 27,000 rows in
7 GB of files took 46 seconds.

- **It needs the network, this one time.** Sibyl downloads the old engine, a file of about 6 MB,
  from the Python Package Index and checks it. Without a network, the start fails and names the
  file. Download it on another computer, put it into the directory of your database and start Sibyl
  again.
- **It needs free space** for a copy of the old files and 200 MB more.
- **The old files stay.** They are `clog` and `manifest`, beside the new folder `surrealdb-4`. When
  everything works, you can delete these two. In the same tests, 200 MB of old files became 55 MB,
  and 7 GB became 450 MB.
- **If something goes wrong, your database is unchanged.** The server says what happened and what to
  do. Without a terminal, for example as a service, it tries again every five minutes.
- **Damaged files are not converted.** The old engine reads what was saved before the damage and
  leaves out the rest. When later saves would be lost, the server refuses, repeats what the engine
  said, and names two ways on: your last copy of the directory, or what is left. A last save that a
  power cut interrupted is no reason to refuse.
- **Other `sibyld` commands wait for it.** Until the server has converted the database, a command
  such as `sibyld migrate scope-backfill` refuses to run.
- **It also repairs the search indexes** and half-saved edits that 1.9.0 and earlier versions could
  leave behind.

To go back to the version you had, stop Sibyl and install that version. It goes on with the old
files, and doesn't have what you saved since the conversion:

```bash
sibyl down
uv tool install sibyld==1.10.0
sibyl serve --background
```

The old version writes to the old files each time it starts, even if you save nothing. So when you
then start the new one, there are two databases in the directory, and Sibyl refuses to choose
between them:

- **If you saved nothing with the old version,** move `clog` and `manifest` to another place. Sibyl
  goes on with the database in `surrealdb-4`.
- **To go on with what you saved with the old version,** move `surrealdb-4` to another place. Sibyl
  then converts the old files again, without what you saved in `surrealdb-4`.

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
