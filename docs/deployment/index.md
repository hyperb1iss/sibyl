---
title: Deployment
description: Choose where your Sibyl server runs, and what each choice needs
---

# Deployment

A Sibyl server runs on your own computer, on one Linux host, or on a Kubernetes cluster. This page
helps you pick one. The data is the same everywhere, so you can start small and
[move later](../guide/installation.md).

## Choose a Setup

|                          | [Your own machine](../cli/server.md) | [One host](./ansible.md)                            | [A cluster](./kubernetes.md)                                                          |
| ------------------------ | ------------------------------------ | --------------------------------------------------- | ------------------------------------------------------------------------------------- |
| **For**                  | Yourself, or trying Sibyl out        | Yourself on all your devices, or a small team       | A team or a company                                                                   |
| **You run**              | `sibyl up`                           | An Ansible playbook                                 | Two Helm charts                                                                       |
| **You need**             | Docker, or `sibyl serve` without it  | Ubuntu 24.04, Tailscale, and a domain at Cloudflare | Kubernetes 1.29 or later, and an ingress controller                                   |
| **Who can reach it**     | Only this machine                    | Devices on your Tailscale network                   | Whoever your ingress lets in                                                          |
| **TLS**                  | Not needed                           | Included                                            | From your ingress                                                                     |
| **More than one server** | No                                   | No                                                  | Yes, with Redis or Valkey                                                             |
| **Single sign-on**       | No                                   | No                                                  | [Yes](./single-sign-on.md)                                                            |
| **Nightly backups**      | On the same disk                     | On the same disk                                    | On the volume for Sibyl's files. [Exports and snapshots][backup] are yours to turn on |

[backup]: ../admin/backup-restore.md

All three need API keys for a language model and an embedding model, by default from Anthropic and
OpenAI. A cluster on AWS can use [Amazon Bedrock](./helm-chart.md#amazon-bedrock) instead.

**Setting it up for a team?** Go to [Run Sibyl on Kubernetes](./kubernetes.md). It takes an empty
namespace to a team that signs in, in seven steps, with a check after each.

The [Docker Compose files](./docker-compose.md) in the repository are for working on Sibyl itself,
not for a server other people use.

## What Runs

```mermaid
flowchart LR
    B([Browser])
    A([Agents and CLI])
    P[Reverse proxy, ingress or gateway]
    W[Web app]
    S[API]
    K[Worker, optional]
    D[(SurrealDB)]
    B --> P
    A --> P
    P -->|everything else| W
    P -->|/api, /mcp, OAuth| S
    W --> S
    S --> D
    K --> D
```

| Part          | What it does                                                   | Port |
| ------------- | -------------------------------------------------------------- | ---- |
| **API**       | `sibyld serve`: the REST API and the MCP server agents talk to | 3334 |
| **Web app**   | The pages people open in a browser                             | 3337 |
| **SurrealDB** | The only database. [It stores everything](./storage.md)        | 8000 |
| **Worker**    | `sibyld worker`: background jobs. Optional                     | -    |

Background jobs run inside the API unless you run a separate worker. A worker, or a second API
process, also needs Redis or Valkey, with
[`SIBYL_COORDINATION_BACKEND=redis`](./environment.md#redis-valkey-coordination).

The ports are the ones inside the containers. The address you open depends on the setup.

## Once It Runs

| To                                    | Read                                              |
| ------------------------------------- | ------------------------------------------------- |
| Bring people in                       | [Inviting Users](../admin/inviting-users.md)      |
| Back up, and restore                  | [Back Up and Restore](../admin/backup-restore.md) |
| Watch health, logs, and metrics       | [Monitoring](./monitoring.md)                     |
| Look up a setting                     | [Environment Variables](./environment.md)         |
| Look up a Helm value                  | [Helm Chart Reference](./helm-chart.md)           |
| Fix something                         | [Troubleshooting](./troubleshooting.md)           |
| Move data written by SurrealDB 3 to 4 | [SurrealDB 4.0 Upgrade](./surrealdb-4-upgrade.md) |
