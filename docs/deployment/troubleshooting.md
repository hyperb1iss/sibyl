---
title: Troubleshooting
description: Find out why a Sibyl server does not start, answer, or finish its work, and fix it
---

# Troubleshooting

For whoever runs a Sibyl server that does not start, does not answer, or refuses people. Start with
the two commands below; they name the cause of most problems. For trouble while signing in, see
[Signing In](../guide/signing-in.md#when-sign-in-fails) or, with single sign-on,
[When Sign-In Fails](./single-sign-on.md#when-sign-in-fails).

## Start Here

**1. Ask the server.** `not_ready` names the part that is missing:

```bash
curl -s https://sibyl.example.com/api/health/ready
```

| Not ready            | Go to                                                                                   |
| -------------------- | --------------------------------------------------------------------------------------- |
| `surrealdb`          | [The Database Cannot Be Reached](#the-database-cannot-be-reached)                       |
| `coordination`       | Redis cannot be reached. Check `SIBYL_REDIS_HOST` and the password, and that Redis runs |
| `schemas`            | [Schema Issues](#schema-issues)                                                         |
| `cache_invalidation` | The connection to Redis was lost. It comes back by itself; if not, restart the API      |

**2. Read the log.** The last lines before a stop name the reason:

::: code-group

```bash [Kubernetes]
kubectl logs -n sibyl deploy/sibyl-backend --tail=100
kubectl logs -n sibyl deploy/sibyl-backend --previous   # before the last restart
```

```bash [One host (Ansible)]
cd /opt/sibyl
sudo docker compose logs --tail=100 backend
```

```bash [Your own machine]
sibyl docker logs api
```

:::

Commands that start with `sibyld` or `printenv` run inside the server. Put this in front of them:

| Server             | Prefix                                                   |
| ------------------ | -------------------------------------------------------- |
| Kubernetes         | `kubectl exec -n sibyl deploy/sibyl-backend --`          |
| One host (Ansible) | `cd /opt/sibyl`, then `sudo docker compose exec backend` |
| Your own machine   | `cd ~/.sibyl/docker`, then `docker compose exec api`     |

For example, `kubectl exec -n sibyl deploy/sibyl-backend -- printenv SIBYL_PUBLIC_URL` shows a
setting as the server sees it. Your own shell does not have it.

## The Server Does Not Start

The log ends with one of these:

| Message contains                                                     | Fix                                                                                                                     |
| -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `A JWT secret is required in production`                             | Set `SIBYL_JWT_SECRET` to the output of `openssl rand -hex 32`                                                          |
| `The production JWT secret has leading or trailing whitespace`       | Create the Secret again without a line break at the end                                                                 |
| `at least 32 are required`                                           | The JWT secret is too short. Generate a new one; everyone signs in again                                                |
| `SIBYL_SETTINGS_KEY is required when coordination resolves to redis` | Give every API and worker process the same [settings key](./environment.md#settings-key)                                |
| `is not the key the other API replicas and workers recorded`         | One process has another `SIBYL_SETTINGS_KEY`. Correct it, or [change the key on purpose](./environment.md#settings-key) |
| `Default SurrealDB credentials are forbidden in production`          | Choose your own database password                                                                                       |
| `mcp_auth_mode=off is forbidden in production`                       | Remove `SIBYL_MCP_AUTH_MODE`, or set it to `auto`                                                                       |
| `cookie_secure=False is forbidden in production`                     | Remove `SIBYL_COOKIE_SECURE`                                                                                            |
| `Configure only one of surreal_url or surreal_data_dir`              | Remove one of the two settings                                                                                          |
| `Surreal schema bootstrap failed`                                    | See [Schema Issues](#schema-issues)                                                                                     |

In the database's own log, `holds a RocksDB database written by SurrealDB 3.x` means that the data
must be converted first: follow the [SurrealDB 4.0 Upgrade](./surrealdb-4-upgrade.md). With Compose
or Ansible, the `surreal-init` container stops with the reason instead.

When `helm upgrade` itself stops with an error, see
[What You Must Set](./helm-chart.md#what-you-must-set).

## The Server Does Not Answer

1. **Check that it runs:** `kubectl get pods -n sibyl`, `sudo docker compose ps` in `/opt/sibyl`, or
   `sibyl docker status`.
2. **Ask it directly,** past the ingress or proxy. If this works, the problem is in front of Sibyl:

   ```bash
   kubectl port-forward -n sibyl service/sibyl-backend 8334:3334 &
   sleep 2
   curl -s http://localhost:8334/api/health/ready
   ```

3. **Check the routes** when only some addresses fail. `/api`, `/mcp`, and the sign-in addresses for
   MCP clients go to the API, everything else to the web app.
   [Open It to Your Network](./kubernetes.md#_5-open-it-to-your-network) lists the paths.

   ```bash
   kubectl get ingress,httproute -n sibyl
   kubectl describe httproute -n sibyl
   ```

   A route that is not `Accepted` names the reason in its status. After that, read the log of the
   ingress controller or gateway in its own namespace.

### The Database Cannot Be Reached

`/api/health/ready` says `SurrealDB auth storage unavailable`.

1. **Check that SurrealDB runs:**

   ```bash
   kubectl get pods -A -l app.kubernetes.io/name=surrealdb    # Kubernetes
   sudo docker compose ps -a surrealdb surreal-init           # in /opt/sibyl
   ```

2. **Check the address** with `printenv SIBYL_SURREAL_URL`. In a container, `localhost` is the
   container itself, so the address must name the SurrealDB service, such as
   `ws://sibyl-surrealdb:8000/rpc`.
3. **Check the password.** The Secret or env file must hold the password the database was first
   started with. Changing the setting does not change the password inside an existing database.

## People Are Refused

### `403` After a Successful Sign-In

The answer is `Forbidden`, or an error with the hint "Check your organization and project
permissions." The sign-in works, but the person has no access to that organization, project, or
memory, or needs a higher role.

- **On the command line,** a saved server or project often points somewhere else.
  `sibyl auth status` and `sibyl config context` show where; `sibyl config context use <name>`
  changes it.
- **Without single sign-on,** an owner or admin
  [changes the role](../admin/inviting-users.md#change-a-role).
- **With single sign-on,** the role comes from the identity provider and applies at the next
  sign-in.
- **When only one project refuses changes,** the person can read it but not write to it. An owner or
  admin [gives them write access](../admin/inviting-users.md#give-people-write-access-to-a-project).
- **On a new server,** finish the setup first. Until then, nobody has access.

### `401` or "Invalid token"

- **Sign in again** with `sibyl auth login`.
- **For everyone at once:** `SIBYL_JWT_SECRET` changed, or the API and the worker have different
  ones. A new secret signs everyone out.
- **Right after signing in:** check the server's clock. A wrong clock makes tokens look expired.

### GitHub Sign-In Fails

GitHub shows an error about the callback address, or the sign-in ends on an error page. Check that
`SIBYL_GITHUB_CLIENT_ID` and `SIBYL_GITHUB_CLIENT_SECRET` reach the server, and that the GitHub
OAuth app has the callback `https://sibyl.example.com/api/auth/github/callback`, with your server's
address.

## Schema Issues

### "table ... does not exist"

Requests fail with `500` and `internal_error`, and the log shows an error such as
`table projects does not exist`. The tables for accounts and content were never created, usually on
a new database, or after a change of `SIBYL_SURREAL_URL`.

1. **Create them.** This is safe to repeat: it applies only what is missing and keeps your memories
   and accounts.

   ```bash
   kubectl exec -n sibyl deploy/sibyl-backend -- sibyld db init
   ```

2. **Find out why that failed at startup.** The log has `Surreal auth schema bootstrap failed` or
   `Surreal content schema bootstrap failed` with the reason. A server outside `development` stops
   when this happens, so a pod that keeps restarting often has this cause.

**Check:** `/api/health/ready` answers `"status":"ready"`.

### Reset One Organization's Graph

When one organization's graph is damaged beyond repair and you want to start it empty, without
touching the other organizations.

::: danger This deletes the organization's whole knowledge graph

Its entities, relationships, projects, and tasks are gone. Make
[an export or a volume snapshot](../admin/backup-restore.md#make-a-backup-now) first, or copy the
database's files while it is stopped. An API backup can't bring them back after `db clear`, because
Sibyl remembers on this server that they were deleted. To go back to an earlier state instead,
[restore a backup](../admin/backup-restore.md#restore-now).

:::

```bash
sibyld db clear --org-id <organization-uuid>
```

It asks twice, and keeps the accounts, raw memories, and documents. If it fails because the graph's
schema is broken too, remove the organization's namespace in SurrealDB. Its name is `org_` and the
organization's UUID in lower case, without the hyphens:

1. Stop Sibyl's API and worker, and leave the database running. On Kubernetes:

   ```bash
   kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=0
   kubectl port-forward -n sibyl service/sibyl-surrealdb 8000:8000 &
   ```

2. Remove the namespace, as the database's root user. **Read the name twice before you press
   Enter:**

   ```bash
   curl -fsS -u "root:$SURREAL_PASSWORD" -H "Accept: application/json" \
     --data-binary 'REMOVE NAMESPACE org_<uuid_hex>;' http://localhost:8000/sql
   ```

   The answer contains `"status":"OK"`.

3. Start Sibyl again:

   ```bash
   kill %1    # the port-forward
   kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=1
   ```

   With more than one replica, run your usual `helm upgrade` instead. The namespace is created
   again, empty, when somebody next uses the organization.

Removing the namespace also removes what Sibyl remembers about deleted entries. So if you ran
`db clear` and have only an API backup, remove the namespace as described here, and then
[restore the backup](../admin/backup-restore.md#restore-an-api-backup). Entries that people had
deleted before the clear come back too, if the backup has them.

## Slow or Stuck

### Slow Requests

1. **Look for slow queries.** Every SurrealDB query over 500 ms is in the log as a warning. Lower
   `SIBYL_SURREAL_SLOW_QUERY_MS` to see more.
2. **Look for a wait on connections.** When `sibyl_surreal_pool_wait_ms` in the
   [metrics](./monitoring.md#runtime-telemetry) is high, raise the
   [pool sizes](./environment.md#connection-pooling).
3. **After an upgrade,** the first requests of each organization can wait for an index to be
   rebuilt. This ends by itself; see
   [Search While Vectors Are Re-Embedded](./environment.md#search-while-vectors-are-re-embedded).

### Search Finds Only Exact Words

The provider that turns text into vectors is refusing requests: its key is wrong or expired, a quota
is used up, or it is down. Memories still save, and search still finds them by their words, but not
by their meaning. The log gives the provider's HTTP status as `status_code`, such as 401 for a wrong
key and 429 for a used-up quota or too many requests:

```bash
sibyl logs tail -n 500 | grep -E "raw_memory_embedding_failed|graph_embedding_failed"
```

Correct the key in the web app, or in the [server's settings](./environment.md#embeddings) and
restart. Sibyl then adds the missing vectors by itself, within about an hour.

### `sibyl serve` Doesn't Answer After an Upgrade

The first start after Sibyl 1.10.0 or an earlier version converts the database, and the server
answers when that is done. If it can't, for example without a network, it says why and what to do.
`sibyl serve --background` shows the last lines of the log when the server doesn't answer within a
minute. See [The First Start After an Upgrade](./storage.md#first-start).

### A Revised Memory Is Not Found

After `sibyl correct <id> --action revise`, search finds the memory by its new text. After an
upgrade from an earlier version, or after a restore, the server goes through every memory that was
ever corrected and brings its entries up to date by itself, up to 200 a minute for each
organization. With Redis, the worker does this, so one has to run. When a memory can't be finished,
the log has `correction_not_finished` with its ID and the kind of error, and it is tried again ten
minutes later:

```bash
sibyl logs tail -n 500 | grep -E 'correction_not_finished|lifecycle_repair_org_failed'
```

`lifecycle_repair_org_failed` means that the job couldn't open the organization's graph or stopped
on the way. It names the organization in `group_id` and tries again every minute.

`sibyl logs tail` shows the log of the API only. With Redis, read the worker's own log on its host,
for example with `docker compose logs worker` or `kubectl logs -n sibyl deploy/sibyl-worker`. See
[Read the Logs](./monitoring.md#read-the-logs).

These entries stay hidden:

- **A copy that was promoted or shared.** Sharing the memory again publishes the new text, so
  somebody has to decide who can read it.

- **An entry with a text or readers of its own.** Somebody edited it who may not correct the memory,
  or on version 1.8.0 or earlier, or moved it. It stays as it is, because that text is nowhere else.
  To show the new one to the readers of the memory, share the memory with the scope that it has.

  For both, name the scope and its key. Without the key, `--scope project` means the project that
  your directory is linked to:

  ```bash
  sibyl admin memory share <id> --scope project --scope-key <project-id> --apply
  sibyl admin memory share <id> --scope team --scope-key <team-uuid> --apply
  sibyl admin memory share <id> --scope private --apply
  ```

  When you revise a memory, `sibyl correct` fills this in for the memory's own entry.

- **Every entry of a memory whose new text is longer than 50,000 characters.** An entry can't have a
  longer one. Revise the memory to a shorter text.

### A Shared Copy Is Gone After an Edit

After an upgrade, a shared copy that was edited on 1.10.0 or earlier can be hidden. The server opens
it in the first minutes. The log then has `edited_copies_open_again` with the number of copies.

A copy stays hidden if the memory that it was made from was corrected since, if somebody moved the
copy to another project, or if it comes from a backup that was made while it was hidden. The server
looks for these copies only once. So a copy also stays hidden if its author wasn't in the
organization at that moment, or if it was edited afterwards on a server of an earlier version.
Sharing the memory again makes a new copy, with the memory's own words:

```bash
sibyl admin memory share <id> --scope project --scope-key <project-id> --apply
```

### Out of Memory

Kubernetes shows `OOMKilled` in `kubectl describe pod`. Raise `backend.resources.limits.memory` or
`worker.resources.limits.memory`, and run fewer jobs at once with `SIBYL_WORKER_MAX_JOBS`. By
default, a worker runs two per CPU core, at least three, and never more than the
[content connection pool](./environment.md#connection-pooling) has connections.

### Jobs Do Not Finish

Reading a folder, backups, or memory extraction stay unfinished.

- **Without Redis,** jobs run inside the API. Read its log. Jobs that were waiting when it restarted
  are lost; start them again. [Recovery on Startup](./monitoring.md#recovery-on-startup) says what
  happens to a source that was being read.
- **With Redis,** they run in the worker. Read `kubectl logs -n sibyl deploy/sibyl-worker`, and
  check `sibyl_queue_depth` and `sibyl_worker_healthy` in the
  [metrics](./monitoring.md#runtime-telemetry). For more capacity, raise `worker.replicaCount` in
  your values file. `kubectl scale` lasts only until the next `helm upgrade`.

## Kubernetes

### A Pod Stays Pending

```bash
kubectl describe pod -n sibyl <pod-name>
```

The events at the end give the reason:

- `Insufficient cpu` or `Insufficient memory`: add a node, or lower `resources.requests`.
- `unbound immediate PersistentVolumeClaims`: no storage class made the volume.
  `kubectl get pvc,storageclass` shows which claim waits.

### A Pod Keeps Restarting

`kubectl logs -n sibyl <pod-name> --previous` shows why the last one stopped:

- **A message from [the table above](#the-server-does-not-start):** correct the setting.
- **No error, and the pod stops after ten minutes:** a database migration takes longer than the
  startup probe allows. Raise its `failureThreshold`; see
  [Health Probes](./helm-chart.md#health-probes).
- **`CreateContainerConfigError`** in `kubectl get pods`: a Secret or one of its keys is missing.
  `kubectl describe pod` names it.

## Report a Problem

If none of this helps, [open an issue](https://github.com/hyperb1iss/sibyl/issues) with the version
from `/api/health`, how you run Sibyl, what you did, and the log lines around the error. **Remove
tokens and passwords first.** An error that shows a `request_id` can be
[found in the log](./monitoring.md#error-tracking).
