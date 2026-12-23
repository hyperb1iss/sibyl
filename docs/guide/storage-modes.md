---
title: Storage Modes
description: How Sibyl connects to SurrealDB and when to pick each connection mode
---

# Storage Modes

Sibyl keeps everything in one SurrealDB database: the graph, raw memories, documents, tasks, and
accounts. This page is for people who run a Sibyl server and need to choose how it connects to that
database. If you started Sibyl with `sibyl up` or `sibyl docker`, this is already set up for you.

| Mode                   | Setting                                 | Resolved URL                 | Use it for                |
| ---------------------- | --------------------------------------- | ---------------------------- | ------------------------- |
| **Server** _(prod)_    | `SIBYL_SURREAL_URL=ws://host:8000/rpc`  | `ws://...` or `http://...`   | Production, multi-process |
| **Embedded SurrealKV** | `SIBYL_SURREAL_DATA_DIR=./path/to/data` | `surrealkv://./path/to/data` | Single-process local dev  |
| **In-memory**          | neither set                             | `memory://`                  | Tests only                |

Set only one of `SIBYL_SURREAL_URL` and `SIBYL_SURREAL_DATA_DIR`. Sibyl does not start with both.
With neither, it uses `memory://`, which is refused in production.

`SIBYL_SURREAL_URL` also accepts the embedded schemes `surrealkv://`, `surrealkv+versioned://`,
`file://`, and `mem://`. Any other scheme, such as `rocksdb://`, stops the server at startup.
Schemes are case-insensitive, and errors and logs never show the URL's credentials. See
[SurrealDB URL forms](../deployment/environment.md#surrealdb-url-forms) for the full list.
`SIBYL_STORE` and `SIBYL_AUTH_STORE` accept only `surreal`.

## Server

**Pick this for:** production, shared dev stacks, and anything that runs the API and a worker as
separate processes.

```bash
SIBYL_SURREAL_URL=ws://surrealdb:8000/rpc
SIBYL_SURREAL_USERNAME=root
SIBYL_SURREAL_PASSWORD=<secure-password>
```

- Run SurrealDB 4.0.1 as a service and pin the exact server image or tag in production. A store a
  3.x server wrote needs the one-way [SurrealDB 4.0 upgrade](../deployment/surrealdb-4-upgrade.md)
  first.
- `moon run dev` uses this mode: it starts a local SurrealKV-backed SurrealDB 4.0 server with data
  under `.moon/cache/surreal-dev` and points Sibyl at `ws://127.0.0.1:8000/rpc`.
- Each [organization](./multi-tenancy.md) gets its own pool of connections, so its queries run
  concurrently.

## Embedded SurrealKV

The database runs inside the Sibyl process and stores its files in a directory you choose.

**Pick this for:** a single small server with no other services to run.

```bash
SIBYL_SURREAL_DATA_DIR=./data/surreal
```

- `sibyl serve` and `sibyl start` use this mode, with their data in `~/.sibyl/data/surreal`. In
  version 1.4.1 and earlier they kept the graph in memory and lost it on restart, so upgrade before
  you rely on them.
- Use a directory of its own. The `moon run dev` server keeps its store in
  `.moon/cache/surreal-dev`, and the embedded engine is a different SurrealDB release than that
  server, so never point embedded mode there.
- Only one Sibyl process may use the directory. The embedded engine does not detect two writes that
  conflict, so Sibyl also limits itself to one connection. To run several processes, or to serve
  many users, run SurrealDB as a server.
- In production, embedded mode also needs `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER=1`. Set it only when
  one process uses the database.

## In-Memory

`memory://` (or `mem://`) is for test suites. It loses everything when the process stops, and Sibyl
refuses to start with it when `SIBYL_ENVIRONMENT=production`.

## Coordination

Background jobs, locks, and live updates need a separate setting. `SIBYL_COORDINATION_BACKEND` is
`auto` by default, which keeps them inside the server process unless Redis settings are present. Set
it to `redis` when you run a separate worker or more than one copy of the API.

## Backups and Restore

Back up SurrealDB with logical exports or storage snapshots, and restore Sibyl archives with
`sibyld migrate import <archive> --source-type surreal-archive --target-mode surreal`. Restore
accepts only Sibyl's own archives (from `sibyld migrate export`, `merge`, or `consolidate`) and API
backups. See [Backup and Restore](../admin/backup-restore.md) for the full procedure.
