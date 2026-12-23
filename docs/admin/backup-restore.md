---
title: Backup And Restore
description: SurrealDB snapshots, logical exports, and restore drills
---

# Backup And Restore

There are three ways to back up a Sibyl deployment, and each restores something different:

- **Volume snapshots** copy the SurrealDB volume (its persistent volume claim, or PVC) through your
  storage provider. They are the fastest way back, and the only copy taken at one moment.
- **Logical exports** write every namespace and database on the SurrealDB server to files. They can
  be restored anywhere, and the restore drill checks them.
- **API backups** hold one organization in one archive, made from the web settings or on a schedule.
  They leave out passwords, sessions, and API keys. See
  [Restore an API backup](#restore-an-api-backup).

The `sibyl-surrealdb` chart (`charts/surrealdb`) provides the snapshot, export, and restore-drill
jobs. All three are off until you enable them. For a personal instance, see
[Run Sibyl for Yourself](../guide/self-hosting.md).

## Snapshot CronJob

Enable snapshots when your cluster has a `VolumeSnapshotClass` for the SurrealDB PVC:

```yaml
snapshot:
  enabled: true
  # Empty uses the PVC this chart created.
  persistentVolumeClaimName: ""
  volumeSnapshotClassName: premium-block-snapshots
  retention:
    enabled: true
    keep: 7
```

Snapshots are useful for fast rollback, but they are tied to the storage provider and do not replace
logical exports.

## Export CronJob

Enable the logical export and say where it goes:

```yaml
export:
  enabled: true
  destination:
    path: /backups
    uri: s3://example-sibyl-backups/prod
  syncCommand: "aws s3 sync /backups s3://example-sibyl-backups/prod"
```

::: warning Without storage, exports are deleted with the pod

By default `destination.path` is an empty directory that lasts only as long as the job's pod
(`export.workspace.emptyDir: true`). Keep the files in one of two ways: upload them with
`syncCommand`, or set `export.workspace.emptyDir: false` and mount a persistent volume at
`destination.path` through `export.extraVolumes` and `export.extraVolumeMounts`. `destination.uri`
alone copies nothing; it is only passed to your hooks.

:::

Each run asks the server what exists (`INFO FOR ROOT`, then `INFO FOR NS` for every namespace) and
exports every database it finds, so nobody maintains a list. An organization created yesterday is in
tonight's export. Discovery needs root credentials, which is the chart default
(`connection.authLevel: root`).

Discovery must also find something worth keeping. SurrealDB always has its own `main/main` database,
so that one does not count, and every entry in the chart's `databases` list (`sibyl_auth/auth` and
`sibyl_content/content` by default) must exist. An empty server, or the wrong one, fails the job
before it writes anything.

Every request is bounded by `jobDefaults.http.connectTimeoutSeconds` (10) and
`jobDefaults.http.maxTimeSeconds` (3600), and each Job by `activeDeadlineSeconds` (6 hours), so a
hung server cannot hold one run, and with it every later run under `concurrencyPolicy: Forbid`.

### What the export captures

Every database in every namespace that exists when the job runs:

- `sibyl_auth/auth`: users, organizations, memberships, API keys and other sign-in data.
- `sibyl_content/content`: crawled documents and chunks, raw captures, validation executions and the
  other content tables.
- `org_<uuid>/graph` for each organization: that organization's knowledge graph.
- Any other namespace on the server, including SurrealDB's empty `main/main` default.

Each file holds the database's tables, fields, indexes, analyzers and events along with its records.

The export does not capture:

