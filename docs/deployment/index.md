# Deployment Overview

Sibyl runs on one laptop, on one server, or on a Kubernetes cluster. The parts are the same
everywhere.

## Architecture

Three Sibyl processes and one database:

| Component     | What it does                                                   | Port |
| ------------- | -------------------------------------------------------------- | ---- |
| **Backend**   | `sibyld serve`: the API and the MCP server that agents talk to | 3334 |
| **Frontend**  | The web app (Next.js)                                          | 3337 |
| **Worker**    | `sibyld worker`: runs background jobs. Optional, see below     | -    |
| **SurrealDB** | Stores everything: memories, documents, and accounts           | 8000 |

These are the ports inside the containers. The ports you reach them on depend on the setup.

```
+------------------+        +------------------+
|  Browser         |        |  Agents and CLI  |
+--------+---------+        +--------+---------+
         |                           |
         v                           v
+----------------------------------------------+
|  Reverse proxy, ingress, or gateway          |
+--------+---------------------------+---------+
         | everything else           | /api, /mcp, OAuth paths
         v                           v
+------------------+        +------------------+
|  Frontend :3337  +------->|  Backend :3334   |
+------------------+        +--------+---------+
                                     |
                                     v
+------------------+        +------------------+
|  Worker          +------->|  SurrealDB :8000 |
+------------------+        +------------------+
```

- **SurrealDB is the only database Sibyl needs,** at any size.
- **Redis or Valkey is needed only for more than one backend process or a separate worker.** Without
  it, background jobs run inside the backend and no worker is needed. Turn it on with
  `SIBYL_COORDINATION_BACKEND=redis`, or `coordinationBackend: redis` in the Helm chart.
- **Backups** are SurrealDB snapshots and Sibyl's own archives. See
  [Backup and Restore](../admin/backup-restore.md).

[Storage Modes](../guide/storage-modes.md) explains how each process connects to SurrealDB.

## Choose a Setup

| You want to                              | Use                                                                                                                  | TLS              | More than one backend |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------- | ---------------- | --------------------- |
| Try Sibyl or use it on your own computer | [`sibyl up`](../cli/server.md), or the [quickstart Compose file](./docker-compose.md#quickstart-compose-zero-config) | No               | No                    |
| Run it on one server you manage yourself | [`sibyl up` or the production Compose file](./docker-compose.md)                                                     | Your own proxy   | No                    |
| Run it on one server, set up for you     | [Ansible role](./ansible.md): Ubuntu, private access through Tailscale                                               | Included (Caddy) | No                    |
| Run it for a larger team                 | [Kubernetes](./kubernetes.md) with the [Helm chart](./helm-chart.md)                                                 | Your ingress     | Yes, with autoscaling |
| Work on Sibyl's code                     | [Development setup](./docker-compose.md#architecture) with `moon run dev`                                            | No               | No                    |

For a server other people will use, start with [Installing Sibyl](../admin/installing.md). It covers
sign-in, secrets, and the first owner.

## Before You Upgrade

- [Back up](../admin/backup-restore.md) first.
- If your data was written by SurrealDB 3.x, it needs a one-time, one-way conversion. Read
  [SurrealDB 4.0 Upgrade](./surrealdb-4-upgrade.md).

## Next Steps

- [Environment Variables](./environment.md): every setting of the server
- [Monitoring](./monitoring.md): health checks, logs, and metrics
- [Troubleshooting](./troubleshooting.md): common problems and fixes
