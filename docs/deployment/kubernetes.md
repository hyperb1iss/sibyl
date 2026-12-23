# Production Kubernetes Deployment

Deploy Sibyl to a production Kubernetes cluster using Helm.
[Installing Sibyl](../admin/installing.md) adds single sign-on and first-owner setup, and the
[Helm chart reference](helm-chart.md) covers every value.

## Prerequisites

- A Kubernetes cluster. The `sibyl-surrealdb` chart needs 1.29 or later.
- `kubectl` configured for your cluster
- Helm 3
- A **SurrealDB** 4.0.1 server, from the `sibyl-surrealdb` chart or one you run elsewhere
- Valkey or Redis, for the multi-replica setup on this page

## Architecture Overview

```
+---------------------------- Production Cluster -----------------------------+
|                                                                              |
|  +------------------+     +------------------+     +------------------+      |
|  |  Ingress/Gateway |     |    Backend (n)   |     |   Frontend (n)   |      |
|  |                  |---->|    HPA: 2-10     |     |   HPA: 2-10      |      |
|  +------------------+     +--------+---------+     +------------------+      |
|                                    |                                         |
|                          +---------+--------+                                |
|                          |    Worker (n)    |                                |
|                          |    HPA: 1-5      |                                |
|                          +------------------+                                |
|                                                                              |
+------------------------------------------------------------------------------+
                                    |
                         +----------+-----------+
                         |      SurrealDB       |
                         | graph + content +    |
                         | auth (unified)       |
                         +----------------------+
```

SurrealDB is the only data store. See [Storage Modes](../guide/storage-modes.md) for connection
options.

## Quick Start

