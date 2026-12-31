---
title: Run Sibyl on Kubernetes
description: From an empty namespace to a team signing in, with a check after every step
---

# Run Sibyl on Kubernetes

This page takes you from an empty namespace to a team that signs in to its own Sibyl server. The
seven steps use the two published Helm charts, and each one ends with a check. The
[options](#more-than-one-replica) after them add replicas, single sign-on, and your own secret
store.

The result is three pods: the database, the API, and the web app. Background jobs run inside the
API, so you need no Redis and no separate worker until you want
[more than one replica](#more-than-one-replica).

## What You Need

- **A cluster** with Kubernetes 1.29 or later and a default storage class that can create
  ReadWriteOnce volumes.
- **`kubectl` and Helm 3 or later,** pointed at that cluster.
- **An ingress controller,** a host name that points to it, and a TLS certificate. The examples use
  ingress-nginx, cert-manager, and `sibyl.example.com`. A [Gateway API](#route-with-the-gateway-api)
  controller works too.
- **API keys for the models:** by default Anthropic for language and OpenAI for embeddings. On AWS,
  [Amazon Bedrock](./helm-chart.md#amazon-bedrock) replaces both keys with an IAM role.

## 1. Create the Namespace and Secrets

```bash
kubectl create namespace sibyl

# The database's root password
kubectl create secret generic sibyl-surreal -n sibyl \
  --from-literal=password="$(openssl rand -hex 32)"

# Sibyl's signing key, its encryption key, and your model provider keys
kubectl create secret generic sibyl-secrets -n sibyl \
  --from-literal=SIBYL_JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=SIBYL_SETTINGS_KEY="$(openssl rand -hex 32)" \
  --from-literal=SIBYL_ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" \
  --from-literal=SIBYL_OPENAI_API_KEY="$OPENAI_API_KEY"
```

`SIBYL_JWT_SECRET` and `SIBYL_SETTINGS_KEY` are required: without either one, the pods do not start.

::: warning Keep a copy of `SIBYL_SETTINGS_KEY` outside the cluster

Provider keys saved in the web app are encrypted with it, and nothing can read them without it.
Print it with:

```bash
kubectl get secret sibyl-secrets -n sibyl -o jsonpath='{.data.SIBYL_SETTINGS_KEY}' | base64 -d
```

:::

**Check:** `kubectl get secrets -n sibyl` lists `sibyl-surreal` with 1 entry and `sibyl-secrets`
with 4.

## 2. Install the Database

The `sibyl-surrealdb` chart runs SurrealDB in one pod with its data on a persistent volume. It does
not create a root login, so this file gives the server and the chart's setup job the password from
step 1:

```yaml
# values-surrealdb.yaml
connection:
  existingSecret: sibyl-surreal

# The database pod's account already has the release's name, so the chart's
# jobs need another one.
serviceAccount:
  name: sibyl-surrealdb-jobs

surrealdb:
  persistence:
    size: 100Gi
    annotations:
      # Keeps the data if someone uninstalls the release.
      helm.sh/resource-policy: keep
  # Helm replaces lists, so the chart's own three entries are repeated here.
  podExtraEnv:
    - name: OTEL_EXPORTER_OTLP_ENDPOINT
      value: ""
    - name: OTEL_SERVICE_NAME
      value: sibyl-surrealdb
    - name: SURREAL_SURREALKV_ENABLE_VLOG
      value: "false"
    - name: SURREAL_USER
      value: root
    - name: SURREAL_PASS
      valueFrom:
        secretKeyRef:
          name: sibyl-surreal
          key: password
```

```bash
helm repo add sibyl https://raw.githubusercontent.com/hyperb1iss/sibyl/gh-pages
helm repo update

helm upgrade --install sibyl-surrealdb sibyl/sibyl-surrealdb \
  -n sibyl \
  -f values-surrealdb.yaml \
  --timeout 35m
```

The install ends with a setup job that waits up to 30 minutes for the database to be ready. Helm
gives up after 5 minutes unless you raise its timeout.

- **SurrealDB creates the root user on its first start with an empty store.** Changing the Secret
  later does not change the password of an existing store.
- **Without `connection.existingSecret`,** the chart's jobs read a Secret named
  `sibyl-surrealdb-root` (for this release name), which nothing creates. The setup job then cannot
  start.

**Check:** Helm prints `STATUS: deployed`, and the database is up:

```bash
kubectl rollout status deployment/sibyl-surrealdb -n sibyl
```

```text
deployment "sibyl-surrealdb" successfully rolled out
```

## 3. Create a Volume for Sibyl's Files

The API keeps two things outside the database: validation receipts (encrypted copies of finished
model results, held until the database has them) and the organizations' backup archives. Both go on
one volume:

```yaml
# receipts-pvc.yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: sibyl-validation-receipts
  namespace: sibyl
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 20Gi
```

```bash
kubectl apply -f receipts-pvc.yaml
```

A full volume stops validation, and the archives take most of the space, so
[size it](./helm-chart.md#sizing-a-claim) for the backups you keep. You can also keep both in S3:
see [Durable Validation Receipts](./helm-chart.md#durable-validation-receipts) and
[Backup Archives](./helm-chart.md#backup-archives).

**Check:** `kubectl get pvc -n sibyl` lists the claim. `Pending` is fine for now if your storage
class waits for the first pod that uses the volume.

## 4. Install Sibyl

```yaml
# values-sibyl.yaml
publicUrl: https://sibyl.example.com

backend:
  existingSecret: sibyl-secrets
  validationReceipts:
    existingClaim: sibyl-validation-receipts
  surreal:
    url: ws://sibyl-surrealdb:8000/rpc
    existingSecret: sibyl-surreal
```

`publicUrl` is the address people will open. Sign-in callbacks, reset links, and the setup command
for each machine are built from it.

```bash
helm upgrade --install sibyl sibyl/sibyl \
  -n sibyl \
  -f values-sibyl.yaml
```

The API creates and migrates the database schemas when it starts. There is no migration job to run.

**Check:** both deployments roll out, and the API says it is ready:

```bash
kubectl rollout status deployment/sibyl-backend -n sibyl --timeout=10m
kubectl rollout status deployment/sibyl-frontend -n sibyl

kubectl port-forward -n sibyl service/sibyl-backend 8334:3334 &
sleep 2
curl -s http://localhost:8334/api/health/ready
kill %1
```

The answer starts with `{"status":"ready"`. When it says `not_ready`, the entry with `"ready":false`
names the part that is missing. If a pod does not start, see
[Troubleshooting](./troubleshooting.md#kubernetes).

::: tip Will your team use single sign-on only?

Set it up now, before anyone can reach the server: follow [Single Sign-On](./single-sign-on.md),
then continue with step 5 and skip step 6. The first person who signs in as an owner completes the
setup.

:::

## 5. Open It to Your Network

Add the routes to `values-sibyl.yaml`:

```yaml
ingress:
  classic:
    enabled: true
    className: nginx
    annotations:
      cert-manager.io/cluster-issuer: letsencrypt-prod
      nginx.ingress.kubernetes.io/proxy-body-size: "100m"
      nginx.ingress.kubernetes.io/proxy-read-timeout: "300"
    tls:
      - secretName: sibyl-tls
        hosts:
          - sibyl.example.com
  hosts:
    - host: sibyl.example.com
      paths:
        - path: /api
          pathType: Prefix
          service: backend
        - path: /mcp
          pathType: Prefix
          service: backend
        # Sign-in for MCP clients that use OAuth.
        - path: /_oauth
          pathType: Prefix
          service: backend
        - path: /authorize
          pathType: Prefix
          service: backend
        - path: /token
          pathType: Prefix
          service: backend
        - path: /register
          pathType: Prefix
          service: backend
        - path: /.well-known/oauth-authorization-server
          pathType: Prefix
          service: backend
        - path: /.well-known/oauth-protected-resource
          pathType: Prefix
          service: backend
        # Everything else is the web app.
        - path: /
          pathType: Prefix
          service: frontend
```

::: danger Do step 6 right after this one

Until the first account exists, anyone who can reach the server can create it and become its owner.
If the address is public, let only your own address through the ingress until step 6 is done.

:::

Run the same `helm upgrade --install` command as in step 4.

**Check:** the API and the OAuth routes both answer with JSON, not with a web page:

```bash
curl -s https://sibyl.example.com/api/health
curl -s https://sibyl.example.com/.well-known/oauth-authorization-server
```

The first answer starts with `{"status":"healthy"`.

## 6. Create the Owner and the Team's Organization

1. Open `https://sibyl.example.com`. A new server shows its setup wizard.
2. Enter your name, email, and a password. The first account runs the server. The wizard asks for
   model provider keys first only when the Secret does not cover them.
3. Open **settings**, **organizations**, choose **new organization**, and name it after your team,
   for example Storefront.

Your account starts in a personal organization that belongs to you alone. The team works in the
shared one, so create it before anyone connects a machine: a new login lands in the team's
organization by itself when it is the only one.

**Check:** the setup is closed to everyone else:

```bash
curl -s https://sibyl.example.com/api/setup/status
```

The answer contains `"needs_setup":false` and `"setup_complete":true`.

## 7. Connect the First Machine

On your own computer:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

[`sibyl setup`](../cli/setup.md) signs you in through the browser and installs the Sibyl skill for
your coding agents.

**Check:** a memory you save comes back:

```bash
sibyl doctor
sibyl remember "Where our server runs" "Sibyl runs in the sibyl namespace of our cluster."
sibyl context "where does our server run" --all
```

`sibyl doctor` exits with 0 when the config, the server, your sign-in, and a test write all work.

Now [invite your team](../admin/inviting-users.md). Each person signs up with their invitation and
runs the same line. The web app shows it, with your address filled in, on its Connect card. Then
[give them write access](../admin/inviting-users.md#give-people-write-access-to-a-project) to the
projects they work on, because a new project is read-only for everybody but its creator and the
organization's owners and admins. People can also hand the setup to an agent with one sentence:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

That page, `/api/setup/connect`, and `/api/setup/agent.md` show only what anyone who reaches the
server can already see: its address, the oldest CLI version it accepts, and how to sign in.

## Before the Whole Team Relies on It

- **[Back up the database](../admin/backup-restore.md)** and try a restore. Neither chart schedules
  database exports until you turn them on.
- **[Tell Sibyl about your ingress](#client-addresses-behind-the-ingress).** Until you do, all users
  share one sign-in limit.
- **[Set up mail](./environment.md#email)** if people sign in with passwords. Without it, nobody
  gets a password-reset link.
- **[Watch the health checks and logs](./monitoring.md).**

### Client Addresses Behind the Ingress

Every request reaches the API from an ingress controller pod, so on its own the API sees one address
for all users. Sign-in allows five attempts per minute per address: the sixth attempt in a minute,
from anyone, locks everyone out. Name the controller's own address range, and Sibyl reads the real
client from `X-Forwarded-For`:

```yaml
backend:
  # A range only the ingress controller pods draw their addresses from.
  forwardedAllowIps: "10.250.0.0/28"
```

**Every trusted address must be a proxy, never something that could be a client.** A client inside a
trusted range can claim any address, which defeats the rate limits and the break-glass address list.
Never trust the cluster pod CIDR, node ranges, or the VPC CIDR.

Read [Trusted Proxies](./helm-chart.md#trusted-proxies) before you set the value. It explains how to
give the controller a range of its own, what to do with a load balancer in front of it, and how to
check the result.

## More Than One Replica

One API pod serves a team, but an upgrade interrupts it for as long as the pod takes to restart.
Running several needs two more things:

- **Redis or Valkey with a password.** It carries background jobs, locks, live updates between
  replicas, and shared rate limits. Neither chart installs it, and the `sibyl` chart does not render
  without its password.
- **Storage that pods on several nodes can use** for receipts and archives. The ReadWriteOnce claim
  from [step 3](#_3-create-a-volume-for-sibyl-s-files) can be attached to one node only, so a second
  pod elsewhere stays in `ContainerCreating`. Use a
  [ReadWriteMany claim](./helm-chart.md#shared-volume) or [S3](./helm-chart.md#amazon-s3). Receipts
  the old claim holds stay there; copy them over if you need them.

```bash
kubectl create secret generic sibyl-redis -n sibyl \
  --from-literal=password="$VALKEY_PASSWORD"
```

Merge these into the `values-sibyl.yaml` you have:

```yaml
# values-sibyl.yaml
coordinationBackend: redis

backend:
  replicaCount: 2
  validationReceipts:
    # The new ReadWriteMany claim
    existingClaim: sibyl-shared-files
  redis:
    host: valkey.sibyl.svc.cluster.local
    port: "6379"
    existingSecret: sibyl-redis
  pdb:
    enabled: true
  podAntiAffinity:
    enabled: true

frontend:
  replicaCount: 2
  pdb:
    enabled: true
  podAntiAffinity:
    enabled: true

# Runs the background jobs. The chart renders it only with Redis coordination.
worker:
  replicaCount: 2
  pdb:
    enabled: true
```

```bash
helm upgrade --install sibyl sibyl/sibyl \
  -n sibyl \
  -f values-sibyl.yaml
```

Every API and worker pod must hold the same `SIBYL_SETTINGS_KEY`, which the shared Secret takes care
of. A process with a different key refuses to start; to change the key on purpose, see
[the settings key](./environment.md#settings-key).

**Check:** `/api/health/ready` lists `coordination` with `"backend":"redis"`, and
`kubectl get pods -n sibyl` shows `sibyl-worker` pods running.

To scale with load, turn on [autoscaling](./helm-chart.md#autoscaling) for `backend`, `frontend`, or
`worker`. `kubectl scale` lasts only until the next `helm upgrade`, or until the autoscaler next
acts.

## Route With the Gateway API

Keep `ingress.hosts` from step 5 and replace `ingress.classic` with:

```yaml
ingress:
  gatewayApi:
    enabled: true
    parentRefs:
      - name: shared-gateway
        namespace: gateway-system
```

The chart then renders an HTTPRoute instead of an Ingress. TLS belongs to the Gateway.

To manage the routes yourself, let the chart write the manifest once and keep it in your own
repository:

```bash
helm template sibyl sibyl/sibyl -n sibyl -f values-sibyl.yaml \
  --show-only templates/ingress.yaml        # or templates/httproute.yaml
```

Send `/api`, `/mcp`, and the six sign-in paths from step 5 straight to the `sibyl-backend` service
on port 3334, never through the web app, and everything else to `sibyl-frontend` on port 3337.

## Secrets From a Secret Manager

The charts only name Secrets, so anything that creates them works. With the
[External Secrets Operator](https://external-secrets.io):

```yaml
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: sibyl-secrets
  namespace: sibyl
spec:
  refreshInterval: 1h
  secretStoreRef:
    name: vault-backend
    kind: SecretStore
  target:
    name: sibyl-secrets
  data:
    - secretKey: SIBYL_JWT_SECRET
      remoteRef:
        key: sibyl/jwt-secret
    - secretKey: SIBYL_SETTINGS_KEY
      remoteRef:
        key: sibyl/settings-key
    - secretKey: SIBYL_ANTHROPIC_API_KEY
      remoteRef:
        key: sibyl/anthropic-key
    - secretKey: SIBYL_OPENAI_API_KEY
      remoteRef:
        key: sibyl/openai-key
```

With Sealed Secrets, seal a manifest of the same Secret:

```bash
kubeseal --format=yaml < sibyl-secrets.yaml > sibyl-secrets-sealed.yaml
kubectl apply -f sibyl-secrets-sealed.yaml
```

Pods read these values when they start. After a change, restart them:

```bash
kubectl rollout restart deployment -n sibyl -l app.kubernetes.io/name=sibyl
```

## Use a SurrealDB You Already Run

Skip step 2 and point `backend.surreal.url` at your server. It needs:

- **SurrealDB 4.0.1** (`surrealdb/surrealdb:v4.0.1`), the one server release Sibyl supports. Pin
  that tag instead of following `latest`.
- **A `surrealkv:` store on a persistent volume,** and one server pod on it.
- **A root user,** set when the server first starts with `--user` and `--pass`, or `SURREAL_USER`
  and `SURREAL_PASS`.
- **A `ws://`, `wss://`, `http://`, or `https://` URL.** Prefer `ws://` or `wss://`: the first start
  after a move to SurrealDB 4 needs it, because rebuilding indexes can outlast the 30 second limit
  of an HTTP request. [SurrealDB URL Forms](./environment.md#surrealdb-url-forms) lists what the
  server refuses.

The standard image has no TiKV engine and refuses `tikv://`, so a replicated SurrealDB needs the
separate TiKV build, which Sibyl does not test.

A store that a 3.x server wrote needs a one-way conversion first. Follow the
[SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md#helm).

## IPv6-Only Clusters

On a cluster whose pods have only an IPv6 address, the kubelet probes each pod and Services route to
it over IPv6. The charts bind `0.0.0.0`, which is IPv4 only, so every probe is refused and no pod
turns Ready. Set the three bind addresses:

```yaml
# values-sibyl.yaml
backend:
  env:
    SIBYL_SERVER_HOST: "::"
frontend:
  env:
    HOSTNAME: "::"
```

```yaml
# values-surrealdb.yaml
surrealdb:
  args:
    - start
    - --bind
    - "[::]:8000"
```

The SurrealDB flag is needed because the upstream chart sets `SURREAL_BIND` to `0.0.0.0` in the
container environment, and the command-line flag outranks it. Pods reach each other by Service name
either way. Model providers and other IPv4-only endpoints need the cluster's own NAT64 and DNS64,
and `backend.forwardedAllowIps` takes the ingress pods' IPv6 range in place of an IPv4 one.

## Upgrade

[Back up](../admin/backup-restore.md) first: a new release can migrate the database schema when its
API starts.

```bash
helm repo update
helm upgrade sibyl sibyl/sibyl -n sibyl -f values-sibyl.yaml
kubectl rollout status deployment/sibyl-backend -n sibyl --timeout=10m
```

- **Pass every values file you installed with.** Helm starts from the chart's defaults and applies
  only the files you name, so one you leave out is undone.
- **The chart version decides the image version.** To see or choose one, use
  `helm search repo sibyl --versions` and `--version`.
- **If you pin the images,** change both tags in the same step, in your values file or with
  `--set backend.image.tag=1.11.0 --set frontend.image.tag=1.11.0`:

  ```yaml
  backend:
    image:
      tag: "1.11.0"
  frontend:
    image:
      tag: "1.11.0"
  ```

  The chart's [security contexts](./helm-chart.md#security-contexts) match its own images; older
  images run as other users.

- **A large database** can need more than ten minutes for its migration. Raise the
  [startup probe](./helm-chart.md#health-probes) first, or Kubernetes restarts the pod in the middle
  of it.

The old pods run beside the new ones for a while. With Redis, the old workers do only what the old
API gave them. The new workers do that as well, and an old API counts them as its own.

**With Redis, and from 1.8.0 or earlier, an edit can still wait in the queue** when the old API has
confirmed it. If that entry is changed through the new API meanwhile, the waiting edit comes too
late. An edit of a task can undo the newer one, and an entry that was deleted meanwhile can come
back. A save is left out, and the worker's log has the entry's ID in one of these lines:

- **`earlier_save_not_taken_over`:** the entry changed after this save. The line comes only if the
  save has another text than the entry. If it changed nothing but fields like the priority, the
  assignees, or the tags, it is left out without a line.
- **`create_entity_failed`:** the entry belongs to somebody else by now, or the database was away,
  and nothing tries the save again. For a save that the new API confirmed, the same line means that
  the entry is stored and its links or passages are missing.

To rule this out, [let the queue run empty](#let-the-queue-run-empty) before you upgrade.

To go back to the release before:

```bash
helm rollback sibyl -n sibyl
```

**With Redis, and back to 1.8.0 or earlier, [let the queue run empty](#let-the-queue-run-empty)
first.** A worker of these releases doesn't see the jobs that a later API gave out. The entries that
people saved are stored, but the links, passages, and vectors that belong to them would be missing,
and so would imports, backups, and what is read from sources.

`helm rollback` changes the pods and not the database. An older server may not run on a schema a
newer one migrated; in that case, restore the backup you took before the upgrade. Read
[Downgrades](./helm-chart.md#downgrades) before you roll back.

### Let the Queue Run Empty

With Redis, run this before you upgrade from 1.8.0 or earlier, or go back to one of these releases:

```bash
kubectl scale deployment/sibyl-backend -n sibyl --replicas=0
kubectl exec -n sibyl deployment/sibyl-worker -- sibyld worker --burst
kubectl scale deployment/sibyl-worker -n sibyl --replicas=0
```

The first command takes the server offline, so that no new job comes in, and the second returns when
no job is left. The third stops the workers. A later one that still runs beside an older server does
what that server asks for, but leaves the work that follows where the older workers don't look.

The second command also waits for jobs that another worker has begun. A worker that was killed, for
example because it ran out of memory, can't give its jobs back, so nobody takes them until its claim
runs out, which takes up to an hour. A worker that was stopped normally leaves no claim.

`helm upgrade` and `helm rollback` start both again. If you use autoscaling, they leave them at
zero, so scale them to one yourself.

## Uninstall

```bash
helm uninstall sibyl -n sibyl
```

This removes the API and the web app and keeps the database, the Secrets, and the receipts volume.
**The exception is `podSecurity.enforceRestricted: true`:** the namespace then belongs to the
release, and uninstalling deletes it with everything in it.

::: danger These delete the data

- With a chart up to 1.7.0, `helm uninstall sibyl-surrealdb -n sibyl` also deletes the database's
  volume claim, unless you set the `helm.sh/resource-policy: keep` annotation from step 2. Later
  charts keep the claim, but not after an
  [upgrade with `--reuse-values`](./helm-chart.md#database-server).
- `kubectl delete namespace sibyl` deletes every Secret and volume claim in it.

:::