- Validation receipt journal files. Completed validation receipts live outside SurrealDB, in the
  private receipt directory (`SIBYL_VALIDATION_RECEIPT_DIR`, the `validationReceipts` claim in the
  Sibyl chart) or in an S3 receipt store where the deployment uses one. A receipt the database could
  not retain exists only there. The API backup archive carries those receipts (see
  [Completed validation receipts](#completed-validation-receipts)), as does the bucket of an S3
  receipt store. The `.surql` export never contains them.
- Root and namespace definitions, such as root users and namespace-level users or accesses.
  Credentials come from your secret store.
- One consistent moment across databases. Each database is exported on its own, seconds apart, so a
  write that touches auth and a graph during the run can land in one file and not the other. Use PVC
  snapshots when you need every database at the same moment.

The API backup archive is written once to the deployment's archive store: an S3 prefix
(`SIBYL_BACKUP_ARCHIVE_URL`, the chart's `backend.backupArchives.url`) or a directory every API and
worker process mounts (`SIBYL_BACKUP_DIR`, default `~/.sibyl/backups`). The Sibyl chart keeps
archives on the validation receipts claim unless `backend.backupArchives` names a bucket or claim of
their own; see [Backup Archives](../deployment/helm-chart.md#backup-archives). Any API replica lists
and downloads an archive whichever process wrote it.

### Layout and manifest

Each run writes one directory:

```text
/backups/sibyl-20261010023000/
  manifest.json
  sibyl_auth.auth.surql
  sibyl_content.content.surql
  org_0b8e5a3c1f2d4e6a9b7c8d9e0f1a2b3c.graph.surql
```

`manifest.json` (format version 2) lists every database with its file name, byte size, sha256 and
per-table row counts, plus the SurrealDB server version, the UTC time of the run, and a `failures`
list whose entries carry a `kind` and a `reason`. The job writes it after every file, so a directory
without one belongs to a failed or interrupted run. A run that fails before its manifest removes its
own directory, the next run prunes any directory without a manifest that is over a day old, and the
restore drill skips them. Sizes and checksums describe the plaintext files.

A database whose names are plain identifiers is stored as `<namespace>.<database>.surql`. Any other
name SurrealDB allows, such as `legacy-tenant` or one with spaces or quotes, is exported too, under
a file-safe spelling plus a digest, for example `legacy_tenant.graph.53081ce23912.surql`, and the
drill restores it with the identifier escaped.

One database the job cannot export does not cost the others. A name outside printable ASCII (which
the `surreal-ns` and `surreal-db` headers cannot carry), a refused namespace listing, a refused row
count before or after the export, a failed or empty `/export`: each is recorded in the manifest's
`failures` with a kind and a reason, the rest of the run is exported and synced, and the job then
fails. The restore drill fails on a run with recorded failures as well, after restoring everything
else, and names each failure's kind.

The kind decides whether the Job tries again. A name the headers cannot carry is `deterministic`:
every attempt would record it again, so a run whose failures are all deterministic exits 111, and
the export Job's `podFailurePolicy` fails the Job at once. Every other recorded failure is
`transient`, such as a refused query or an `/export` that timed out or failed on the server. A run
with any transient failure exits 1 and is retried like an unreachable server or a timeout, up to
`export.backoffLimit`, and each retry exports everything again into a new run directory. A pod lost
to a node drain or eviction (the `DisruptionTarget` condition) is replaced without spending a retry,
for the export and for the restore drill. `podFailurePolicy` requires `restartPolicy: Never`, so
each retry starts from a fresh pod.

The chart requires Kubernetes 1.29 or later (`kubeVersion: ">=1.29.0-0"` in `Chart.yaml`): the
restore drill runs its scratch SurrealDB as a native sidecar, on by default from 1.29, and
`podFailurePolicy` needs 1.26. On an older cluster Helm refuses the install with that requirement
instead of failing later on a schema error.

The manifest's `organizations` entry lists organizations in the auth database that have no graph
database at export time, by organization ID and the `org_<uuid>/graph` it would live in. The export
still succeeds because a new organization has no graph until it first uses one. Only the expected
database counts, so an org namespace holding some other database is still listed. The job log names
the first ten and the count; the manifest and the restore drill's receipt carry the full list. Set
`export.organizationCheck` to match Sibyl's `SIBYL_SURREAL_NAMESPACE_PREFIX` and
`SIBYL_SURREAL_DATABASE` if you changed them; if the query fails, the entry records the error
instead.

### Encryption and sync hooks

`export.encryption.command` runs once per exported file, after the file's checksum is recorded, and
for `manifest.json` last. It runs in its own `sh -ec`, reads `$SIBYL_EXPORT_FILE`, and writes the
ciphertext to `$SIBYL_EXPORT_ENCRYPTED_FILE`. With encryption on, each export is written to scratch
space under `/tmp` first, so plaintext never reaches the destination, even when a hook fails. The
job then moves the ciphertext to the file's final name, so names never change and the drill finds
encrypted runs by `manifest.json` like any other. A hook that fails, writes nothing, or writes the
plaintext unchanged stops the export. The manifest's sizes and checksums stay those of the
plaintext, and the drill checks them after decrypting, so a decrypt step that returns the wrong
bytes fails the drill too.

`export.syncCommand` runs once after the manifest is encrypted, with the run directory in
`$SIBYL_EXPORT_RUN_DIR` and `export.destination.uri` in `$SIBYL_EXPORT_DESTINATION_URI`. Upload the
manifest last, as the [S3 example](#s3-example-with-irsa) does, so a reader never sees a manifest
before its files.

The ops image ships the AWS CLI but no encryption tool. Bring one through `opsImage`, such as an
image built from `alpine/k8s` with `apk add age`, or through `export.extraVolumes`.

Write hooks as plain shell. The kubelet expands `$(NAME)` and collapses `$$` in container args and
env values, so the chart doubles every `$` in a hook when it renders, and the hook reaches the shell
exactly as written in your values.

### Upgrading from 1.4.9 or earlier

Two export changes need action before the upgrade:

- Exports moved from flat files, `<filePrefix>-<namespace>-<database>-<timestamp>.surql` directly
  under `destination.path`, to one run directory per export with a manifest. Point retention and
  sync scripts at the run directories. The drill ignores the old flat files, so take one new export
  before the first drill after upgrading.
- The encryption hook contract changed. A 1.4.9 command that encrypted `$SIBYL_EXPORT_FILE` however
  it liked now fails every export with `wrote nothing to $SIBYL_EXPORT_ENCRYPTED_FILE`, so every
  encrypting deployment stops getting backups until the command is rewritten:

```yaml
# Before (1.4.9): renames the file, which the drill can no longer find.
export:
  encryption:
    command:
      age -r "$AGE_RECIPIENT" -o "$SIBYL_EXPORT_FILE.age" "$SIBYL_EXPORT_FILE" && rm
      "$SIBYL_EXPORT_FILE"

# After: write the ciphertext to the path the job gives you.
export:
  encryption:
    command: age -r "$AGE_RECIPIENT" -o "$SIBYL_EXPORT_ENCRYPTED_FILE" "$SIBYL_EXPORT_FILE"
```

## Restore Drill

The restore drill runs `restoreDrill.fetchCommand` when one is set, then picks the newest run
directory under `source.path` that has a `manifest.json`. Only exact `<filePrefix>-<14 digits>`
names count, so a sibling prefix such as `sibyl-staging-...` never matches `sibyl`, and every newer
run without a manifest is logged as skipped. The manifest must list the chart's `databases` entries.
The drill fails when the run is older than `restoreDrill.maxExportAgeHours` (36 by default, `0`
turns the check off), so a stalled export pipeline pages instead of the drill passing on the last
run that completed. With `restoreDrill.decryption.enabled`, it decrypts the manifest and then each
file into scratch space, one file at a time, and never modifies the files under `source.path`.

For a one-off drill set `restoreDrill.source.run` to the exact directory name, for example
`sibyl-20261010023000`. A missing or incomplete run fails the drill. The age check still applies.
Keep the scheduled drill's run empty so it continues to check fresh exports.

The drill checks each organization listed without a graph against the preceding complete manifest's
database inventory. It fails if that namespace and database previously existed. When the export
could not query its organizations, the drill compares the two inventories instead. It fails if an
organization graph is gone, because it cannot tell a deleted organization from a lost graph. With no
earlier manifest the drill logs that it skipped comparison. A loss that predates both exports can go
undetected, particularly when exports run more frequently than drills.

The drill checks every plaintext file's size and sha256 against the manifest and imports every
database into a scratch SurrealDB sidecar, the `databases` entries STRICT as the bootstrap Job
defines them in production. It then counts the rows in every table and compares them with the counts
the export recorded.

The export counts each table twice, just before and just after its `/export` streams, and records
both (`tables` and `tables_after` in the manifest, `exported` and `exported_after` in the receipt).
The snapshot lies between the two counts, so the drill judges each table against the lower one. A
database fails when its file is missing or altered, when the import is refused, when a table that
still existed after the export is missing, or when any table restores more than
`max(restoreDrill.rowDrift.rows, restoreDrill.rowDrift.percent% of the lower count)` fewer rows (2
rows and 1% by default). The allowance applies to each table on its own, so one emptied table cannot
hide behind the others.

A table restored empty fails whatever its size when both counts saw rows. Sibyl hard-deletes rows
from small tables such as `user_sessions`, `device_authorization_requests`,
`organization_invitations` and `telemetry_rollups`, and a long content export can stream for minutes
after its first count, so a table can legitimately empty during the export window; then the second
count is zero and the drill does not page. A row that is deleted and re-created while its own
database streams can still make a table look emptied. Manifests written before the second count
existed are judged by the first count alone.

The drill reports every failing database and every failure the export recorded, runs
`failureNotification.command`, and exits non-zero. It makes one attempt
(`restoreDrill.backoffLimit: 0`), so one failing drill sends one notification.

After the databases pass, the drill runs the configured fixture checks and the optional recall
check. It writes a structured receipt to disk and emits the same JSON between
`SIBYL_RESTORE_RECEIPT_JSON_BEGIN` / `SIBYL_RESTORE_RECEIPT_JSON_END` markers in the job logs. The
receipt names the manifest it restored, its age and the age limit, and whether it was decrypted, and
lists every database with its exported and restored row counts per table.

```yaml
restoreDrill:
  enabled: true
  source:
    path: /backups
  fixtureChecks:
    - namespace: sibyl_auth
      database: auth
      table: users
      minRows: 1
  receipt:
    path: /tmp/restore-drill-receipt.json
```

The drill reads `source.path`, which defaults to an empty `emptyDir`. Fill it with `fetchCommand`,
or mount the export destination there: set `restoreDrill.workspace.emptyDir: false` and add the
volume through `restoreDrill.extraVolumes` and `restoreDrill.extraVolumeMounts`.

`restoreDrill.fetchCommand` runs once, in its own `sh -ec`, before the drill picks a run. It sees
`$SIBYL_RESTORE_SOURCE_PATH`, `$SIBYL_EXPORT_DESTINATION_URI` and `$SIBYL_EXPORT_FILE_PREFIX`. Copy
the run named by `$SIBYL_RESTORE_RUN`, or the newest complete run when empty. Copy files first and
the manifest last. Copy the preceding complete manifest to
`$SIBYL_RESTORE_SOURCE_PATH/previous.json` as well, so the drill can compare the two. Leave it as
stored: the drill decrypts it only when it is not already plaintext. The drill deletes any
`previous.json` already there before it runs the command, so reused staging cannot supply a stale
one. `restoreDrill.decryption.command` mirrors the export hook: it runs once per file, manifest
first, reads `$SIBYL_RESTORE_ENCRYPTED_FILE`, and writes the plaintext to `$SIBYL_RESTORE_FILE`.

The scratch server keeps its copy with SurrealKV under the pod's `/tmp` emptyDir
(`restoreDrill.restore.path`), so the node needs ephemeral disk for a full copy of the data.

The optional recall check runs a command of yours that searches for a known memory and writes the
result as JSON to `$SIBYL_RESTORE_RECALL_SAMPLE_PATH`:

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

The drill passes this check when the file holds a non-empty `query` and a `result_count` above zero.
The ops image has no `sibyl` command, so this example needs an `opsImage` of your own that includes
the CLI and is signed in to a server. It also asks that server, not the scratch database the drill
restored. To test the restored data itself, query the scratch server from the command, or add
`fixtureChecks`.

A restore process that has not been rehearsed is not a backup strategy. Keep the weekly drill
enabled for production and page on failure.

To save a completed drill's receipt as evidence for an enterprise review, run this in a source
checkout with the name of the finished Job:

```bash
moon run enterprise-readiness-evidence -- \
  --capture-kubernetes-restore-drill sibyl-surrealdb-restore-drill-manual \
  --kubernetes-context <kubectl-context> \
  --kubernetes-namespace sibyl \
  --manual-captured-by "$(whoami)"
```

## S3 Example With IRSA

This setup exports daily to a versioned S3 bucket with age encryption, and runs a weekly drill that
fetches the newest complete run, decrypts it, and pages on failure. Both jobs run under the chart's
ServiceAccount, so one IAM role through IRSA covers them. S3 keeps `prod//run` and `prod/run` apart,
so both hooks drop a trailing slash from the destination before they build a key.

```yaml
serviceAccount:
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

Enable versioning on the bucket so an overwritten or deleted object keeps its previous version, and
add a lifecycle rule that expires old runs and noncurrent versions on your retention schedule; the
export never deletes anything. The export needs only the age public key. Keep the identity in the
secret the drill mounts and wherever a restore operator can reach it.

## Manual Restore

1. Stop writes: scale the Sibyl backend and worker to zero.
2. Choose a snapshot, or an export run directory that has a `manifest.json`.
3. Restore storage from a PVC snapshot, or start a fresh SurrealDB server and import every database
   the manifest lists (below).
4. Run fixture checks and a sampled recall query.
5. Point Sibyl at the restored endpoint. Keep the same `SIBYL_SETTINGS_KEY`, or the provider keys
   stored in the database cannot be read.
6. Start the backend and worker again once the checks pass.

To import an export run into a fresh server, decrypt every file first if the run is encrypted (the
manifest's checksums describe the plaintext), check the files against the manifest, then define each
namespace and database, quoted, before importing its file. `/sql` answers HTTP 200 with a status per
statement, so its `jq` check is what catches a refused statement. `/import` answers HTTP 422 on
SurrealDB 4.0 when any statement fails, with only the failed statements in the body, after applying
every statement that did succeed. The loop keeps that body so a failure names its statements, and
stops there: remove that database (`REMOVE DATABASE`) and import its file again rather than
importing over a partial copy. The last statement puts STRICT back:

```bash
set -euo pipefail
run=/backups/sibyl-20261010023000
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

STRICT belongs to the database definition, which a database export does not carry, so an imported
database comes back non-strict. `DEFINE DATABASE OVERWRITE ... STRICT` restores it and keeps the
rows; add any other entries from your `databases` value, or run `helm upgrade` on the surrealdb
chart so its strict-bootstrap hook does the same. If the manifest lists `failures`, those databases
are not in the run; a newer run from the Job's retry may hold them, or recover them from a PVC
snapshot or an older run.

A logical restore also replays the `raw_captures` changefeed once. The import lands as a single
change set with a newer versionstamp, so Sibyl's enrichment runs again for every imported capture
after the restored server comes back.

Record the restore receipt: export run, snapshot name, fixture counts, sampled query, operator, and
timestamp.

## What To Keep

- Daily logical exports, each a complete run directory with its manifest.
- Daily PVC snapshots when the storage driver supports them.
- Weekly restore-drill receipts.
- API backup archives, which carry validation receipts the export cannot.
- The exact chart and image versions used for the backup and restore.
- The secret-store version or sealed secret revision needed to decrypt settings.

## Restore an API backup

A backup downloaded from the web settings or `/api/backups/{id}/download` contains `metadata.json`
and JSON files for the organization's accounts, content and graph. Any API replica serves the
download. With archives in S3, an operator holding read access to the prefix can also fetch
`sibyl_<backup id>.tar.gz` from the bucket directly. The migration CLI accepts this version 2.0
backup format directly, as well as its own manifest archives. Do not unpack or rename the metadata
file.

Stop the backend and worker, and give `sibyld` the destination server's settings: the same
`SIBYL_SURREAL_*` values, and the same validation receipt store. Check the archive, then review the
restore without writing anything, then run it:

```bash
# 1. Verify the archive's files, checksums, and organization.
sibyld migrate check ./sibyl_backup.tar.gz

# 2. Print what the restore would do.
sibyld migrate import ./sibyl_backup.tar.gz \
  --source-type surreal-archive --target-mode surreal \
  --org-id YOUR_ORGANIZATION_UUID --clean --dry-run

# 3. Restore.
sibyld migrate import ./sibyl_backup.tar.gz \
  --source-type surreal-archive --target-mode surreal \
  --org-id YOUR_ORGANIZATION_UUID --clean
```

::: danger `--clean` deletes the organization's current data

With `--clean`, the import first removes what the destination holds for that organization. Anything
newer than the backup is lost, and so are the organization's API keys, sessions, and audit log. The
backup cannot bring the API keys and sessions back, so clients need new keys and everyone signs in
again. Take a fresh backup of the destination first. Without `--clean`, the archive is merged into
what is there.

:::

The import verifies the archive's file list, checksums and organization before it writes. The
organization must be the one the backup came from; this command does not move protected memory into
another organization.

An organization backup excludes reusable authentication secrets. Restoring one does not restore
passwords, sessions, API keys, device authorizations or API key scope grants. The command reports
the rows it skips for that reason, including rows from older backups. Invitations are restored
without their tokens, so their links no longer work. On a new server, people with local accounts set
a password through a password reset. Memory that was deleted or hidden at the destination stays that
way: an older backup cannot make it readable again. The command reports the records it held back, so
its output can list fewer rows than the archive.

Accounts, content and graph are restored in that order, as separate stages. If one fails, the stages
before it stay written. Keep the archive and the destination as they are, read which stage failed,
and run the import again only after you correct the cause. The loader accepts only Sibyl archives
and API backups; it does not read raw database dumps or archives from other memory systems.

The content and graph stages each plan before they write, then write in bounded transactions, so no
request or transaction grows with the organization. An archive the destination refuses from its
current state (a foreign record at a source's key, a row whose identity another organization holds,
a row that conflicts with retained operation, validation or dream history, a row that would
duplicate a destination row on any unique index, a relationship or mention whose endpoint is
missing) fails before anything is written. Raw captures land before the auxiliary rows that refer to
them, and the validation and dream checks that read those captures run as their rows are written.
The graph stage writes entities with their source history, then episodes, relationships and
mentions. A clean restore deletes only the rows it planned to delete, so a row written in the
destination after planning is kept.

A failure partway leaves whole sources behind, never a row without its history. After a lost
connection or a concurrent change, running the same import again finishes the restore: sources
already restored are recognized and skipped. A refusal partway, such as a validation record whose
source the destination revoked, repeats until the reported conflict is resolved.

### sibylnet channel history

Content archive 2.4 carries every sibylnet message and thread of the organization, verbatim: ids,
times to the nanosecond, authors, project pins, decision links and each thread's distillation
watermark. A restore brings them back unchanged, so cursors agents hold keep reading where they left
off and settled threads are not distilled again. A merge restore keeps anything posted since the
backup and never moves a thread's distillation back or changes its project pin; each thread is
recounted from the messages it then holds. A clean restore of a 2.4 archive returns the
organization's channels, pins included, to the archive's moment. One that is refused partway, for
instance by a post landing while it runs, is refused before it deletes any message, so the channels
stay exactly as they were. An older archive has no channel history to restore, so restoring one,
clean or not, leaves the channels as they are. Importing a personal archive into another
organization does not bring channel history across; it stays in the source organization's backups.

### Completed validation receipts

Content archive 2.3 includes encrypted completion receipts for the archived validation executions. A
completed validation can remain in its private journal when the database cannot retain its result.
Public backup and import preserve those ciphertext bytes, so recovery on a fresh host does not
require the old receipt volume or bucket, or another provider request. Import publishes into
whichever receipt store the destination server is configured with, so a backup from a volume
deployment restores pending receipts into S3 and the reverse.

The `validation_receipts.executions` inventory identifies each execution as `journal`, `database`,
`purged`, or `unresolved`. An unresolved execution has no retained completed result in that
snapshot. Its provider outcome and cost may remain unknown; restoring the archive does not authorize
redispatch.

Export fails if execution history changes while receipts are captured. Retry the backup after the
concurrent completion or purge settles. Import authenticates receipt bytes against the archived
request and key before any content writes. Existing destination history, source revocation, and
purge rules still apply. Older content archives remain supported but cannot supply omitted journal
files.

Receipts are published privately and create-only before the content writes. If those writes fail,
ciphertext may remain without an authorized execution row. Preserve the failed archive and the
receipt directory or bucket, then retry the same import after resolving the reported conflict.
Import never replaces conflicting receipt bytes or restores an erased recovery key over current
destination history.

Protect the complete backup as secret material: the content payload includes the recovery keys
needed to decrypt its receipts. The archive is not encrypted as a whole. Continue using encrypted
backup storage and the configured private receipt store. Like the logical export, an API backup does
not capture all databases at one moment.