Before installing, create the `sibyl-validation-receipts` persistent claim. The API and the worker
both mount it. It holds validation receipts (encrypted copies of finished model results, kept until
the database has them) and, in its `backups` directory, the organization backup archives. Replicas
on more than one node need ReadWriteMany storage. To keep receipts in S3 instead, see
[Durable Validation Receipts](helm-chart.md#durable-validation-receipts), and give backup archives a
bucket prefix or a claim of their own ([Backup Archives](helm-chart.md#backup-archives)).

```bash
# Add namespace
kubectl create namespace sibyl

# Create secrets
kubectl create secret generic sibyl-secrets -n sibyl \
  --from-literal=SIBYL_JWT_SECRET=$(openssl rand -hex 32) \
  --from-literal=SIBYL_SETTINGS_KEY=$(openssl rand -base64 32 | tr '+/' '-_') \
  --from-literal=SIBYL_OPENAI_API_KEY=sk-... \
  --from-literal=SIBYL_ANTHROPIC_API_KEY=sk-ant-...

kubectl create secret generic sibyl-surreal -n sibyl \
  --from-literal=password=<your-surreal-password>

kubectl create secret generic sibyl-redis -n sibyl \
  --from-literal=password=<your-valkey-password>

# Install with Helm from the published repository
helm repo add sibyl https://raw.githubusercontent.com/hyperb1iss/sibyl/gh-pages
helm repo update

helm upgrade --install sibyl sibyl/sibyl \
  -n sibyl \
  -f values-production.yaml
```

No SurrealDB yet? [Install it with the chart](#install-surrealdb-with-the-chart) before this last
command.

Installing from a source checkout works the same way with the local chart path: replace
`sibyl/sibyl` with `./charts/sibyl`.

`SIBYL_JWT_SECRET` and `SIBYL_SETTINGS_KEY` are required: without either key in the Secret, the pods
do not start. Keep a copy of `SIBYL_SETTINGS_KEY` somewhere safe. Provider keys saved in the web app
are encrypted with it and cannot be read without it.

## Values Configuration

Create a `values-production.yaml`:

```yaml
publicUrl: "https://sibyl.example.com"

# Redis coordination: needed for more than one backend pod or a separate worker
coordinationBackend: "redis"

backend:
  replicaCount: 2

  image:
    repository: ghcr.io/hyperb1iss/sibyl-api
    tag: "1.6.0"
    pullPolicy: Always

  # Reference pre-created secrets
  existingSecret: sibyl-secrets
  validationReceipts:
    existingClaim: sibyl-validation-receipts
    # Or keep receipts in S3 and leave existingClaim empty:
    # url: "s3://sibyl-receipts/prod?region=us-west-2"
  # Archives default to the receipts claim; with receipts in S3:
  # backupArchives:
  #   url: "s3://sibyl-backups/prod?region=us-west-2"
  # Only the ingress controller pods' own range, so logins key on each user's
  # address. Never the pod CIDR; see "Client Addresses Behind the Ingress".
  forwardedAllowIps: "10.250.0.0/28"

  # SurrealDB connection
  surreal:
    url: "ws://your-surrealdb.example.com:8000/rpc"
    username: "root"
    existingSecret: sibyl-surreal
    namespacePrefix: "org_"
    database: "graph"

  # Valkey/Redis coordination for multi-replica deployments
  redis:
    host: "valkey.example.svc.cluster.local"
    port: "6379"
    jobsDb: "1"
    rateLimitDb: "4"
    existingSecret: sibyl-redis
    secretKey: password

  env:
    SIBYL_SERVER_HOST: "0.0.0.0"
    SIBYL_SERVER_PORT: "3334"
    SIBYL_ENVIRONMENT: "production"
    SIBYL_LLM_PROVIDER: "anthropic"
    SIBYL_LLM_MODEL: "claude-haiku-5-5"

  # Enable autoscaling
  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 10
    targetCPUUtilizationPercentage: 70
    targetMemoryUtilizationPercentage: 80

  # Enable PodDisruptionBudget
  pdb:
    enabled: true
    minAvailable: 1

  # Spread pods across nodes
  podAntiAffinity:
    enabled: true
    type: soft
    topologyKey: kubernetes.io/hostname

  resources:
    limits:
      cpu: 2000m
      memory: 2Gi
    requests:
      cpu: 500m
      memory: 512Mi

frontend:
  enabled: true
  replicaCount: 2

  image:
    repository: ghcr.io/hyperb1iss/sibyl-web
    tag: "1.6.0"

  apiUrl: "http://sibyl-backend:3334/api"

  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 10

  pdb:
    enabled: true
    minAvailable: 1

worker:
  enabled: true
  replicaCount: 2

  autoscaling:
    enabled: true
    minReplicas: 1
    maxReplicas: 5

  pdb:
    enabled: true
    minAvailable: 1

# Ingress (adjust for your ingress controller)
# ingress.hosts is the shared route table. Enable ingress.classic for a classic
# networking.k8s.io/v1 Ingress, or ingress.gatewayApi for a Gateway API HTTPRoute.
ingress:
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
        - path: /
          pathType: Prefix
          service: frontend
  # Classic Ingress (NGINX and similar):
  classic:
    enabled: true
    className: "nginx"
    annotations:
      cert-manager.io/cluster-issuer: "letsencrypt-prod"
    tls:
      - secretName: sibyl-tls
        hosts:
          - sibyl.example.com
  # Gateway API HTTPRoute: enable this instead of classic.
  gatewayApi:
    enabled: false
    parentRefs:
      - name: shared-gateway
        namespace: gateway-system
```

## Database Setup

### SurrealDB Requirements

- SurrealDB 4.0.1 (`surrealdb/surrealdb:v4.0.1`), the one server release Sibyl supports. Pin that
  tag for production instead of floating on `latest`.
- A single SurrealDB pod with its store on a persistent volume (`surrealkv:/data/db`)
- A root user, set when the server first starts (`--user` / `--pass`, or `SURREAL_USER` /
  `SURREAL_PASS`)
- Backups you set up yourself: see [Backup and Restore](../admin/backup-restore.md)

The `sibyl-surrealdb` chart (`charts/surrealdb` in a checkout) runs that setup: one pod, `Recreate`
rollouts, a PVC the kubelet hands to the image's 65532 group (`fsGroup: 65532`), readiness on
`/ready`, and a liveness delay that covers the one start that converts a 3.x store. It does not
create a root password; see [SurrealDB Values](../admin/installing.md#surrealdb-values). Moving a
store a 3.x server wrote is a one-way conversion; follow the
[SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md#helm) runbook.

The standard 4.0 image has no TiKV engine and refuses `tikv://` ("not enabled in this build"), so a
replicated SurrealDB needs the separate TiKV build of the server, which Sibyl does not test. Either
way, the store path configures the SurrealDB server only. Point Sibyl's `backend.surreal.url` at
that server with a `ws://`, `wss://`, `http://`, or `https://` URL; the first start after a move to
SurrealDB 4 needs `ws://` or `wss://`, because rebuilding indexes can outlast the HTTP transport's
30 s limit. The backend rejects `rocksdb://` and `tikv://` at startup, and `surrealkv://` would open
an embedded store inside the backend instead of reaching the server; the embedded forms have their
own rules and are not meant for a cluster (see
[SurrealDB URL forms](./environment.md#surrealdb-url-forms)).

### Install SurrealDB With The Chart

The published `sibyl-surrealdb` chart needs a root login. Its defaults start the server with
authentication on and no root user, so give the server and the chart's setup job the same secret.
This file uses the `sibyl-surreal` secret from the [Quick Start](#quick-start):

```yaml
# values-surrealdb.yaml
connection:
  existingSecret: sibyl-surreal

surrealdb:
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

Install it after creating the namespace and the secret, and before Sibyl:

```bash
helm upgrade --install sibyl-surrealdb sibyl/sibyl-surrealdb \
  -n sibyl \
  -f values-surrealdb.yaml \
  --timeout 35m
```

The install ends with a setup job that waits up to 30 minutes for the database to be ready. Helm
gives up after 5 minutes unless you raise its timeout.

Then set `backend.surreal.url` to `ws://sibyl-surrealdb:8000/rpc` in Sibyl's values.

### Coordination Requirements

Set `coordinationBackend: "redis"` when you run more than one backend pod or a separate worker.
Valkey or Redis then carries background jobs, distributed locks, live updates between replicas, and
shared rate limits.

## Secrets Management

### Option 1: Kubernetes Secrets

```bash
# Create from literal values
kubectl create secret generic sibyl-secrets -n sibyl \
  --from-literal=SIBYL_JWT_SECRET=$(openssl rand -hex 32) \
  --from-literal=SIBYL_SETTINGS_KEY=$(openssl rand -base64 32 | tr '+/' '-_') \
  --from-literal=SIBYL_OPENAI_API_KEY=sk-... \
  --from-literal=SIBYL_ANTHROPIC_API_KEY=sk-ant-...
```

On AWS with the `bedrock` provider, leave the two provider keys out. Claude and Cohere embeddings
then authenticate through the service account's IAM role; see
[Amazon Bedrock](./helm-chart.md#amazon-bedrock) in the Helm chart guide.

### Option 2: External Secrets Operator

```yaml
apiVersion: external-secrets.io/v1beta1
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
    - secretKey: SIBYL_OPENAI_API_KEY
      remoteRef:
        key: sibyl/openai-key
```

### Option 3: Sealed Secrets

```bash
# Create SealedSecret
kubeseal --format=yaml < sibyl-secrets.yaml > sibyl-secrets-sealed.yaml
kubectl apply -f sibyl-secrets-sealed.yaml
```

## Schema Bootstrap

The backend creates and migrates the SurrealDB schemas when it starts. The chart runs no separate
migration job.

## Ingress Configuration

The chart renders from the shared `ingress.hosts` route table. Set `ingress.classic.enabled=true`
for a classic `networking.k8s.io/v1` Ingress, or `ingress.gatewayApi.enabled=true` (with
`parentRefs`) for a Gateway API HTTPRoute. The standalone manifests below are equivalent
hand-written forms if you prefer to manage routing outside the chart.

### Client Addresses Behind the Ingress

Every request the backend receives comes from an ingress controller or Gateway pod, so on its own
the backend sees one address for all users. The limit of five sign-ins per minute counts per
address, so the sixth sign-in in a minute from anyone locks everyone out. Tell the backend which
proxies to believe, and it reads the real client from `X-Forwarded-For` instead:

```yaml
backend:
  # A range only the ingress controller pods draw their addresses from.
  forwardedAllowIps: "10.250.0.0/28"
```

**Every trusted address must be a proxy, never something that could be a client.** A client inside a
trusted range can claim any address, which defeats the rate limits and the break-glass allowlist. So
do not trust the cluster pod CIDR, node ranges, or the VPC CIDR.

[Trusted Proxies](./helm-chart.md#trusted-proxies) in the Helm chart reference explains how to give
the controller a range of its own, what to do with a load balancer in front of it, and how to check
the result. Read it before you set the value.

### Gateway API (standalone HTTPRoute)

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: sibyl
  namespace: sibyl
spec:
  parentRefs:
    - name: shared-gateway
      namespace: gateway-system
  hostnames:
    - sibyl.example.com
  rules:
    - matches:
        - path:
            type: PathPrefix
            value: /api
        - path:
            type: PathPrefix
            value: /mcp
        # Sign-in for MCP clients that use OAuth.
        - path:
            type: PathPrefix
            value: /_oauth
        - path:
            type: PathPrefix
            value: /authorize
        - path:
            type: PathPrefix
            value: /token
        - path:
            type: PathPrefix
            value: /register
        - path:
            type: PathPrefix
            value: /.well-known/oauth-authorization-server
        - path:
            type: PathPrefix
            value: /.well-known/oauth-protected-resource
      backendRefs:
        - name: sibyl-backend
          port: 3334
    - matches:
        - path:
            type: PathPrefix
            value: /
      backendRefs:
        - name: sibyl-frontend
          port: 3337
```

### NGINX Ingress (standalone manifest)

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: sibyl
  namespace: sibyl
  annotations:
    nginx.ingress.kubernetes.io/proxy-body-size: "100m"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "300"
    cert-manager.io/cluster-issuer: "letsencrypt-prod"
spec:
  ingressClassName: nginx
  tls:
    - hosts:
        - sibyl.example.com
      secretName: sibyl-tls
  rules:
    - host: sibyl.example.com
      http:
        paths:
          - path: /api
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /mcp
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          # Sign-in for MCP clients that use OAuth.
          - path: /_oauth
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /authorize
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /token
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /register
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /.well-known/oauth-authorization-server
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /.well-known/oauth-protected-resource
            pathType: Prefix
            backend:
              service:
                name: sibyl-backend
                port:
                  number: 3334
          - path: /
            pathType: Prefix
            backend:
              service:
                name: sibyl-frontend
                port:
                  number: 3337
```

## Health Checks

The chart sets three probes on the backend:

- **Startup** (`/api/health`): allows ten minutes for schema migrations before the other probes
  count.
- **Readiness** (`/api/health/ready`): answers `503` when SurrealDB, the coordination backend, or
  the schemas are not ready, so Kubernetes stops sending the pod traffic until they are.
- **Liveness** (`/api/health`): shows only that the process is up.

See [Health Probes](./helm-chart.md#health-probes) for the values and
[Monitoring](./monitoring.md#health-check-endpoints) for what each endpoint returns.

## IPv6-Only Clusters

On a cluster whose pods have only an IPv6 address, the kubelet probes each pod and Services route to
it over IPv6. The chart's defaults bind `0.0.0.0`, which is IPv4 only, so every probe is refused and
no pod turns Ready. Set the three bind addresses:

```yaml
# sibyl chart
backend:
  env:
    SIBYL_SERVER_HOST: "::"
frontend:
  env:
    HOSTNAME: "::"
```

```yaml
# sibyl-surrealdb chart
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

## Scaling

### Manual Scaling

```bash
kubectl scale deployment sibyl-backend -n sibyl --replicas=5
```

This lasts until the next `helm upgrade` or, with autoscaling on, until the autoscaler next acts.
Set `backend.replicaCount` or the autoscaling limits to keep a change.

### HPA Configuration

`backend`, `frontend`, and `worker` each take an `autoscaling` block:

```yaml
backend:
  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 10
    targetCPUUtilizationPercentage: 70
    targetMemoryUtilizationPercentage: 80
```

The default behavior scales up at once and waits five minutes before scaling down. See
[Autoscaling](./helm-chart.md#autoscaling) to change it.

## Monitoring

### Check Deployment Status

```bash
# All resources
kubectl get all -n sibyl

# Pods status
kubectl get pods -n sibyl -o wide

# HPA status
kubectl get hpa -n sibyl

# Events
kubectl get events -n sibyl --sort-by='.lastTimestamp'
```

### View Logs

```bash
# Backend logs
kubectl logs -n sibyl -l app.kubernetes.io/component=backend -f

# Worker logs
kubectl logs -n sibyl -l app.kubernetes.io/component=worker -f

# All Sibyl logs
kubectl logs -n sibyl -l app.kubernetes.io/name=sibyl -f
```

## Upgrades

Take a [backup](../admin/backup-restore.md) first. A new release can migrate the database schema
when its backend starts.

Keep image tags and security contexts in lockstep. Current Sibyl images run backend/worker as
`10001:10001` and frontend as `10002:10002`; older pinned images need matching overrides in
`backend.podSecurityContext`, `frontend.podSecurityContext`, and `worker.podSecurityContext`.

```bash
# Update values (use ./charts/sibyl instead when installing from source)
helm repo update
helm upgrade sibyl sibyl/sibyl \
  -n sibyl \
  -f values-production.yaml \
  --set backend.image.tag=1.6.0 \
  --set frontend.image.tag=1.6.0

# Go back to the previous release
helm rollback sibyl -n sibyl
```

`helm rollback` changes the pods and not the database. An older server may not run on a schema a
newer one migrated; in that case, restore the backup you took before the upgrade. Read
[Downgrades](./helm-chart.md#downgrades) before you roll back.

## Uninstall

```bash
# Remove the Helm release. If podSecurity.enforceRestricted is on, this also
# deletes the namespace and ALL DATA in it.
helm uninstall sibyl -n sibyl

# Remove the namespace (DELETES ALL DATA)
kubectl delete namespace sibyl
```

## Next Steps

- [Helm Chart Reference](helm-chart.md): every value
- [Environment Variables](environment.md): every setting
- [Monitoring](monitoring.md): health checks, logs, and metrics
- [Backup and Restore](../admin/backup-restore.md): exports, restore drills, and recovery
