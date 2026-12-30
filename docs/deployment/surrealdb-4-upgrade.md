---
title: SurrealDB 4.0 Upgrade
description: Convert a SurrealDB 3.x store to SurrealDB 4.0, one way, on every kind of deployment
---

# SurrealDB 4.0 Upgrade

This page moves the data of a server from SurrealDB 3.x to 4.0, the release Sibyl runs on
(`surrealdb/surrealdb:v4.0.1`). A server that was first installed with 4.0 needs nothing from it.

**The conversion is one-way:** 3.x cannot open the data afterwards, so you take a copy first. Read
[What Happens](#what-happens) and [The Steps](#the-steps), then follow the section for your server:

| Your server                                         | Follow                                                                     |
| --------------------------------------------------- | -------------------------------------------------------------------------- |
| Started with `sibyl up`                             | [A Server From `sibyl up`](#cli-runtimes): two commands                    |
| Kubernetes with the Helm chart                      | [Helm](#helm)                                                              |
| One host, set up with Ansible                       | [Ansible](#ansible)                                                        |
| A Compose file, or a source checkout                | [Compose](#compose)                                                        |
| `sibyl serve`, or your own `SIBYL_SURREAL_DATA_DIR` | Nothing on this page: Sibyl [converts its files](./storage.md#first-start) |

## What Happens

- **4.0 converts the store in place.** 3.x kept its data in RocksDB files, which 4.0 cannot use.
  Started once with `SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X=true` on the same directory, 4.0 converts
  them to its own format, SurrealKV. It keeps the originals in `_rocksdb_backup/` inside the
  directory and records version 4.0.1. Without that setting it refuses the store ("holds a RocksDB
  database written by SurrealDB 3.x"), leaves every file untouched, and a container restarts in a
  loop until you act.
- **The value log stays off.** Every SurrealDB service Sibyl ships sets
  `SURREAL_SURREALKV_ENABLE_VLOG=false`, the converting start included, so the converted store
  writes no value log (the conversion's log line reports `values_in_value_log: 0`) and
  `_rocksdb_backup/` holds the original RocksDB files byte for byte. Keep that setting on every
  start: a directory that ever writes value-log files keeps the value log, and nothing reclaims
  them.
- **SurrealDB answers nothing while it converts.** The port stays closed until the conversion ends,
  about 23 s per GB of RocksDB data. Allow 30 s per GB: the compose healthchecks' ten-minute
  `start_period` and the Helm chart's ten-minute liveness delay cover a 20 GB store. Do not stop the
  server because it looks stuck; follow its log instead.
- **Sibyl then rebuilds the indexes itself.** Converted indexes are wrong or ignored until they are
  rebuilt. Sibyl rebuilds each database's indexes the first time it opens that database on 4.0, then
  marks the database done. Each one logs `surreal_index_rebuild_started` and
  `surreal_index_rebuild_finished`.
  - **Accounts and content:** the API rebuilds these two before it serves anything. Its first start
    takes about 60 s per GB of the two together. The backend healthchecks' ten-minute `start_period`
    and the Helm chart's default startup probe cover 10 GB.
  - **Each organization's graph:** rebuilt on that organization's first request, which waits for it.
    The first requests for each organization are slow.
  - **Several replicas are safe.** A lock lets one process rebuild each database while the others
    wait. One replica for the first start is only faster.
- **Sibyl does not serve a database it could not rebuild.** If the rebuild of accounts or content
  fails, the API does not start. If an organization's graph fails, that organization's requests
  fail. Restart to try again; databases already done are skipped.
- **The first 4.0 start needs a WebSocket URL.** A rebuild can outlast the 30 s limit of the HTTP
  transport, so a database due a rebuild refuses while `SIBYL_SURREAL_URL` is `http://` or
  `https://`. Every configuration Sibyl ships uses `ws://`; if yours points at HTTP, start once on
  the server's `ws://` (or `wss://`) `/rpc` endpoint.
- **The way back is a copy.** A 3.x server pointed at the converted directory starts on an empty
  database and writes files that then stop 4.0 from opening the store. [Roll back](#roll-back) only
  from the cold copy you take first, or from `_rocksdb_backup/`.
- **The image runs as uid and gid 65532.** The compose files and the Ansible role hand the data
  directory to that user with a one-shot `surreal-init`, and the Helm chart sets `fsGroup: 65532`.

## The Steps

Every section below follows the same sequence:

1. **Upgrade Sibyl first, while SurrealDB is still on 3.x.** Sibyl 1.5.0 and later work with both.
   Earlier releases cannot sign in or write on 4.0 at all
   (`CBOR tag 0 (a datetime as text) is not accepted`). The files these releases ship start 4.0 by
   default, so hold SurrealDB on 3.x during this step; each section says how. They refuse to start
   4.0 on a 3.x store without the opt-in, so a mistake here stops with an error and changes nothing.
2. **Stop the API and the worker,** then SurrealDB.
3. **Take a cold copy** of the stopped data directory, volume, or persistent volume claim (PVC). It
   is your rollback point. Do not go on without it.
4. **Check free disk:** at least three times the RocksDB directory's size free on its filesystem, on
   top of the directory itself. The directory grew to 3.7 times its size on a real server, once
   Sibyl had rebuilt the indexes with `_rocksdb_backup/` still in it.
5. **Start 4.0 once with the opt-in** on the `surrealkv://` path, same directory, and wait for it to
   answer `/ready`. Its log shows `Datastore version recorded version=4.0.1`.
6. **Remove the opt-in and start Sibyl** on a `ws://` URL. The API rebuilds the auth and content
   indexes before it answers `/api/health/ready`; each organization's graph rebuilds on its first
   access.
7. **Verify:** sign in, open each organization once so that its graph rebuilds, and search for
   something you know is there. Then delete `_rocksdb_backup/` to reclaim about one store's worth of
   disk, and the cold copy when you no longer want it.

**If a step fails:**

- **Before step 5,** nothing has changed. Start SurrealDB 3.x and Sibyl again as they were.
- **During step 5,** read the SurrealDB log. If it is still converting, wait. If it stopped with an
  error, [roll back](#roll-back) from the cold copy, fix the cause (often disk space), and start
  again from step 3.
- **During step 6,** the data is converted and safe to keep on 4.0. Restart the API to try the index
  rebuild again, or roll back.

## Compose

This covers `docker-compose.quickstart.yml`, `docker-compose.prod.yml`, the root
`docker-compose.yml`, and compose files of your own built from them. Add your usual `-f` and
`--env-file` flags to each `docker compose` command, and use your file's service and volume names:
the quickstart runs `api`, `worker` and `web` on the `sibyl_surreal` volume, the prod file
`backend`, `worker` and `frontend` on `<project>_surreal_data`. Leave out services you do not run.
The root file has only the database; for it, use the `moon run dev` steps at the end of this
section.

For step 1, set both of these in your `.env` before you start the new Sibyl release, so SurrealDB
stays on 3.x. In place of `<version>`, write the 3.x version you run today:

```bash
SIBYL_SURREAL_IMAGE=surrealdb/surrealdb:v<version>
SIBYL_SURREAL_PATH=rocksdb:///data/sibyl.db
```

When Sibyl runs on the new release, remove both lines again. Step 5 needs the defaults.

```bash
# 2. Stop the writers, then SurrealDB.
docker compose stop api worker web surrealdb

# 3. Cold copy of the volume.
docker volume create sibyl_surreal_3x_backup
docker run --rm -v sibyl_surreal:/data:ro -v sibyl_surreal_3x_backup:/backup busybox:1.37 \
  cp -a /data/. /backup/

# 4. Used and available KiB; available must be at least three times used.
docker run --rm -v sibyl_surreal:/data:ro busybox:1.37 sh -c 'du -sk /data; df -Pk /data'

# 5. Convert: one start with the opt-in, then wait until it answers.
SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X=true docker compose up -d --no-deps --force-recreate surrealdb
#    Follow it from another terminal with: docker compose logs -f surrealdb
until docker compose exec -T surrealdb /surreal is-ready --endpoint http://localhost:8000; do
  sleep 10
done

# 6. Recreate SurrealDB without the opt-in and start Sibyl. The API turns healthy once its
#    auth and content indexes are rebuilt; each organization's graph rebuilds on first access.
docker compose up -d
docker compose ps api   # healthy once /api/health/ready answers
```

`up --no-deps` in step 5 starts SurrealDB without its `surreal-init` check, so look at the volume
name and the two `SIBYL_SURREAL_*` settings once more before you run it.

The compose services pass `SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X` through from the shell, so leaving
it unset is all step 6 needs. Then clean up (step 7):

```bash
docker run --rm -v sibyl_surreal:/data busybox:1.37 rm -rf /data/sibyl.db/_rocksdb_backup
docker volume rm sibyl_surreal_3x_backup
```

For `moon run dev`, stop it, copy `.moon/cache/surreal-dev`, and run
`SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X=true moon run dev` once; the dev API rebuilds its indexes as
it bootstraps.

To stay on 3.x for now, keep the two settings from step 1: `SIBYL_SURREAL_IMAGE` with the 3.x image
you run, and `SIBYL_SURREAL_PATH=rocksdb:///data/sibyl.db`. Always set them together. A 3.x server
opened with `surrealkv://` serves an empty database beside your data.

Each compose file's `surreal-init` container checks the image, the path, and the data directory
before the server starts. When it exits with an error, the server did not start and your data is
untouched. `docker compose logs surreal-init` shows the reason, which is one of these:

- The image does not name its version. Use a tag such as `v3.2.4`, not `latest` or a bare digest.
- The path is not absolute, or does not match the image: 3.x runs only on `rocksdb://`, 4.x only on
  `surrealkv://`.
- The directory cannot be listed.
- A 3.x image was pointed at a store SurrealDB 4 wrote.
- The directory holds only the `_rocksdb_backup/` copy.
- 4.0 was pointed at a 3.x store without the opt-in.

## Ansible

1. Upgrade the role while SurrealDB stays on 3.x: set `sibyl_surreal_image` to the 3.x image you run
   and `sibyl_surreal_path` to `rocksdb:///data/sibyl.db`, install the new release of the collection
   as in [Operations](./ansible.md#operations), and run the playbook.
2. On the host, stop `sibyl.service`. Then take the cold copy of the `sibyl_surreal_data` volume and
   check free disk as in the [Compose](#compose) steps 3 and 4.
3. For a store over 10 GB, raise the `start_period` values in the role's `files/docker-compose.yml`
   first.
4. Remove `sibyl_surreal_image` and `sibyl_surreal_path` from your variables, set
   `sibyl_surreal_upgrade_from_3x: true`, and run the playbook once. SurrealDB converts the store,
   the backend rebuilds the accounts and content indexes, and the frontend and Caddy wait for it.
5. Set `sibyl_surreal_upgrade_from_3x` back to `false` and run the playbook again.
6. Verify, then remove `/data/sibyl.db/_rocksdb_backup` from the volume as in the compose cleanup.

To stay on 3.x, keep the two variables from step 1, always together. The role refuses a path that
does not match the image's major version.

## Helm

The `sibyl-surrealdb` chart sets `SURREAL_SURREALKV_ENABLE_VLOG=false`, `fsGroup: 65532` with
`fsGroupChangePolicy: OnRootMismatch`, readiness on `/ready`, and a ten-minute liveness delay. The
upstream chart it wraps has no startup probe, so the liveness delay is what keeps the kubelet from
killing the pod while it converts.

The commands below use these placeholders:

- `<ns>`: the namespace SurrealDB runs in.
- `<release>`: the Helm release name of the SurrealDB chart.
- `<surrealdb>`: the name of its Deployment and its PVC. Both are the release name when that already
  contains `surrealdb`, as `sibyl-surrealdb` does, and `<release>-surrealdb` otherwise. To see it,
  run `kubectl -n <ns> get deployment,pvc -l app.kubernetes.io/name=surrealdb`.

**First upgrade the `sibyl` chart,** and leave the SurrealDB chart as it is until step 6. If you
must upgrade the SurrealDB chart earlier, hold 3.x in its values (see the end of this section).

1. Scale the Sibyl backend and worker to zero. If autoscaling is on, turn it off first, or it brings
   them back.
2. Stop SurrealDB and wait until its pod is gone, so the snapshot is a cold copy:

   ```bash
   kubectl -n <ns> scale deployment/<surrealdb> --replicas=0
   kubectl -n <ns> wait --for=delete pod --timeout=10m \
     -l app.kubernetes.io/instance=<release>,app.kubernetes.io/name=surrealdb
   ```

3. Take a VolumeSnapshot of the `<surrealdb>` PVC and wait until it is ready to use. It is your
   rollback point, so do not go on before it is:

   ```bash
   kubectl -n <ns> wait --for=jsonpath='{.status.readyToUse}'=true \
     volumesnapshot/<snapshot> --timeout=30m
   ```

4. Make sure the PVC has three times the store's size free. For a store over 20 GB, raise
   `surrealdb.livenessProbe.initialDelaySeconds` to 30 s per GB for this rollout.
5. Add the opt-in to `surrealdb.podExtraEnv` for one rollout. Helm replaces lists, so repeat the
   chart's default entries and any you added yourself, such as `SURREAL_USER` and `SURREAL_PASS`:

   ```yaml
   surrealdb:
     podExtraEnv:
       - name: OTEL_EXPORTER_OTLP_ENDPOINT
         value: ""
       - name: OTEL_SERVICE_NAME
         value: sibyl-surrealdb
       - name: SURREAL_SURREALKV_ENABLE_VLOG
         value: "false"
       - name: SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X
         value: "true"
   ```

6. Run `helm upgrade` on the SurrealDB chart with `--no-hooks` and the 4.0 image and path (the
   chart's defaults). Without `--no-hooks`, the chart's bootstrap job waits on a server that is not
   running yet. Then start SurrealDB and wait for it to convert. The rollout finishes only when the
   conversion has:

   ```bash
   kubectl -n <ns> scale deployment/<surrealdb> --replicas=1
   kubectl -n <ns> rollout status deployment/<surrealdb> --timeout=30m
   ```

   If the timeout passes, follow `kubectl -n <ns> logs deployment/<surrealdb>`. A pod that restarts
   in the middle of a conversion means the liveness delay from step 4 was too short:
   [restore the snapshot](#roll-back) and start again with a longer delay.

7. Remove the opt-in entry and run `helm upgrade` again, this time with its hooks. The bootstrap job
   waits up to `bootstrap.readyTimeoutSeconds` (1800 by default) for the server before it defines
   the databases.
8. Scale the backend and worker back up. The backend's startup probe (10 s period) must allow 6
   failures per GB of the auth and content databases while it rebuilds their indexes: the default
   `backend.startupProbe.failureThreshold: 60` covers 10 GB. Several replicas are safe, but one
   replica for this start finishes sooner.
9. Verify, then remove `/data/db/_rocksdb_backup` from the PVC. The image has no shell, so scale
   SurrealDB to zero and run a one-off `busybox:1.37` pod that mounts the PVC, or wait for the next
   maintenance window.

The chart refuses to render a store path that does not pair with `surrealdb.image.tag`: the tag must
name its version (such as `v3.2.4`, not `latest`), the path must be absolute, a 3.x tag runs only on
`rocksdb:`, and 4.x runs only on `surrealkv:`. To stay on 3.x, set
`surrealdb.surrealdb.path: rocksdb:/data/db` with the 3.x tag.

## A Server From `sibyl up` {#cli-runtimes}

The CLI does the whole move for you.

`sibyl up`, `sibyl update` and an ordinary `sibyl docker upgrade` never move SurrealDB to a new
major version. They leave it on 3.x and say so. When you are ready:

1. Upgrade Sibyl: `sibyl docker upgrade`.
2. Run the move: `sibyl docker upgrade --surreal-major`.

The second command asks for confirmation, then stops the stack, copies the `sibyl_surreal` volume
into `sibyl_surreal_3x_backup`, checks free disk, converts, starts the stack, and waits for the API
to rebuild its indexes. At the end it prints the cleanup and rollback commands.

**It refuses, and changes nothing, when:**

- the API image is older than Sibyl 1.5.0, or its tag is not a release number;
- `SIBYL_SURREAL_IMAGE` is set in the shell or the `.env` file;
- SurrealDB keeps its data anywhere but the `sibyl_surreal` volume the CLI creates. Move that data
  by hand with the [Compose](#compose) steps;
- an older CLI left a second setup on this machine, in `~/.sibyl/local` or `~/.sibyl/docker`. Both
  use the `sibyl_surreal` volume, and one that runs 3.x would open the converted data as an empty
  database. Move the folder you don't use out of `~/.sibyl`.

**Disk space:** the check runs after the copy. With Docker's volumes on one disk, have about four
times the store's size free when you start.

**If it fails before the conversion,** it starts the stack again on 3.x. The data is unchanged. If
it says a copy was left behind, remove it before you try again:
`docker volume rm sibyl_surreal_3x_backup`. **If it fails later,** it prints how to finish or roll
back; nothing is deleted.

See [Run a Server](../cli/server.md#move-from-surrealdb-3-to-4).

## Memory

Cap SurrealDB's cache with `SURREAL_SURREALKV_BLOCK_CACHE_CAPACITY` (bytes); the 3.x
`SURREAL_ROCKSDB_*` settings are ignored. If you also set `SURREAL_MEMORY_THRESHOLD`, it must exceed
the block cache.

## Roll Back

Anything written on 4.0 after the conversion is lost.

**Never point a 3.x server at the converted directory.** Start the 3.x image you ran before, with a
`rocksdb://` path, on the cold copy. If you no longer have it, use a fresh directory that holds a
copy of `_rocksdb_backup/`. Keep running the Sibyl release you upgraded to; it still works with 3.x.

For Compose, with the volume names from the steps above:

```bash
docker compose down

# Replace the converted data with the cold copy.
# The first test stops the command if the backup volume does not hold a copy.
docker run --rm -v sibyl_surreal:/data -v sibyl_surreal_3x_backup:/backup:ro busybox:1.37 \
  sh -c 'test -e /backup/sibyl.db/CURRENT && rm -rf /data/* /data/.[!.]* && cp -a /backup/. /data/'
```

Set `SIBYL_SURREAL_IMAGE` and `SIBYL_SURREAL_PATH` to the 3.x values again, as in step 1, and run
`docker compose up -d`.

For Ansible, stop `sibyl.service`, run the same copy with the volume `sibyl_surreal_data`, set
`sibyl_surreal_image` and `sibyl_surreal_path` to the 3.x values and `sibyl_surreal_upgrade_from_3x`
to `false`, and run the playbook.

For Helm, the chart mounts only a PVC named `<surrealdb>`, so the restored volume needs that name:

1. Scale SurrealDB and the Sibyl backend and worker to zero.
2. Check that the VolumeSnapshot still says `readyToUse: true`. The next step deletes the converted
   volume, and the snapshot is then the only copy.
3. Delete the `<surrealdb>` PVC, and create one with the same name, size, and storage class that has
   the snapshot as its `dataSource`.
4. Run `helm upgrade` on the SurrealDB chart with the 3.x tag and
   `surrealdb.surrealdb.path: rocksdb:/data/db`, then scale the backend and worker up again.
