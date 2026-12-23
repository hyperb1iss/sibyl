---
title: Why SurrealDB
description: Why Sibyl uses SurrealDB as the default store
---

# Why SurrealDB

A memory system needs a graph, a vector index, full-text search, account records, and a place for
documents. Separate databases for each would mean separate upgrades, backups, health checks, and
connection settings for everyone who runs Sibyl. [SurrealDB](https://surrealdb.com) does all of
these jobs, so a Sibyl server needs only one database.

## What you get

- **One database to run and back up.** Memories, documents, accounts, API keys, and tasks live in
  the same SurrealDB instance. Each organization's graph has its own namespace there, so keeping
  organizations apart needs no extra servers.
- **No external services on one machine.** Sibyl can run SurrealDB inside its own process and store
  the data in a local directory, with no Docker.
- **Vector and text search beside the graph.** One database answers searches by meaning, by keyword,
  and by link.
- **One archive format.** Archives from `sibyld migrate export` and backups made through the API
  both restore with `sibyld migrate import`.

## Tradeoffs

- **Fewer operating options than Postgres.** Plan backups around Sibyl's own exports and storage
  snapshots. Don't expect the point-in-time recovery, managed hosting, and read replicas you may be
  used to from Postgres.
- **Embedded mode allows one process.** The embedded database misses conflicts between concurrent
  writers, so only one Sibyl process may use its directory. To run several, or an API with a
  separate worker, run SurrealDB as a server (`ws://...`).
- **Less third-party tooling.** Fewer dashboards and migration tools support SurrealDB than
  Postgres.

See [Storage Modes](./storage-modes.md) for the connection options and
[Backup And Restore](../admin/backup-restore.md) for the recovery story.
