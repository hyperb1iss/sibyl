---
title: Back Up and Restore
description: Make a backup, restore one, schedule both, and prove that they work
---

# Back Up and Restore

Something is broken, or is about to change? The first two sections make a backup and restore one, a
few commands each. The rest of the page sets up scheduled backups for a team server and explains
what each kind contains.

## Make a Backup Now

**One organization, on any server.** As an owner or admin, open **settings**, **backups** in the web
app and choose **back up now**. When the entry shows its size, download it and keep the file
somewhere else. It holds everything except [sign-in secrets](#what-each-kind-contains).

**The whole database, on Kubernetes.** With [scheduled exports](#schedule-exports) enabled, start
one now:

```bash
kubectl create job -n sibyl export-now --from=cronjob/sibyl-surrealdb-export
kubectl logs -n sibyl job/export-now --follow --pod-running-timeout=5m
```

With [volume snapshots](#schedule-volume-snapshots) enabled, use
`--from=cronjob/sibyl-surrealdb-snapshot` instead.

**Check:** the export's log ends with a line like this one, and its directory is in your bucket or
on your backup volume. A log that ends differently names the reason.

```text
export complete: /backups/sibyl-20261010023000
```

A backup of the database needs two more things to be useful: the **`SIBYL_SETTINGS_KEY`**, without
which the provider keys saved in the web app cannot be read, and the names of the chart and image
versions that wrote it. Keep both outside the server.

## Restore Now

Choose by what you lost:

| What happened                                      | Restore                                                                                                                                                                                                     |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| One organization's memory is damaged               | [An API backup](#restore-an-api-backup) of that organization                                                                                                                                                |
| Memory was deleted, and you want it back           | [A volume snapshot](#restore-a-volume-snapshot) or [an export](#restore-an-export), which take the whole database back to that moment. An API backup [leaves deleted memory out](#what-an-api-restore-does) |
| The database volume is damaged, the cluster is not | [A volume snapshot](#restore-a-volume-snapshot), or an export if you have none                                                                                                                              |
| The cluster or the volume is gone                  | [An export](#restore-an-export) into a new database                                                                                                                                                         |

Two rules hold for all three:

- **Stop Sibyl first,** so that nothing writes during the restore.
- **Keep the same `SIBYL_SETTINGS_KEY`.** With another key, the provider keys stored in the database
  cannot be read.

### Restore an API Backup

First stop Sibyl and open a shell that has `sibyld` and the server's own settings. An archive holds
everything the organization stores in plain text, so delete the copies you make here afterwards.

::: code-group

```bash [Kubernetes]
# A pod with the backend's image, settings, and volumes, but without the server
kubectl get deployment sibyl-backend -n sibyl -o json | jq '
  {apiVersion: "v1", kind: "Pod", metadata: {name: "sibyl-restore"},
   spec: (.spec.template.spec | .restartPolicy = "Never"
     | .containers[0] |= (del(.args, .ports, .startupProbe, .livenessProbe, .readinessProbe)
       | .command = ["sleep", "infinity"]))}' > sibyl-restore.json

kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=0
kubectl apply -n sibyl -f sibyl-restore.json
kubectl wait -n sibyl --for=condition=Ready pod/sibyl-restore --timeout=5m

kubectl exec -n sibyl -i sibyl-restore -- sh -c 'cat > /tmp/backup.tar.gz' < sibyl_BACKUP_ID.tar.gz
kubectl exec -n sibyl -it sibyl-restore -- sh
export ARCHIVE=/tmp/backup.tar.gz
```

```bash [One host (Ansible)]
cd /opt/sibyl
sudo docker compose stop backend
sudo ls state/backups
sudo docker compose run --rm --no-deps backend sh
export ARCHIVE=/home/sibyl/.sibyl/backups/sibyl_BACKUP_ID.tar.gz
```

```bash [Your own machine]
cd ~/.sibyl/docker
docker compose stop api    # and "worker", if you started one
docker compose run --rm --no-deps -v ~/Downloads:/restore:ro api sh
export ARCHIVE=/restore/sibyl_BACKUP_ID.tar.gz
```

:::

In that shell, check the archive, see what the restore would do, and then run it:

```bash
# 1. Verify the archive's files, checksums, and organization
sibyld migrate check "$ARCHIVE"

# 2. Print what the restore would do. This writes nothing
sibyld migrate import "$ARCHIVE" \
  --source-type surreal-archive --target-mode surreal --clean --dry-run

# 3. Restore. It asks before it starts
sibyld migrate import "$ARCHIVE" \
  --source-type surreal-archive --target-mode surreal --clean

# 4. Compare the restored graph with the archive
sibyld migrate verify "$ARCHIVE"
```

::: danger `--clean` deletes the organization's current data

With `--clean`, the import first removes what the server holds for that organization. Anything newer
than the backup is lost, and so are the organization's API keys, sessions, and audit log. The backup
cannot bring the API keys and sessions back, so clients need new keys and everyone signs in again.
Make [an export or a volume snapshot](#make-a-backup-now) of the current state first. An API backup
cannot undo `--clean`, because what `--clean` deleted stays deleted on this server. Without
`--clean`, the archive is merged into what is there.

:::

**Check:** step 3 ends with `Archive import complete` and step 4 with `Archive verification passed`.
After a merge, or when the server [held records back](#what-an-api-restore-does), step 4 can end
with `Verification failed`, because it expects exactly what is in the archive. After `--clean`, the
entity count should be lower by the number of deleted entries that step 3 reported. Step 4 looks up
only the first 10 entries, so its list doesn't have to name them all.

Leave the shell with `exit` and start Sibyl again:

::: code-group

```bash [Kubernetes]
kubectl delete pod -n sibyl sibyl-restore
kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=1
kubectl rollout status deployment/sibyl-backend -n sibyl --timeout=10m
```

```bash [One host (Ansible)]
sudo docker compose up -d
```

```bash [Your own machine]
sibyl up
```

:::

If you run more than one replica, run your usual `helm upgrade` afterwards, which sets the counts
again. If a stage of the restore failed, read [what an API restore does](#what-an-api-restore-does)
before you repeat it.

### Restore a Volume Snapshot

A snapshot brings back the whole database as it was at one moment. A volume claim (PVC) cannot
change its contents, so you replace the claim with a new one that starts from the snapshot. The old
volume is kept.

```bash
kubectl get volumesnapshot -n sibyl --sort-by=.metadata.creationTimestamp
SNAPSHOT=sibyl-surrealdb-20261010020000

# Stop Sibyl and the database
kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=0
kubectl scale deployment -n sibyl sibyl-surrealdb --replicas=0

# Keep the old volume when its claim is deleted
VOLUME=$(kubectl get pvc sibyl-surrealdb -n sibyl -o jsonpath='{.spec.volumeName}')
kubectl patch pv "$VOLUME" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'

# The same claim again, filled from the snapshot
kubectl get pvc sibyl-surrealdb -n sibyl -o json | jq --arg snapshot "$SNAPSHOT" '
  {apiVersion, kind,
   metadata: {name: .metadata.name, namespace: .metadata.namespace, labels: .metadata.labels,
     annotations: (.metadata.annotations // {}
       | with_entries(select(.key | startswith("meta.helm.sh/") or startswith("helm.sh/"))))},
   spec: ((.spec | {accessModes, resources, storageClassName})
     + {dataSource: {apiGroup: "snapshot.storage.k8s.io", kind: "VolumeSnapshot", name: $snapshot}})}
' > sibyl-surrealdb-pvc.json

kubectl delete pvc sibyl-surrealdb -n sibyl
kubectl apply -f sibyl-surrealdb-pvc.json

kubectl scale deployment -n sibyl sibyl-surrealdb --replicas=1
kubectl rollout status deployment/sibyl-surrealdb -n sibyl --timeout=30m
kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=1
```

**Check:** `kubectl rollout status deployment/sibyl-backend -n sibyl` succeeds, and a search in the
web app finds a memory you know. Delete the old volume (`kubectl delete pv`, and the disk behind it)
only when you are sure you no longer need it.

### Restore an Export

An export goes into an empty database. On a new cluster, follow steps 1 and 2 of
[Run Sibyl on Kubernetes](../deployment/kubernetes.md#_1-create-the-namespace-and-secrets) with your
saved `SIBYL_SETTINGS_KEY`, and stop there. On a cluster that still runs, leave the old database
alone and install a second one beside it:

```bash
kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=0

helm install restored sibyl/sibyl-surrealdb -n sibyl -f values-surrealdb.yaml \
  --set serviceAccount.name=restored-surrealdb-jobs \
  --set export.enabled=false --set restoreDrill.enabled=false --set snapshot.enabled=false \
  --timeout 35m
```

Copy the export run to your machine and connect to the new database. Its service is
`sibyl-surrealdb` on a new cluster, and `restored-surrealdb` beside an old one:

```bash
aws s3 cp --recursive s3://example-sibyl-backups/prod/sibyl-20261010023000 \
  ./sibyl-20261010023000

kubectl port-forward -n sibyl service/restored-surrealdb 8000:8000 &
export SURREAL_URL=http://localhost:8000
export SURREAL_PASS=$(kubectl get secret sibyl-surreal -n sibyl -o jsonpath='{.data.password}' | base64 -d)
```

If the run is encrypted, decrypt every file first, keeping the names. Then save this as `import.sh`
and run it with `bash import.sh`. It needs `curl`, `jq`, and `sha256sum`. It checks the files
against the manifest and imports every database the manifest lists:

```bash
set -euo pipefail
run=./sibyl-20261010023000
sql() {
  curl -fsS -u "root:$SURREAL_PASS" -H "Accept: application/json" --data-binary "$1" \
    "$SURREAL_URL/sql" | jq -e 'all(.[]; .status == "OK")' >/dev/null
}
(cd "$run" && jq -r '.databases[] | "\(.sha256)  \(.file)"' manifest.json | sha256sum --strict -c -)
count="$(jq '.databases | length' "$run/manifest.json")"
for i in $(seq 0 $((count - 1))); do
  entry="$(jq -c ".databases[$i]" "$run/manifest.json")"
  ns="$(jq -r .namespace <<<"$entry")"
  db="$(jq -r .database <<<"$entry")"
  file="$(jq -r .file <<<"$entry")"
  sql "$(jq -r 'def ident: "`" + (gsub("\\\\"; "\\\\") | gsub("`"; "\\`")) + "`";
    "DEFINE NAMESPACE IF NOT EXISTS \(.namespace | ident); USE NS \(.namespace | ident);
     DEFINE DATABASE IF NOT EXISTS \(.database | ident);"' <<<"$entry")"
  response="$(curl -sS -w '\n%{http_code}' -u "root:$SURREAL_PASS" -H "Accept: application/json" \
    -H "surreal-ns: $ns" -H "surreal-db: $db" -X POST -T "$run/$file" "$SURREAL_URL/import")"
  status="${response##*$'\n'}"
  body="${response%$'\n'*}"
  if [ "$status" != 200 ] || ! jq -e 'type == "array" and all(.[]; .status == "OK")' \
    <<<"$body" >/dev/null; then
    printf 'import of %s/%s failed (HTTP %s): %s\n' "$ns" "$db" "$status" "$body" >&2
    exit 1
  fi
done
sql 'USE NS sibyl_auth; DEFINE DATABASE OVERWRITE auth STRICT;
     USE NS sibyl_content; DEFINE DATABASE OVERWRITE content STRICT;'
```

**Check:** the script prints `OK` for every file and exits without an error. Then point Sibyl at the
new database and start it. Beside an old database, set `backend.surreal.url` in `values-sibyl.yaml`
to `ws://restored-surrealdb:8000/rpc` first. Either way, continue with
[step 4](../deployment/kubernetes.md#_4-install-sibyl) of the walkthrough, and search for a memory
you know. The release named `restored` is your database from then on: use that name when you upgrade
it, and enable its exports again.

What to know about this import:

- **When an import fails,** the script stops and prints the statements SurrealDB refused. SurrealDB
  has applied every other statement by then, so remove that database (`REMOVE DATABASE`) and import
  its file again. Never import over a partial copy.
- **When the manifest lists `failures`,** those databases are not in the run. A newer run from the
  Job's retry may hold them. Otherwise take them from a snapshot or an older run.
- **The last statement of the script** makes the auth and content databases STRICT again, which an
  export does not record. It keeps the rows. Add any other entries of your chart's `databases`
  value, or run `helm upgrade` on the database chart, whose setup job does the same.
- **Sibyl processes every imported capture once more** after it starts, because the import arrives
  as one new change set. Expect model calls for that.

After any restore, write down the backup you used, the snapshot or run name, what you checked, who
did it, and when.

## What Each Kind Contains

| Kind                | Contains                                                        | Leaves out                                                                            | Good for                                                                              |
| ------------------- | --------------------------------------------------------------- | ------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| **Volume snapshot** | The whole database volume at one moment                         | Everything outside the database                                                       | The fastest way back. Tied to your storage provider                                   |
| **Export**          | Every database on the server, as files                          | Root users, validation receipts, one common moment                                    | A copy outside the cluster that restores anywhere                                     |
| **API backup**      | One organization: accounts, content, graph, validation receipts | Passwords, single sign-on identities, sessions, API keys, and the other organizations | Undoing damage to one organization, or moving one whose people sign in with passwords |

An export writes these databases, with their tables, fields, indexes, analyzers, events, and
records:

- `sibyl_auth/auth`: users, organizations, memberships, API keys, and other sign-in data.
- `sibyl_content/content`: crawled documents and chunks, raw captures, validation executions, and
  the other content tables.
- `org_<uuid>/graph`: the knowledge graph of each organization.
- Any other namespace on the server, including SurrealDB's own empty `main/main`.

What an export leaves out, in detail:

- **Validation receipts.** These encrypted copies of finished model results live on the receipts
  volume or in the receipts bucket. A receipt the database could not store exists only there. An API
  backup carries them; see [Validation Receipts](#validation-receipts).
- **Root and namespace users.** Their credentials come from your secret store.
- **One moment for all databases.** Each database is exported on its own, seconds apart, so a write
  that touches two of them during the run can be in one file and not in the other. Use a snapshot
  when you need every database at the same moment. An API backup has the same limit.

### Deleted Memories in Backups {#deleted-memories}

When the account of a person or a bot is deleted, its private memories stay on the server for 30
days. An hourly job then removes them, and with them:

- the private entries that the account wrote, with their passages and with the names and facts found
  in them,
- the notes on its private tasks, and what those tasks taught when they were finished,
- what the nightly reflection made of its private memories, unless that was promoted to a project,
- its private artifact pages, and the server's stored answers to its requests.

These stay:

- **What it saved in or shared with** a project, a team or the organization.
- **Entries that name neither a scope nor a project:** tasks and epics outside every project, what
  somebody moved out of a project, and [old memories](../guide/sharing-memory.md#old-memories) that
  the migration has not found readers for yet.
- **What that migration gave to an owner of the organization** because nobody else could be found
  for it. To give it to the next owner, take the migration back with `--reverse --apply` and
  [run it again](../guide/sharing-memory.md#who-can-read-them-afterwards).
- **What somebody else wrote,** also when only the deleted account could read it, like a note on its
  task.
- **Entries without a recorded writer,** also when only the deleted account could read them. Entries
  from early releases can lack one, and saving them again doesn't add it. Names and facts found in a
  text, what a task taught, and notes saved over MCP up to 1.9.1 have none either. They go together
  with their entry or task, but stay if that was deleted earlier. Such a note also stays if it was
  edited or moved after it was saved, or if that migration gave it its readers.
- **Entries whose own data disagrees** about who may read them or who wrote them.

Until the job has run, every backup still includes the private memories, and a backup is never
edited afterwards:

- **API backups** keep them until the archive expires, after `SIBYL_BACKUP_RETENTION_DAYS`. With the
  default of 30 days, the last archive that holds them goes about 60 days after the account was
  deleted. If an organization's backups fail for that long, its
  [last good archive stays](#schedule-api-backups) until a new one succeeds.
- **Exports, volume snapshots, and copies you keep elsewhere** hold them for as long as you keep the
  files.

Restoring an export or a snapshot from before the deletion brings the memories back, and so does an
API backup in a new database. An API backup restored into the same database does not: the server
remembers which memories it removed, and the next hourly run removes what else came back. If you
must erase someone's data by a certain date, shorten the retention of every kind to match.

### What to Keep

Keep, at least:

- Daily exports, each a complete directory with its `manifest.json`.
- Daily volume snapshots, if your storage driver supports them.
- API backups, which carry the validation receipts that an export cannot.
- The receipt of each weekly [restore drill](#restore-drill).
- The chart and image versions that wrote each backup, and the version of the secret that holds
  `SIBYL_SETTINGS_KEY`.

## Schedule API Backups

The server backs up every organization each night at 02:00 UTC and keeps the archives for 30 days,
without any setup. Three settings change that for the whole server: `SIBYL_BACKUP_SCHEDULE` (a
[cron expression](../deployment/environment.md#backup-schedule)), `SIBYL_BACKUP_RETENTION_DAYS`, and
`SIBYL_BACKUP_ENABLED`. An organization's owner or admin can opt out under **Settings**,
**Backups**, with **back up automatically**. The page shows the server's schedule and retention, and
only the server's settings change them.

The newest good archive of an organization stays past the retention while its later backups fail,
and the server logs `last_good_backup_kept` each night. It goes after the next successful backup.
When an organization opts out, or nobody is left in it, all its archives expire.

This works only for archives that the database has a record of. If you start over with a new or an
older database, copy the archives you need to another place first. The cleanup can't tell them from
those of a deleted organization, and removes them once they are past the retention.

The archives go to one place that every API and worker process shares: an S3 prefix or a directory.
In the Helm chart they share the validation receipts volume until you give them
[a bucket or a volume of their own](../deployment/helm-chart.md#backup-archives). Any API replica
can then list and download an archive, whichever process wrote it. With Redis and no shared store,
scheduled backups are off, and a manual one is refused with `backup_archive_store_not_shared`.

On your own machine, a server that `sibyl up` started keeps the archives in the Docker volume
`sibyl_files`, on the same disk as the database, so download one now and then. Stopping or upgrading
the server keeps them, and `sibyl down --destroy` deletes them. Sibyl 1.6 and earlier kept them in
the API container, so [update the CLI](../cli/server.md#down) before you stop such a server.

An operator who can read the S3 prefix can also take `sibyl_<backup id>.tar.gz` from the bucket
directly.

## Schedule Exports

The `sibyl-surrealdb` chart has a job that exports every database each night at 02:30. It is off
until you enable it and say where the files go:

```yaml
# values-surrealdb.yaml
export:
  enabled: true
  destination:
    path: /backups
    uri: s3://example-sibyl-backups/prod
  syncCommand: "aws s3 sync /backups s3://example-sibyl-backups/prod"
```

Apply it with your usual `helm upgrade`, then [start one export](#make-a-backup-now) to see it work.
The [S3 example](#s3-example-with-irsa) is a complete setup with encryption and a weekly drill.

::: warning Without storage, exports are deleted with the pod

By default `destination.path` is an empty directory that lasts only as long as the job's pod
(`export.workspace.emptyDir: true`). Keep the files in one of two ways: upload them with
`syncCommand`, or set `export.workspace.emptyDir: false` and mount a persistent volume at
`destination.path` through `export.extraVolumes` and `export.extraVolumeMounts`. `destination.uri`
alone copies nothing; it is only passed to your hooks.

:::

Nobody maintains a list of databases. Each run asks the server what exists and exports all of it, so
an organization created yesterday is in tonight's export. That needs root credentials, which is the
chart's default (`connection.authLevel: root`). A server without the databases in the chart's
`databases` list (`sibyl_auth/auth` and `sibyl_content/content`) is the wrong server or an empty
one, and fails the job before it writes anything.

### The Files of a Run

```text
/backups/sibyl-20261010023000/
  manifest.json
  sibyl_auth.auth.surql
  sibyl_content.content.surql
  org_0b8e5a3c1f2d4e6a9b7c8d9e0f1a2b3c.graph.surql
```

`manifest.json` lists every database with its file name, size, sha256, and row counts per table. It
also holds the SurrealDB version, the UTC time of the run, a `failures` list, and `organizations`,
the organizations that had no graph database at that moment. Sizes and checksums always describe the
unencrypted files.

- **The manifest is written last.** A directory without one belongs to a run that failed or was
  interrupted. A failing run removes its own directory, the next run removes any that is over a day
  old, and the restore drill skips them.
- **File names are `<namespace>.<database>.surql`** for plain names. Any other name gets a file-safe
  spelling and a digest, for example `legacy_tenant.graph.53081ce23912.surql` for `legacy-tenant`.
- **An organization without a graph is normal** until it first uses one, so it does not fail the
  export. The log names the first ten, the manifest all of them. If you changed
  `SIBYL_SURREAL_NAMESPACE_PREFIX` or `SIBYL_SURREAL_DATABASE`, set `export.organizationCheck` to
  match.

### When an Export Fails

One database that cannot be exported does not cost you the others. The job records it in `failures`
with a kind and a reason, exports and uploads the rest, and then fails. The restore drill fails on
such a run too, after it has restored everything else.

| Kind            | Cause                                                                                | What the job does                                                    |
| --------------- | ------------------------------------------------------------------------------------ | -------------------------------------------------------------------- |
| `deterministic` | A database name outside printable ASCII, which SurrealDB's HTTP headers cannot carry | Exits 111 and is not retried, because every attempt would fail alike |
| `transient`     | Anything else, such as a refused query or an export that timed out                   | Exits 1 and is retried, up to `export.backoffLimit` times            |

Each retry exports everything again into a new directory. A pod lost to a node drain or an eviction
is replaced without using up a retry. A server that hangs cannot block the next night's run: each
request ends after an hour (`jobDefaults.http.maxTimeSeconds`) and each job after six
(`export.activeDeadlineSeconds`).

### Encrypt and Upload

Two commands of yours run during an export. Each runs in `sh`:

| Value                       | Runs                                              | Reads                                                                                                  | Writes                           |
| --------------------------- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------ | -------------------------------- |
| `export.encryption.command` | Once per file, `manifest.json` last               | `$SIBYL_EXPORT_FILE`                                                                                   | `$SIBYL_EXPORT_ENCRYPTED_FILE`   |
| `export.syncCommand`        | Once, after the manifest is written and encrypted | The directory `$SIBYL_EXPORT_RUN_DIR`, and `export.destination.uri` as `$SIBYL_EXPORT_DESTINATION_URI` | To wherever you keep the backups |

- **Encryption needs `export.encryption.enabled: true`.** Each file is then exported to scratch
  space under `/tmp`, and only the encrypted file reaches the destination, under the same name. A
  command that fails, writes nothing, or copies the file unchanged stops the export.
- **Upload the manifest last,** as the [S3 example](#s3-example-with-irsa) does. A reader then never
  sees a manifest before its files.
- **The default ops image has the AWS CLI and no encryption tool.** Bring one with `opsImage`, for
  example an image built from `alpine/k8s` with `apk add age`, or mount it with
  `export.extraVolumes`.
- **Write the commands as plain shell.** The chart escapes every `$` for Kubernetes, so the shell
  gets exactly what is in your values.

The export never deletes old runs from a bucket or a volume you mount. Expire them there.

## Schedule Volume Snapshots

If your cluster has a `VolumeSnapshotClass` for the database's storage, the chart takes a snapshot
every night at 02:00 and keeps the newest seven:

```yaml
# values-surrealdb.yaml
snapshot:
  enabled: true
  volumeSnapshotClassName: premium-block-snapshots
  retention:
    enabled: true
    keep: 7
```

Snapshots depend on the storage provider and often live beside the original disk. They do not
replace exports.

## Restore Drill

A restore that nobody has rehearsed is not a backup strategy. The drill takes the newest export,
restores it into a scratch database, compares every table with the manifest, and fails when
something is missing. Keep it on for a production server, and send its failures to whoever is on
call:

```yaml
# values-surrealdb.yaml
restoreDrill:
  enabled: true
  source:
    path: /backups
  fixtureChecks:
    - namespace: sibyl_auth
      database: auth
      table: users
      minRows: 1
```

It runs every Sunday at 04:00. **Give it the exports:** `source.path` is an empty directory by
default. Fill it with `restoreDrill.fetchCommand`, as the [S3 example](#s3-example-with-irsa) does,
or mount the exports there: set `restoreDrill.workspace.emptyDir: false` and add the volume through
`restoreDrill.extraVolumes` and `restoreDrill.extraVolumeMounts`. The node also needs ephemeral disk
for a full copy of the data, because the scratch database lives under the pod's `/tmp`.

Run one now:

```bash
kubectl create job -n sibyl drill-now --from=cronjob/sibyl-surrealdb-restore-drill
kubectl logs -n sibyl job/drill-now -c restore-drill --follow --pod-running-timeout=5m
```

**Check:** the log lists each database as `restored <namespace>/<database>: <n> rows`, and ends with
the receipt as JSON between `SIBYL_RESTORE_RECEIPT_JSON_BEGIN` and `SIBYL_RESTORE_RECEIPT_JSON_END`.
The receipt names the export, its age, and the exported and restored rows of every table.

### What Makes the Drill Fail

- **The newest complete export is too old:** more than `restoreDrill.maxExportAgeHours` (36). A
  stalled export pipeline therefore pages you. `0` turns the check off.
- **A file is missing or altered,** by its size or sha256, or a database does not import.
- **A table is missing,** or was restored empty although it had rows.
- **A table lost too many rows:** more than 2 rows or 1%, whichever is larger. The export counts
  each table before and after it writes it, and the drill compares with the lower count, because
  Sibyl keeps writing meanwhile. Set the allowance with `restoreDrill.rowDrift.rows` and
  `restoreDrill.rowDrift.percent`. It applies to each table on its own.
- **An organization's graph is gone** although the export before this one had it. If the export
  could not list its organizations, any missing graph fails the drill, because a deleted
  organization then looks the same as a lost graph. Without an earlier manifest, the drill skips
  this check and says so. A loss that predates both exports goes unnoticed.
- **The export recorded failures,** or its manifest lacks a database from the chart's `databases`
  list.
- **A check of your own fails:** `restoreDrill.fixtureChecks` or the recall check.

A row that is deleted and created again during a long export can make a small table look emptied.
The drill reports every failing database, runs `restoreDrill.failureNotification.command`, and
exits. It makes one attempt, so one failing drill sends one notification.

### Drill One Particular Export

Set `restoreDrill.source.run` to the directory name, for example `sibyl-20261010023000`. A missing
or incomplete run fails the drill, and the age limit still applies. Leave the value empty for the
scheduled drill, so that it keeps checking fresh exports.

### Commands for Encrypted or Remote Exports

| Value                              | Runs                                     | Reads                                                                                                     | Writes                                      |
| ---------------------------------- | ---------------------------------------- | --------------------------------------------------------------------------------------------------------- | ------------------------------------------- |
| `restoreDrill.fetchCommand`        | Once, before the drill chooses an export | `$SIBYL_EXPORT_DESTINATION_URI`, `$SIBYL_EXPORT_FILE_PREFIX`, `$SIBYL_RESTORE_RUN` (empty for the newest) | Under `$SIBYL_RESTORE_SOURCE_PATH`          |
| `restoreDrill.decryption.command`  | Once per file, the manifest first        | `$SIBYL_RESTORE_ENCRYPTED_FILE`                                                                           | `$SIBYL_RESTORE_FILE`                       |
| `restoreDrill.recallCheck.command` | Once, after the databases passed         | A server you choose                                                                                       | JSON to `$SIBYL_RESTORE_RECALL_SAMPLE_PATH` |

- **Fetch the files first and the manifest last.** Also copy the manifest of the complete run before
  it to `$SIBYL_RESTORE_SOURCE_PATH/previous.json`, unchanged. The drill needs it to notice a lost
  graph, and decrypts it when necessary.
- **Decryption needs `restoreDrill.decryption.enabled: true`.** It writes to scratch space and never
  changes the files under `source.path`.
- **Directory names must match exactly:** `<filePrefix>-` and 14 digits. An export with the prefix
  `sibyl-staging` is never taken for one with the prefix `sibyl`.

The optional recall check searches for a memory you know. It passes when the file holds a non-empty
`query` and a `result_count` above zero:

```yaml
restoreDrill:
  recallCheck:
    enabled: true
    command: |
      pack="$(sibyl context "restore drill fixture memory" --json)"
      count="$(printf '%s\n' "$pack" | jq '.total_items')"
      printf '{"query":"restore drill fixture memory","result_count":%s}\n' "$count" \
        > "$SIBYL_RESTORE_RECALL_SAMPLE_PATH"
```

This example needs an `opsImage` of your own with the `sibyl` command, signed in to a server. It
asks that server, not the scratch database. To test the restored data itself, query the scratch
server from the command, or add `fixtureChecks`.

### Save the Receipt as Evidence

For an enterprise review, run this in a source checkout, with the name of the finished job:

```bash
moon run enterprise-readiness-evidence -- \
  --capture-kubernetes-restore-drill drill-now \
  --kubernetes-context <kubectl-context> \
  --kubernetes-namespace sibyl \
  --manual-captured-by "$(whoami)"
```

## S3 Example With IRSA

This setup exports daily to a versioned S3 bucket with age encryption, and runs a weekly drill that
fetches the newest complete run, decrypts it, and pages on failure. Both jobs run under one
ServiceAccount, so one IAM role covers them through IRSA (AWS's IAM roles for service accounts). S3
keeps `prod//run` and `prod/run` apart, so both commands drop a trailing slash from the destination
before they build a key.

```yaml
# The account of the chart's jobs, not the database's own.
serviceAccount:
  name: sibyl-surrealdb-jobs
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::111122223333:role/sibyl-surrealdb-backups

# alpine/k8s with `apk add --no-cache age`, built and pushed by you.
opsImage:
  repository: registry.example.com/sibyl-ops-age
  tag: "1.34.1-age"

export:
  enabled: true
  destination:
    uri: s3://example-sibyl-backups/prod
  encryption:
    enabled: true
    command: age -r "$AGE_RECIPIENT" -o "$SIBYL_EXPORT_ENCRYPTED_FILE" "$SIBYL_EXPORT_FILE"
  syncCommand: |
    dest="${SIBYL_EXPORT_DESTINATION_URI%/}"
    run="$(basename "$SIBYL_EXPORT_RUN_DIR")"
    aws s3 cp --recursive --exclude manifest.json "$SIBYL_EXPORT_RUN_DIR" "$dest/$run"
    aws s3 cp "$SIBYL_EXPORT_RUN_DIR/manifest.json" "$dest/$run/manifest.json"
  extraEnv:
    - name: AGE_RECIPIENT
      value: age1examplepublickey

restoreDrill:
  enabled: true
  maxExportAgeHours: 36
  fetchCommand: |
    selected=""
    dest="${SIBYL_EXPORT_DESTINATION_URI%/}"
    path="${dest#s3://}"
    bucket="${path%%/*}"
    prefix=""
    if [ "$path" != "$bucket" ]; then prefix="${path#*/}/"; fi
    listing="$(aws s3 ls "$dest/")"
    for run in $(printf '%s\n' "$listing" \
        | awk '$1 == "PRE" { sub("/$", "", $2); print $2 }' \
        | grep -E "^$SIBYL_EXPORT_FILE_PREFIX-[0-9]{14}$" | sort -r); do
      if [ -z "$selected" ] && [ -n "$SIBYL_RESTORE_RUN" ] && [ "$run" != "$SIBYL_RESTORE_RUN" ]; then
        continue
      fi
      key="${prefix}${run}/manifest.json"
      found="$(aws s3api list-objects-v2 --bucket "$bucket" --prefix "$key" \
        --max-keys 1 --query 'Contents[0].Key' --output text)"
      if [ "$found" = "$key" ]; then
        if [ -n "$selected" ]; then
          aws s3 cp "$dest/$run/manifest.json" "$SIBYL_RESTORE_SOURCE_PATH/previous.json"
          exit 0
        fi
        aws s3 cp --recursive --exclude manifest.json "$dest/$run" "$SIBYL_RESTORE_SOURCE_PATH/$run"
        aws s3 cp "$dest/$run/manifest.json" "$SIBYL_RESTORE_SOURCE_PATH/$run/manifest.json"
        selected="$run"
      fi
    done
    if [ -n "$selected" ]; then exit 0; fi
    echo "no complete export under $SIBYL_EXPORT_DESTINATION_URI" >&2
    exit 1
  decryption:
    enabled: true
    command: age -d -i /secrets/age/key.txt -o "$SIBYL_RESTORE_FILE" "$SIBYL_RESTORE_ENCRYPTED_FILE"
  failureNotification:
    command: curl -fsS -X POST "$PAGER_WEBHOOK_URL" -d '{"summary":"Sibyl restore drill failed"}'
  extraEnvFrom:
    - secretRef:
        name: sibyl-backup-pager
  extraVolumes:
    - name: age-identity
      secret:
        secretName: sibyl-backup-age-identity
  extraVolumeMounts:
    - name: age-identity
      mountPath: /secrets/age
      readOnly: true
```

The role needs to list the prefix and read and write objects under it:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::example-sibyl-backups",
      "Condition": { "StringLike": { "s3:prefix": ["prod/", "prod/*"] } }
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::example-sibyl-backups/prod/*"
    }
  ]
}
```

Three things around it:

- **The role's trust policy** names the account of the chart's jobs,
  `system:serviceaccount:sibyl:sibyl-surrealdb-jobs`.
- **Turn on versioning for the bucket,** so that an overwritten or deleted object keeps its previous
  version, and add a lifecycle rule that expires old runs and old versions on your schedule.
- **The export needs only the public age key.** Keep the private one in the secret the drill mounts,
  and somewhere a person can reach it during a restore.

## What an API Restore Does

- **The archive must belong to the organization you restore.** The import checks its files,
  checksums, and organization before it writes. It cannot move an organization's memory into another
  one. It accepts API backups and archives from `sibyld migrate export`, as they are: do not unpack
  or rename anything.
- **Nobody's password, session, API key, or signed-in machine comes back,** and neither do the
  scopes of API keys. The command reports the rows it skips for that reason. Invitations come back
  without a working link. On a new server, people with a local account set a password through a
  password reset.
- **On a new server, single sign-on makes new accounts.** The link between an account and the
  identity provider is not in the archive, so people who sign in that way start again without their
  private memories, roles in projects, and teams. Move such a server with
  [an export](#restore-an-export) or [a snapshot](#restore-a-volume-snapshot). On the server the
  backup came from, the links are still there and nothing is lost.
- **Deleted memory stays deleted.** An old backup cannot make memory readable that was deleted or
  hidden on the server since, not even when an entry with the same title was saved after that.
  Without `--clean`, that new entry stays. With `--clean`, it goes like everything that is newer
  than the backup. Links to a deleted entry stay out as well, and so does any link whose other end
  is neither in the backup nor on the server. The command reports the records it held back, so its
  counts can be lower than the archive's. When a newer version of an entry was deleted or hidden,
  `--clean` leaves that version on the server, still out of sight, so that the next restore knows of
  it too.
- **With `--clean`, edited entries go back to the backup's version.** That includes a status, a
  priority, tags, and other fields beside the text. After an edit nobody can open the facts and
  notes that were made from the earlier text. They go back with the entry, and those that only the
  edit closed open again. One that is hidden itself, or is also made from a memory that was hidden
  or deleted, stays closed. How often an entry was recalled since is no reason to replace it. An
  entry keeps the version it shows on the server if the one from the backup, or one between the two,
  was deleted or hidden by itself. The command reports that as `existing source preserved`.
- **Who can read an entry stays as it is on the server.** When an entry was moved to another
  project, person, or scope since the backup, or hidden, the import leaves the whole entry as it is
  and reports it. A task that was moved to another project therefore stays there with its current
  values. With `--clean`, the raw memories that such an entry was made from stay as well, also those
  that are newer than the backup, and so do the passages, facts, and links that were made from the
  entry. Only a link to something that the import deletes goes with it. If the backup has a later
  correction of one of the raw memories, it is applied. If one of them was revised since the backup,
  the other entries made from it stay at their current version too. If you want the backup's
  version, move the task back before you run the import. That is enough unless another entry that
  stays is made from the same revised memory. If the import brings a newer version of an entry than
  the server has, the entry also gets the readers that it has in the backup.
- **Without the graph, every entry on the server stays.** An import with `--clean` and
  `--skip-graph` therefore deletes none of the raw memories that the entries were made from. If the
  backup has a later correction of one, it is applied. With `--global-content-scope` that goes for
  the entries of every other organization, whose graphs are not in the archive.
- **Without the content, the raw memories stay.** That is an import with `--skip-content`, or
  `sibyld db restore`. If the raw memory of a restored entry was edited since the backup, nobody can
  open the entry at first. A job that runs every minute then gives it the memory's current text.
- **A shared copy stays open to the same people.** A copy that somebody edited since goes back to
  the backup's text with `--clean` or `sibyld db restore --overwrite`. The job that runs every
  minute then makes its passages, facts, and links again. Any other import leaves its text as it is.
  If it was shared in another way since, for example with other projects, the copy closes until
  somebody shares it again.
- **A backup can be restored after the embedding model or the vector size changed.** Search by
  meaning finds those entries again when the background job has made new vectors for them.
- **What the server recorded about its own work stays,** also with `--clean`: the answers to
  requests that a client may send again, who may read an artifact, evaluations, validations, and how
  far the dream job got. The import adds the records that are missing, and completes those that were
  finished only in the backup. If a memory was deleted since, the checks that the dream job made
  with it come back only as a note that they ran, and what it suggested because of them stays out.
  The same goes for a suggestion if the model answered this server differently, and a suggestion
  that was promoted here since stays promoted.
- **Rows written during the restore are kept.** `--clean` deletes only what it planned to delete.

Accounts, content, and graph are restored in that order. Content and graph are each checked in full
before anything is written, so an archive that conflicts with the server's current state is refused
with nothing changed. If a stage fails after it began, the stages before it stay written, and the
failed one leaves whole sources behind, never a row without its history. Then:

1. Keep the archive and the server as they are, and read which stage failed.
2. After a lost connection or a concurrent change, run the same import again. It recognizes what is
   already there and finishes the rest.
3. After a refusal, such as a row whose ID belongs to another organization on the server, correct
   the reported conflict first. The same import fails the same way until you do.
4. If the message says `expected a RELATION`, the server is 1.9.1 or older. Upgrade it, and then run
   the same import again. The archive is complete, and later versions restore it with its links.

### sibylnet Channels

A backup carries every message and thread of the organization's sibylnet channels, with their
original times, authors, and links. Agents continue to read where they left off, and settled threads
are not summarized again.

- **With `--clean`,** the channels return to the state in the backup, pins included. If someone
  posts while the restore runs, it stops before it deletes any message.
- **Without `--clean`,** everything posted since the backup is kept.
- **Backups with content format 2.3 or older** hold no channels, so restoring one leaves the
  channels as they are.
- **Importing a personal archive** into another organization does not bring its channels.

### Validation Receipts

A finished validation can exist only as an encrypted receipt, outside the database, when the
database could not store its result. A backup carries those receipts (content format 2.3 and later),
so a restore on a new server needs neither the old volume or bucket nor another call to the model
provider. The restore saves what they hold in the database.

::: warning Treat a backup as a secret

The archive contains the keys that decrypt its receipts, and it is not encrypted as a whole. Store
it encrypted.

:::

- **The archive lists each execution** under `validation_receipts.executions` as `journal`,
  `database`, `purged`, or `unresolved`. An unresolved one has no saved result: what the provider
  answered, and what it cost, may stay unknown. A restore does not run it again.
- **A backup fails when a validation finishes or is purged while it reads the receipts.** Make the
  backup again.
- **A restore writes no receipts.** It deletes one that is on the server only once its execution has
  an answer or has ended, or if its key is gone. A key that was erased on the server never comes
  back.
- **An answer that waits on the server outlives a restore.** If the same validation failed or never
  finished in the backup, the server's own run stays.

## Upgrading From 1.4.9 or Earlier

Two changes to exports need action before the upgrade:

- **Exports are directories with a manifest,** not flat files directly under `destination.path`.
  Point your retention and upload scripts at the directories. The drill ignores the old flat files,
  so make one new export before the first drill.
- **The encryption command must write to `$SIBYL_EXPORT_ENCRYPTED_FILE`.** An old command fails
  every export with `wrote nothing to $SIBYL_EXPORT_ENCRYPTED_FILE`, so you have no new backups
  until you change it:

```yaml
# 1.4.9: renames the file, which the drill can no longer find.
export:
  encryption:
    command:
      age -r "$AGE_RECIPIENT" -o "$SIBYL_EXPORT_FILE.age" "$SIBYL_EXPORT_FILE" && rm
      "$SIBYL_EXPORT_FILE"

# After 1.4.9: writes the encrypted file to the path the job gives it.
export:
  encryption:
    command: age -r "$AGE_RECIPIENT" -o "$SIBYL_EXPORT_ENCRYPTED_FILE" "$SIBYL_EXPORT_FILE"
```
