# Helm Chart Reference

Every value of Sibyl's two Helm charts, with its default and what to know before you change it. To
install Sibyl, follow [Run Sibyl on Kubernetes](./kubernetes.md) and come back here to look things
up.

- **`sibyl`** runs the API, the web app, and an optional worker. Its [values](#the-sibyl-chart) come
  first.
- **`sibyl-surrealdb`** runs the database and its backup jobs. Its
  [values](#the-sibyl-surrealdb-chart) are at the end.

```bash
helm repo add sibyl https://raw.githubusercontent.com/hyperb1iss/sibyl/gh-pages
helm repo update

helm show values sibyl/sibyl                                  # every value and its comment
helm template sibyl sibyl/sibyl -n sibyl -f values-sibyl.yaml # what an upgrade would apply
helm get values sibyl -n sibyl                                # what you set on the cluster
```

Both charts carry the version of the Sibyl release they belong to. `helm show chart sibyl/sibyl`
prints it:

```yaml
version: 1.7.0
appVersion: "1.7.0"
```

## What You Must Set

| Value                                                 | Set it to                                                                              |
| ----------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `publicUrl`                                           | The address people open, such as `https://sibyl.example.com`                           |
| `backend.existingSecret`                              | A Secret with `SIBYL_JWT_SECRET`, `SIBYL_SETTINGS_KEY`, and your provider keys         |
| `backend.surreal.url`                                 | Your SurrealDB server, such as `ws://sibyl-surrealdb:8000/rpc`                         |
| `backend.surreal.existingSecret`                      | The Secret with its root password                                                      |
| `backend.validationReceipts.existingClaim`, or `.url` | A volume claim or an S3 prefix for [validation receipts](#durable-validation-receipts) |
| `backend.backupArchives.url`, or `.existingClaim`     | Only with receipts in S3: a place for [backup archives](#backup-archives)              |
| `backend.redis.host` and `.existingSecret`            | Only with `coordinationBackend: redis`                                                 |

The chart stops with an error, before it changes anything on the cluster, when a combination cannot
work:

| Error                                                                                       | What to do                                                                                 |
| ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `backend.existingSecret is required when backend.env.SIBYL_ENVIRONMENT is "production"`     | Create the Secret and name it. See [Secrets](#secrets)                                     |
| `backend.env.SIBYL_JWT_SECRET must not be used in production`                               | Move the key to that Secret. Everything in `backend.env` is stored in a readable ConfigMap |
| `backend.env.SIBYL_MCP_AUTH_MODE=off is forbidden in production`                            | Use `auto` or `on`. `off` would serve every tool without sign-in                           |
| `backend.validationReceipts.existingClaim is required unless ...`                           | Name a claim, or set `backend.validationReceipts.url`. Never both                          |
| `backend.backupArchives.url or backend.backupArchives.existingClaim is required when ...`   | Receipts are in S3, so give the archives a prefix or a claim                               |
| `... need separate S3 prefixes; neither may contain the other`                              | Use two prefixes, such as `sibyl/receipts` and `sibyl/backups`                             |
| `coordinationBackend=redis requires backend.redis.existingSecret or backend.redis.password` | Name the Secret with the Redis password                                                    |
| `every OIDC provider requires organization_slug ...`                                        | Add the slug. See [Single Sign-On](./single-sign-on.md)                                    |

## The sibyl Chart

### Server and Sign-In

| Value                          | Default | Description                                                                                               |
| ------------------------------ | ------- | --------------------------------------------------------------------------------------------------------- |
| `publicUrl`                    | `""`    | The external address. Used for sign-in callbacks, password resets, redirects, and the browser's WebSocket |
| `coordinationBackend`          | `auto`  | `local`, `redis`, or `auto`, which means `local` here. Use `redis` for more than one API replica          |
| `auth.localAuthEnabled`        | `true`  | Sign-in with email and password                                                                           |
| `auth.publicSignupsEnabled`    | `false` | `true` lets anyone who reaches the server create an account. Otherwise, they need an invitation           |
| `oidc.providers`               | `[]`    | Single sign-on providers. See [Single Sign-On](./single-sign-on.md)                                       |
| `oidc.role_claim`              | `roles` | The token claim that carries a person's Sibyl role                                                        |
| `oidc.session_minutes`         | `60`    | How long a browser session from single sign-on lasts                                                      |
| `oidc.silent_refresh_enabled`  | `false` | Renew that session without a new sign-in                                                                  |
| `oidc.extra_providers_enabled` | `false` | Required before you add a GitHub or Google provider                                                       |

::: danger The first person to sign up owns the server

While password sign-in is on and nobody has an account yet, anyone who reaches the server can create
the owner account. Create it yourself before you open the server to others. For single sign-on only,
set `auth.localAuthEnabled: false` from the first install.

:::

### Secrets

| Value                    | Default | Description                                                              |
| ------------------------ | ------- | ------------------------------------------------------------------------ |
| `backend.existingSecret` | `""`    | A Secret whose keys the API and the worker load as environment variables |

The Secret must have `SIBYL_JWT_SECRET` and `SIBYL_SETTINGS_KEY`; without either one, the pods do
not start. Add your provider keys and any other secret setting, such as `SIBYL_SMTP_PASSWORD`.
Amazon Bedrock needs no key.

- **Keep `SIBYL_SETTINGS_KEY` the same** across upgrades. With another key, the settings stored in
  the database cannot be read. See [the settings key](./environment.md#settings-key).
- **The chart never makes up these secrets in production.** A generated one would change on every
  upgrade and differ between the pods.
- **A trial can run without the Secret** when you set `backend.env.SIBYL_ENVIRONMENT: development`.
  Each process then makes its own signing key, so everyone is signed out at every restart. Never use
  it for real traffic.

### Environment Variables

`backend.env` sets any [environment variable](./environment.md) that has no value of its own here.
The API and the worker both read it. It ends up in the `<release>-config` ConfigMap, which more
people can read than a Secret, so never put a secret in it. A change restarts the pods.

The chart sets these. What you add is merged with them:

```yaml
backend:
  env:
    SIBYL_SERVER_HOST: "0.0.0.0"
    SIBYL_SERVER_PORT: "3334"
    SIBYL_ENVIRONMENT: "production"
    SIBYL_LLM_PROVIDER: "anthropic"
    SIBYL_LLM_MODEL: "claude-haiku-5-5"
    SIBYL_EMBEDDING_MODEL: "text-embedding-3-small"
    SIBYL_EMBEDDING_DIMENSIONS: "1536"
    OPENBLAS_NUM_THREADS: "1"
    OMP_NUM_THREADS: "1"
    MKL_NUM_THREADS: "1"
    NUMEXPR_NUM_THREADS: "1"
```

The last four keep math libraries from starting more threads than the pod has CPU for.

### SurrealDB Connection

| Value                             | Default                   | Description                                                               |
| --------------------------------- | ------------------------- | ------------------------------------------------------------------------- |
| `backend.surreal.url`             | `ws://surrealdb:8000/rpc` | `ws://`, `wss://`, `http://`, or `https://` address of the server         |
| `backend.surreal.username`        | `root`                    | A root user                                                               |
| `backend.surreal.existingSecret`  | `""`                      | The Secret with the password                                              |
| `backend.surreal.secretKey`       | `password`                | Its key in that Secret                                                    |
| `backend.surreal.password`        | `""`                      | The password in plain text, when there is no Secret                       |
| `backend.surreal.namespacePrefix` | `org_`                    | Start of the name of each organization's namespace. Never change it later |
| `backend.surreal.database`        | `graph`                   | The database in each of those namespaces. Never change it later           |

::: warning Set `existingSecret`

With neither `existingSecret` nor `password`, the chart puts a random password in
`<release>-surreal`, and another one on every upgrade, so it never matches your server. A
`SIBYL_SURREAL_PASSWORD` in `backend.existingSecret` has no effect.

:::

### Redis or Valkey Coordination

You need Redis or Valkey for more than one API replica or for a separate worker. It carries
background jobs, locks, live updates, and shared rate limits. These values count only with
`coordinationBackend: redis`:

| Value                            | Default    | Description                                                                                  |
| -------------------------------- | ---------- | -------------------------------------------------------------------------------------------- |
| `backend.redis.host`             | `valkey`   | Host name                                                                                    |
| `backend.redis.port`             | `"6379"`   | Port                                                                                         |
| `backend.redis.existingSecret`   | `""`       | The Secret with the password                                                                 |
| `backend.redis.secretKey`        | `password` | Its key in that Secret                                                                       |
| `backend.redis.password`         | `""`       | The password in plain text, when there is no Secret                                          |
| `backend.redis.jobsDb`           | `"1"`      | Database number for jobs                                                                     |
| `backend.redis.rateLimitDb`      | `"4"`      | Database number for rate limits                                                              |
| `backend.redis.rateLimitStorage` | `""`       | Another `redis://` address for rate limits. Leave the password out of the URL; Sibyl adds it |

### File Storage

| Value                                      | Default | Description                                                                             |
| ------------------------------------------ | ------- | --------------------------------------------------------------------------------------- |
| `backend.validationReceipts.existingClaim` | `""`    | A volume claim for [validation receipts](#durable-validation-receipts)                  |
| `backend.validationReceipts.url`           | `""`    | Or an S3 prefix, `s3://bucket/prefix?region=us-west-2`                                  |
| `backend.backupArchives.existingClaim`     | `""`    | A volume claim for [backup archives](#backup-archives). Empty shares the receipts claim |
| `backend.backupArchives.url`               | `""`    | Or an S3 prefix                                                                         |

### Pods

The API, the worker, and the web app take the same values under `backend`, `worker`, and `frontend`.
The defaults differ:

| Value                                        | `backend`                      | `worker`            | `frontend`                     |
| -------------------------------------------- | ------------------------------ | ------------------- | ------------------------------ |
| `enabled`                                    | Always on                      | `true`              | `true`                         |
| `replicaCount`                               | `1`                            | `1`                 | `1`                            |
| `image.repository`                           | `ghcr.io/hyperb1iss/sibyl-api` | Same as `backend`   | `ghcr.io/hyperb1iss/sibyl-web` |
| `image.tag`                                  | `""`, the chart's `appVersion` | Same as `backend`   | `""`, the chart's `appVersion` |
| `image.pullPolicy`                           | `IfNotPresent`                 | Same as `backend`   | `IfNotPresent`                 |
| `service.type`                               | `ClusterIP`                    | None                | `ClusterIP`                    |
| `service.port`                               | `3334`                         | None                | `3337`                         |
| `service.annotations`                        | `{}`                           | None                | None                           |
| `strategy`                                   | `{}`                           | `{}`                | None                           |
| `resources.requests`                         | `100m` CPU, `256Mi`            | `50m` CPU, `128Mi`  | `50m` CPU, `128Mi`             |
| `resources.limits`                           | `1000m` CPU, `1Gi`             | `500m` CPU, `512Mi` | `500m` CPU, `512Mi`            |
| `pdb.enabled`                                | `false`                        | `false`             | `false`                        |
| `pdb.minAvailable`                           | `1`                            | `1`                 | `1`                            |
| `podAntiAffinity.enabled`                    | `false`                        | `false`             | `false`                        |
| `podAntiAffinity.type`                       | `soft`                         | `soft`              | `soft`                         |
| `podAntiAffinity.topologyKey`                | `kubernetes.io/hostname`       | Same                | Same                           |
| `podAnnotations`, `nodeSelector`, `affinity` | `{}`                           | `{}`                | `{}`                           |
| `tolerations`                                | `[]`                           | `[]`                | `[]`                           |

- **The worker runs only with `coordinationBackend: redis`.** Without Redis, the API does its work.
- **`pdb.maxUnavailable`** counts only when you clear the other one with `minAvailable: null`.
- **`podAntiAffinity.type`** is `soft` (prefer different nodes) or `hard` (require them). Enabling
  it replaces `affinity`.
- **`strategy`** has a default that fits a volume that only one node can mount. See
  [Shared Volume](#shared-volume).
- **The API needs no session affinity.** Any replica can answer any request.
- **`global.imagePullSecrets`** (`[]`) applies to all pods, and `nameOverride` and
  `fullnameOverride` change the names of all resources.

To run another version than the chart's, for example a fix that was built separately, set both tags:

```yaml
backend:
  image:
    tag: "1.7.0"
frontend:
  image:
    tag: "1.7.0"
```

### Autoscaling

Autoscaling the API or the worker needs Redis, and storage that every replica can reach.

| Value under `autoscaling`           | `backend`                               | `worker`                        | `frontend`                      |
| ----------------------------------- | --------------------------------------- | ------------------------------- | ------------------------------- |
| `enabled`                           | `false`                                 | `false`                         | `false`                         |
| `minReplicas`                       | `2`                                     | `1`                             | `2`                             |
| `maxReplicas`                       | `10`                                    | `5`                             | `10`                            |
| `targetCPUUtilizationPercentage`    | `70`                                    | `70`                            | `70`                            |
| `targetMemoryUtilizationPercentage` | `80`                                    | `80`                            | `80`                            |
| `behavior.scaleDown`                | 10% per minute, after 5 minutes         | 10% per minute, after 5 minutes | 10% per minute, after 5 minutes |
| `behavior.scaleUp`                  | Double, or add 4 pods, every 15 seconds | The Kubernetes default          | The Kubernetes default          |

`replicaCount` has no effect while autoscaling is on.

### Health Probes

| Probe                     | Path                | Start after | Every | Timeout | Gives up after           |
| ------------------------- | ------------------- | ----------- | ----- | ------- | ------------------------ |
| `backend.startupProbe`    | `/api/health`       | At once     | 10 s  | 5 s     | 60 failures (10 minutes) |
| `backend.livenessProbe`   | `/api/health`       | 60 s        | 30 s  | 5 s     | The Kubernetes default   |
| `backend.readinessProbe`  | `/api/health/ready` | 5 s         | 10 s  | 5 s     | The Kubernetes default   |
| `frontend.livenessProbe`  | `/`                 | 10 s        | 30 s  | 5 s     | The Kubernetes default   |
| `frontend.readinessProbe` | `/`                 | 5 s         | 10 s  | 5 s     | The Kubernetes default   |

Keep the readiness probe on `/api/health/ready`. It checks SurrealDB, the coordination backend, and
the schemas, and answers `503` when one of them is not ready. `/api/health` shows only that the
process runs. See [Monitoring](./monitoring.md#health-check-endpoints).

The startup probe gives the API ten minutes to migrate the schemas. **The first start after a store
moves to SurrealDB 4 takes longer:** it rebuilds the auth and content indexes, about 60 seconds per
GB of those two databases.

- Set `backend.startupProbe.failureThreshold` to at least 6 per GB for that start.
- Use a `ws://` or `wss://` address in `backend.surreal.url` for it, because a rebuild can outlast
  the 30-second limit of HTTP.
- Replicas are safe, and so is a restart in the middle: only one process rebuilds at a time, and the
  next start skips what is done. Each organization's graph is rebuilt when it is first used.

The [SurrealDB 4.0 upgrade](./surrealdb-4-upgrade.md#helm) has the whole procedure.

### Security Contexts

| Value                                      | `backend` and `worker` | `frontend`                            |
| ------------------------------------------ | ---------------------- | ------------------------------------- |
| `podSecurityContext.runAsNonRoot`          | `true`                 | `true`                                |
| `podSecurityContext.runAsUser`             | `10001`                | `10002`                               |
| `podSecurityContext.runAsGroup`            | `10001`                | `10002`                               |
| `podSecurityContext.fsGroup`               | `10001`                | `10002`                               |
| `podSecurityContext.fsGroupChangePolicy`   | `OnRootMismatch`       | None                                  |
| `securityContext.allowPrivilegeEscalation` | `false`                | `false`                               |
| `securityContext.readOnlyRootFilesystem`   | `true`                 | `false`, because Next.js writes files |
| `securityContext.capabilities.drop`        | `[ALL]`                | `[ALL]`                               |

The user IDs match the published images. If you pin images from before these IDs, set the older ones
with them: `1000:1000` for the API and worker, `1001:65533` for the web app. Keep
`fsGroupChangePolicy` when you override the pod context; [Shared Volume](#shared-volume) explains
why.

### Web App

| Value                   | Default                                                 | Description                                                                        |
| ----------------------- | ------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `frontend.apiUrl`       | `""`, which means `http://<release>-backend:<port>/api` | Where the web server itself calls the API                                          |
| `frontend.publicApiUrl` | `""`, which means `publicUrl`                           | Origin of the browser's WebSocket. Set it only when WebSockets use another address |
| `frontend.env`          | `NODE_ENV: production`, `NEXT_TELEMETRY_DISABLED: "1"`  | Environment of the web server                                                      |
| `frontend.env.HOSTNAME` | `0.0.0.0`                                               | The address it listens on. Use `"::"` on an IPv6-only cluster                      |

The browser sends all other requests to `/api` on the web app's own address.

### Ingress

One list of routes, `ingress.hosts`, feeds two kinds of resource. Enable the one your cluster uses.

| Value                            | Default                   | Description                                                      |
| -------------------------------- | ------------------------- | ---------------------------------------------------------------- |
| `ingress.hosts`                  | `sibyl.local`, four paths | Host names and their paths. `service` is `backend` or `frontend` |
| `ingress.classic.enabled`        | `false`                   | Create a `networking.k8s.io/v1` Ingress                          |
| `ingress.classic.className`      | `""`                      | Ingress class. Empty leaves the choice to the cluster            |
| `ingress.classic.annotations`    | `{}`                      | Annotations                                                      |
| `ingress.classic.tls`            | `[]`                      | TLS secrets and their hosts                                      |
| `ingress.gatewayApi.enabled`     | `false`                   | Create a `gateway.networking.k8s.io/v1` HTTPRoute                |
| `ingress.gatewayApi.annotations` | `{}`                      | Annotations                                                      |
| `ingress.gatewayApi.parentRefs`  | `[]`                      | The Gateways to attach to                                        |
| `ingress.gatewayApi.hostnames`   | `[]`                      | Host names, when they differ from `ingress.hosts`                |

::: warning The default paths do not cover browser sign-in for MCP clients

The default routes send `/api`, `/mcp`, and `/_oauth` to the API, and everything else to the web
app. MCP clients that sign in through the browser also need `/authorize`, `/token`, `/register`,
`/.well-known/oauth-authorization-server`, and `/.well-known/oauth-protected-resource`, all at the
root of the site and all served by the API. Copy the complete list from
[step 5 of the walkthrough](./kubernetes.md#_5-open-it-to-your-network); Helm replaces lists, so
yours must also repeat the defaults. Clients that send an [API key](../guide/mcp.md) need only
`/mcp`.

:::

The older `ingress.enabled: true` still creates a classic Ingress.

### Network Policy

Leave this off unless your cluster enforces NetworkPolicies. It denies all traffic to and from
Sibyl's pods, and then allows what you list:

| Value                           | Default  | Description                                                   |
| ------------------------------- | -------- | ------------------------------------------------------------- |
| `networkPolicy.enabled`         | `false`  | Create the policies                                           |
| `networkPolicy.ingress.from`    | `[]`     | Who may reach the API and the web app: the ingress controller |
| `networkPolicy.egress.allowDns` | `true`   | Allow DNS                                                     |
| `networkPolicy.egress.dnsPorts` | `[53]`   | DNS ports                                                     |
| `networkPolicy.egress.extra`    | `[]`     | More rules for the API and the worker                         |
| `networkPolicy.surrealdb.to`    | `[]`     | The SurrealDB pods                                            |
| `networkPolicy.surrealdb.ports` | `[8000]` | Their port                                                    |
| `networkPolicy.redis.enabled`   | `false`  | Allow Redis                                                   |
| `networkPolicy.redis.to`        | `[]`     | The Redis pods                                                |
| `networkPolicy.redis.ports`     | `[6379]` | Their port                                                    |

::: warning Turning this on without rules cuts Sibyl off

With `enabled: true` and the empty lists above, the ingress controller cannot reach Sibyl, and Sibyl
cannot reach SurrealDB, Redis, or any provider. Set all of these together:

- `networkPolicy.ingress.from`: the ingress controller's pods or namespace.
- `networkPolicy.surrealdb.to`: the SurrealDB pods.
- `networkPolicy.redis.enabled: true` and `networkPolicy.redis.to`, with Redis coordination.
- `networkPolicy.egress.extra`: HTTPS (443) to your model providers, your OIDC provider, S3 and STS
  if you use them, and any site Sibyl crawls; and your SMTP server if you send email.

:::

### Pod Security

To enforce the `restricted` Pod Security level, label the namespace yourself:

```bash
kubectl label namespace sibyl \
  pod-security.kubernetes.io/enforce=restricted \
  pod-security.kubernetes.io/audit=restricted \
  pod-security.kubernetes.io/warn=restricted
```

That level also requires a seccomp profile, which neither chart sets, so Kubernetes rejects the pods
until you add one. Set it before you label the namespace:

```yaml
# values-sibyl.yaml
backend:
  podSecurityContext:
    seccompProfile:
      type: RuntimeDefault
worker:
  podSecurityContext:
    seccompProfile:
      type: RuntimeDefault
frontend:
  podSecurityContext:
    seccompProfile:
      type: RuntimeDefault
```

```yaml
# values-surrealdb.yaml, when it runs in the same namespace
surrealdb:
  podSecurityContext:
    seccompProfile:
      type: RuntimeDefault
jobDefaults:
  podSecurityContext:
    seccompProfile:
      type: RuntimeDefault
```

| Value                           | Default  | Description                                                    |
| ------------------------------- | -------- | -------------------------------------------------------------- |
| `podSecurity.enforceRestricted` | `false`  | Create the release namespace with these labels. See the danger |
| `podSecurity.version`           | `latest` | Version of the Pod Security standards to enforce               |

::: danger `enforceRestricted: true` makes the namespace part of the release

`helm uninstall` then deletes the namespace and everything in it, including a SurrealDB volume that
lives there. Helm also refuses to install when the namespace already exists, for example from
`kubectl create namespace` or `--create-namespace`.

:::

### Bootstrap

A job that runs after each install and upgrade and creates an organization if it does not exist yet.
Turn it on for single sign-on, which needs the organization that `organization_slug` names. With
[break-glass](#break-glass) on, it also creates the break-glass owner and that owner's first memory
space.

| Value                                   | Default          | Description                                     |
| --------------------------------------- | ---------------- | ----------------------------------------------- |
| `bootstrap.enabled`                     | `false`          | Run the job                                     |
| `bootstrap.organization.name`           | `Sibyl`          | Name of the organization                        |
| `bootstrap.organization.slug`           | `""`             | Its slug                                        |
| `bootstrap.memorySpace.enabled`         | `true`           | Create a memory space for the break-glass owner |
| `bootstrap.memorySpace.name`            | `Default memory` | Its name                                        |
| `bootstrap.memorySpace.scope`           | `private`        | Its scope                                       |
| `bootstrap.memorySpace.scopeKey`        | `""`             | Key of that scope, where the scope needs one    |
| `bootstrap.job.backoffLimit`            | `3`              | Attempts before the job fails                   |
| `bootstrap.job.ttlSecondsAfterFinished` | `300`            | When Kubernetes removes the finished job        |
| `bootstrap.job.annotations`             | `{}`             | Annotations of the job                          |
| `bootstrap.job.podAnnotations`          | `{}`             | Annotations of its pod                          |

### Break-Glass

Emergency password sign-in for a local owner while single sign-on is down. Keep it off in normal
operation, and follow the [break-glass runbook](../admin/break-glass.md) when you need it.

| Value                         | Default          | Description                                                  |
| ----------------------------- | ---------------- | ------------------------------------------------------------ |
| `breakGlass.enabled`          | `false`          | Allow break-glass sign-in                                    |
| `breakGlass.expiresAt`        | `""`             | When it ends, in UTC. Required, and at most four hours ahead |
| `breakGlass.allowedIPs`       | `[]`             | Address ranges that may use it. Required                     |
| `breakGlass.existingSecret`   | `""`             | Secret with the owner's email and password                   |
| `breakGlass.ownerEmailKey`    | `owner-email`    | Key of the email in that Secret                              |
| `breakGlass.ownerPasswordKey` | `owner-password` | Key of the password                                          |

- **Also set `bootstrap.enabled: true`.** The bootstrap job creates the owner from the Secret. It
  does not change the password of an account that exists.
- **Behind an ingress, set [`backend.forwardedAllowIps`](#trusted-proxies) first.** Otherwise the
  API sees the ingress controller's address, and `allowedIPs` cannot match yours.

### Service Account

| Value                                                  | Default | Description                                               |
| ------------------------------------------------------ | ------- | --------------------------------------------------------- |
| `serviceAccount.create`                                | `true`  | Create the account of the API, worker, and bootstrap pods |
| `serviceAccount.name`                                  | `""`    | Its name. Empty uses the release's name                   |
| `serviceAccount.annotations`                           | `{}`    | Annotations, such as an IAM role for Bedrock or S3        |
| `frontend.serviceAccount.create`                       | `true`  | Create a separate account for the web app                 |
| `frontend.serviceAccount.name`                         | `""`    | Its name. Empty uses `<release>-frontend`                 |
| `frontend.serviceAccount.annotations`                  | `{}`    | Annotations                                               |
| `frontend.serviceAccount.automountServiceAccountToken` | `false` | Mount a Kubernetes API token in the web app's pod         |

The web app calls only the Sibyl API, so it does not get the roles of the first account. To share
one account anyway, set `frontend.serviceAccount.create: false` and `frontend.serviceAccount.name`
to the API's account.

## Trusted Proxies

Behind an ingress controller or a Gateway, every request reaches the API from the controller's
address. The API allows five sign-in attempts per minute from one address, so until it trusts the
controller, all users share that limit, and the sixth attempt in a minute locks everyone out.

| Value                       | Default | Description                                                                                              |
| --------------------------- | ------- | -------------------------------------------------------------------------------------------------------- |
| `backend.forwardedAllowIps` | `""`    | Addresses and CIDR ranges of the proxies whose `X-Forwarded-For` the API believes, as a string or a list |

```yaml
backend:
  # A range that only the ingress controller's pods get addresses from.
  forwardedAllowIps:
    - 10.250.0.0/28
    - 10.250.1.0/28
```

With `--set`, use the list form, or Helm splits the value at the comma:
`--set 'backend.forwardedAllowIps={10.250.0.0/28,10.250.1.0/28}'`. Empty trusts loopback only.

::: danger Trust the ingress controller and nothing else

Whatever you trust can claim to be any client. It can dodge the sign-in limit and satisfy
`breakGlass.allowedIPs`. If your ingress appends to `X-Forwarded-For` instead of replacing it, so
can everyone who calls through it from a trusted address. Never trust the pod CIDR, node ranges, or
the VPC range: each of them contains clients. Never trust `"*"`.

:::

How the forgery works: Envoy-based gateways, AWS ALB, and nginx's `$proxy_add_x_forwarded_for`
append. With the pod CIDR trusted, a pod at `10.244.9.9` that sends
`X-Forwarded-For: 100.101.102.103` arrives as `100.101.102.103, 10.244.9.9`. The API skips the pod's
own address as trusted, and believes the forged one. A NetworkPolicy cannot stop this, because the
request does come from the controller.

What to set:

- **Give the controller addresses that nothing else gets,** such as a CNI IP pool for its namespace,
  or a node pool with its own pod range, and list that range.
  `kubectl get pods -n <controller-namespace> -o wide` shows the addresses it must cover.
- **Make the controller replace `X-Forwarded-For`.** ingress-nginx does, as long as
  `use-forwarded-headers` and `compute-full-forwarded-for` stay off.
- **With a load balancer in front of the controller,** let the controller find the client. In
  ingress-nginx, set `use-forwarded-headers: true` and `proxy-real-ip-cidr` to the load balancer's
  own subnets, because its default is `0.0.0.0/0`. The API still trusts only the controller.
- **With a load balancer or node hop that rewrites the source address (SNAT),** keep the source
  address instead: `externalTrafficPolicy: Local` on the controller's Service, or PROXY protocol.
  Never trust the node addresses.
- **Turn on [`networkPolicy`](#network-policy)** with the controller in
  `networkPolicy.ingress.from`, so that nothing can reach the API directly and write the header
  itself.
- **Send `/api` and `/mcp` straight to the API,** as the default routes do. The web app passes a
  client's `X-Forwarded-For` through unchanged, so it must never be the hop you trust.

**Check:** sign in through the ingress. The API's `request` log lines show your own address in
`client`. A range broader than an IPv4 `/8` or an IPv6 `/32` logs
`forwarded_allow_ips_trusts_every_peer` at startup. The
[settings reference](./environment.md#trusted-proxies) explains how the API finds the address.

## Amazon Bedrock

On EKS, Sibyl can use Claude and Cohere embeddings through Amazon Bedrock, with an IAM role instead
of provider keys:

```yaml
serviceAccount:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::111122223333:role/sibyl

backend:
  # Needs only SIBYL_JWT_SECRET and SIBYL_SETTINGS_KEY.
  existingSecret: sibyl-secrets
  env:
    AWS_REGION: "us-west-2"
    SIBYL_LLM_PROVIDER: "bedrock"
    SIBYL_LLM_MODEL: "claude-haiku-5-5"
    SIBYL_LLM_MEMORY_MODEL: "claude-opus-5-5"
    SIBYL_BEDROCK_INFERENCE_SCOPE: "us"
    SIBYL_EMBEDDING_PROVIDER: "bedrock"
    SIBYL_EMBEDDING_MODEL: "cohere.embed-v4:0"
    SIBYL_EMBEDDING_DIMENSIONS: "1536"
    SIBYL_GRAPH_EMBEDDING_PROVIDER: "bedrock"
```

- **The role needs** `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the
  inference profiles and foundation models it uses, such as `us.anthropic.claude-*`,
  `anthropic.claude-*`, and `cohere.embed-v4:0`.
- **EKS Pod Identity works too,** through an association with the service account and without the
  annotation. The worker gets the same settings and the same role.
- **With `networkPolicy.enabled`,** allow HTTPS (443) to the Bedrock runtime and STS endpoints, or
  to your proxy or VPC endpoints, in `networkPolicy.egress.extra`.
- **On a server that has data already,** a different embedding model needs every vector again. Read
  [Changing the Embedding Model](./environment.md#changing-the-embedding-model) first.

**Check:** the **test** button under **settings**, **AI models** calls the model from inside the
pod. [Amazon Bedrock](./environment.md#amazon-bedrock) has every setting, the inference scopes, and
what each model supports.

## Durable Validation Receipts

Validation saves each finished model result as an encrypted receipt before it writes to the
database, so a database outage does not make Sibyl pay for the same validation twice. The receipts
need storage that every API and worker pod can reach. Set exactly one of
`backend.validationReceipts.existingClaim` ([a shared volume](#shared-volume)) and
`backend.validationReceipts.url` ([Amazon S3](#amazon-s3)).

### Shared Volume

The API and the worker mount the claim you name. **Replicas on more than one node need a
ReadWriteMany claim.** The pods' user (UID and GID 10001) must be able to create a private directory
in it.

Two defaults keep a ReadWriteOnce block volume (EBS, Persistent Disk, Azure Disk) working across
restarts:

- **`fsGroupChangePolicy: OnRootMismatch`.** Without it, block storage drivers add group permissions
  to every file at each mount, and Sibyl refuses a receipts directory or file that has any. Keep it
  when you override `podSecurityContext`.
- **An empty `strategy`.** A single pod then stops before its replacement starts (`maxSurge: 0`,
  `maxUnavailable: 1`), because a pod on another node cannot attach the volume while it is in use.
  With more replicas or autoscaling, the Kubernetes default applies, which assumes ReadWriteMany. A
  strategy you set is used as it is.

Changing the strategy of an existing release to `Recreate` fails with
`spec.strategy.rollingUpdate: Forbidden` under server-side apply (Helm 4, Argo CD with
`ServerSideApply=true`, Flux). Remove that field once first:

```bash
kubectl -n sibyl patch deploy sibyl-backend --type=json \
  -p '[{"op":"remove","path":"/spec/strategy/rollingUpdate"},{"op":"replace","path":"/spec/strategy/type","value":"Recreate"}]'
```

### Amazon S3

With S3, pods can run on any node and share no volume:

```yaml
serviceAccount:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::111122223333:role/sibyl

backend:
  validationReceipts:
    url: "s3://example-sibyl/sibyl/receipts?region=us-west-2"
  # With receipts in S3, archives need a place of their own.
  backupArchives:
    url: "s3://example-sibyl/sibyl/backups?region=us-west-2"
```

- **The URL** names a bucket, a prefix, and optionally a region (`auto` for stores such as
  Cloudflare R2). Without one, `AWS_REGION` counts, which EKS sets. Give the receipts a prefix of
  their own.
- **Credentials** come from the pod's AWS identity: IRSA, EKS Pod Identity, or an instance role.
- **For an S3-compatible store,** set `backend.env.AWS_ENDPOINT_URL_S3`. The store must honor
  `If-None-Match`.

The role needs:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::example-sibyl/sibyl/receipts/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::example-sibyl"
    }
  ]
}
```

- **Do not leave out `s3:ListBucket`.** Without it, S3 answers 403 instead of 404 for a missing
  receipt, and Sibyl then refuses to start a validation.
- **With a customer managed KMS key,** also grant `kms:GenerateDataKey` and `kms:Decrypt` on it.
- **Do not deny uploads without an encryption header.** Sibyl does not send
  `x-amz-server-side-encryption`, so such a bucket policy refuses every receipt and stops
  validation. Use the bucket's default encryption.
- **Keep S3 Block Public Access on,** and never grant read access to `Principal: "*"`, not even
  behind a VPC endpoint condition.
- **With `networkPolicy.enabled`,** allow HTTPS to S3 and STS, or to their VPC endpoints.

What Sibyl guarantees:

- **The bucket never sees a result in the clear.** Each receipt is encrypted with its own key, which
  stays in the database. Purging a source erases the key, so any copy that remains is unreadable.
- **A receipt is never replaced.** Sibyl writes only when the object does not exist, and refuses a
  receipt that differs from the stored one.
- **Every validation first tests the store:** it creates, reads, lists, and deletes a small probe
  object, and tries to read it without credentials. If a step fails, the validation stops before it
  calls a paid model. The test finds a public bucket, but it does not audit your bucket policy. A
  store that never answers fails it after about half a minute.

A probe can be left behind when a pod dies during the test, and a versioned bucket keeps old
versions of the probes and receipts. Versioning is not required. Remove the leftovers with a
lifecycle rule:

```json
{
  "Rules": [
    {
      "ID": "sibyl-receipt-history",
      "Status": "Enabled",
      "Filter": { "Prefix": "sibyl/receipts/" },
      "NoncurrentVersionExpiration": { "NoncurrentDays": 1 },
      "Expiration": { "ExpiredObjectDeleteMarker": true }
    },
    {
      "ID": "sibyl-receipt-probes",
      "Status": "Enabled",
      "Filter": { "Prefix": "sibyl/receipts/.probe-" },
      "Expiration": { "Days": 1 }
    }
  ]
}
```

Old versions are never needed: Sibyl removes a receipt only after the database holds its result.

### Move Receipts to S3

1. Stop validation: scale the backend and the worker to zero.
2. Start a temporary pod that mounts the claim at `/var/lib/sibyl-receipts`, runs with the role
   above, and has an AWS CLI whose `s3api put-object` accepts `--if-none-match`.
3. Copy the receipts under the same names. This upload never replaces a receipt that is there
   already and answers `PreconditionFailed` for it:

   ```bash
   for receipt in /var/lib/sibyl-receipts/private/*.receipt; do
     aws s3api put-object --bucket example-sibyl --key "sibyl/receipts/$(basename "$receipt")" \
       --body "$receipt" --if-none-match '*'
   done
   ```

4. Run `helm upgrade` with `url` set and `existingClaim` empty.

### Downgrades

Before you go back to an older Sibyl version, let the current one finish its pending validations,
and keep the receipt volume or bucket and a database backup from that moment. Servers with a content
schema before 40 cannot read pending receipts, and servers from before the S3 store cannot read a
bucket at all. Without the receipts, results that the database does not have yet are lost, and Sibyl
does not repeat a paid call whose outcome it does not know. Never replace the event that erases keys
on purge with its older definition when you repair a schema.

## Backup Archives

Each backup of an organization is one `.tar.gz` file. The process that runs the job writes it, and
any API replica lists, serves, and deletes it, so they all must open the same place:

| You set                                | Archives are in                                          |
| -------------------------------------- | -------------------------------------------------------- |
| Neither value                          | `/var/lib/sibyl-receipts/backups`, on the receipts claim |
| `backend.backupArchives.existingClaim` | `/var/lib/sibyl-backups/archives`, on that claim         |
| `backend.backupArchives.url`           | The S3 prefix                                            |

With receipts in S3, you must set one of the two. A claim follows the rules of the
[receipts volume](#shared-volume): ReadWriteOnce is enough for pods on one node, and replicas on
more nodes need ReadWriteMany. Its filesystem must support hard links; each backup tests that before
it exports anything.

[Back Up and Restore](../admin/backup-restore.md) covers the backups themselves.

### Sizing a Claim

**A full receipts claim stops validation.** Sharing it with archives is fine for a small install.
For a larger one, give the archives a claim of their own, or S3.

Plan room for:

- **The archives you keep:** organizations × backups per day × `SIBYL_BACKUP_RETENTION_DAYS` ×
  archive size.
- **The largest running backup:** about eleven times the size of its archive. The export is written
  uncompressed on the same volume first, typically five to ten times the size of the archive.
- **The reserve:** `SIBYL_BACKUP_FREE_SPACE_RESERVE_MB`, 512 by default, which a backup never uses.
  Set it in `backend.env`.

Before it starts, each backup claims eleven times the size of the organization's last archive, and
checks that against the free space, the reserve, and what other running backups have claimed. It
checks again at the real size before it writes the archive. If the space does not suffice, that
backup fails before it writes more, and its error states the free space, the estimate, the other
claims, and the reserve. Three limits of this check:

- **The first backup of an organization has no estimate.** Its export can use space that the reserve
  was meant to keep, so make the first backup of a large organization while there is plenty of room.
- **Data that compresses poorly is estimated too high,** and can be refused on a volume that would
  have held it. Free more space or lower the reserve.
- **NFS volumes hide new files from other nodes** for about 30 to 60 seconds (Amazon EFS, Google
  Filestore, and most ReadWriteMany provisioners). Backups that start on two nodes within that time
  do not see each other's claims. Leave extra room, or keep archives in S3.

Two backups that start at the same moment count each other, so at worst both are refused and the
next scheduled run succeeds. The nightly cleanup removes what a killed backup left behind once it is
a day old.

### Archives in Amazon S3

The URL, credentials, and rules are those of [receipts in S3](#amazon-s3). The two may share a
bucket, but neither prefix may contain the other. The role also needs:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
      "Resource": "arn:aws:s3:::example-sibyl/sibyl/backups/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::example-sibyl"
    }
  ]
}
```

::: danger Archives are not encrypted by Sibyl

An archive contains the organization's memory and the keys that decrypt its validation receipts.
Keep the bucket's default encryption and Block Public Access on. Give read access to the prefix only
to the Sibyl role and to the people who restore backups. A separate bucket or KMS key keeps access
to the receipts from meaning access to the archives.

:::

- **The pod needs temporary space.** A backup is assembled in the pod's `/tmp` before the upload,
  about eleven times the size of the largest archive. Set `ephemeral-storage` requests and limits to
  match on the worker, or on the backend when you run without Redis.
- **An archive is never replaced or half visible.** Each upload is create-only and checked by its
  SHA-256, and every backup first tests the store the way validation does.
- **Downloads go through the API** in small pieces, so people never need access to the bucket. An
  interrupted download can resume with a `Range` header.

Add a lifecycle rule for uploads and probes that a dead pod left behind. **Never add a rule that
expires the archives themselves:** Sibyl removes them after `SIBYL_BACKUP_RETENTION_DAYS`, and
otherwise the web app lists backups whose file is gone.

```json
{
  "Rules": [
    {
      "ID": "sibyl-backup-uploads",
      "Status": "Enabled",
      "Filter": { "Prefix": "sibyl/backups/" },
      "AbortIncompleteMultipartUpload": { "DaysAfterInitiation": 1 },
      "NoncurrentVersionExpiration": { "NoncurrentDays": 1 },
      "Expiration": { "ExpiredObjectDeleteMarker": true }
    },
    {
      "ID": "sibyl-backup-probes",
      "Status": "Enabled",
      "Filter": { "Prefix": "sibyl/backups/.probe-" },
      "Expiration": { "Days": 1 }
    }
  ]
}
```

### Retried Backups

With Redis, a backup job that was cancelled, or whose worker died, runs again. If the earlier
attempt had already stored its archive, the retry checks that file and uses it. Any other file under
the same name makes the backup fail and stays untouched.

### Move Archives

- **To S3:** copy them under the same names from a pod that mounts the claim, then upgrade with
  `backend.backupArchives.url` set:

  ```bash
  for archive in /var/lib/sibyl-receipts/backups/sibyl_*.tar.gz; do
    aws s3api put-object --bucket example-sibyl --key "sibyl/backups/$(basename "$archive")" \
      --body "$archive" --if-none-match '*' \
      --metadata "sha256=$(sha256sum "$archive" | cut -d' ' -f1)"
  done
  ```

- **When receipts move to S3 and archives keep the old claim:** the directory has another name
  there. Move `/var/lib/sibyl-backups/backups/*` to `/var/lib/sibyl-backups/archives/` from a pod
  that mounts the claim, or the web app lists backups that answer 404.

## The sibyl-surrealdb Chart

One SurrealDB pod with a volume, and the jobs that set it up, back it up, and test the backups. It
needs Kubernetes 1.29 or later. [Back Up and Restore](../admin/backup-restore.md) explains the jobs.

### Database Server

Everything under `surrealdb` goes to the
[SurrealDB project's own chart](https://github.com/surrealdb/helm-charts), version 0.5.0, so its
other values, such as `resources`, `nodeSelector`, and `service`, work here too. These defaults are
Sibyl's:

| Value                                     | Default                                                                                            | Description                                                                                                                                         |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `surrealdb.image.tag`                     | `v4.0.1`                                                                                           | Server version                                                                                                                                      |
| `surrealdb.surrealdb.path`                | `surrealkv:/data/db`                                                                               | Where the data is. A 3.x server needs `rocksdb:/data/db`; the chart refuses a wrong pair                                                            |
| `surrealdb.surrealdb.unauthenticated`     | `false`                                                                                            | Never turn sign-in off                                                                                                                              |
| `surrealdb.args`                          | `[start]`                                                                                          | Arguments of the server                                                                                                                             |
| `surrealdb.podExtraEnv`                   | `OTEL_EXPORTER_OTLP_ENDPOINT` empty, `OTEL_SERVICE_NAME`, `SURREAL_SURREALKV_ENABLE_VLOG: "false"` | Environment. Helm replaces lists, so repeat all three when you add your own. Without the last one, the disk fills with files that are never removed |
| `surrealdb.replicaCount`                  | `1`                                                                                                | One server owns the volume, so keep it at 1                                                                                                         |
| `surrealdb.strategy.type`                 | `Recreate`                                                                                         | The old pod stops before the new one opens the volume                                                                                               |
| `surrealdb.terminationGracePeriodSeconds` | `120`                                                                                              | Time to write everything to disk at shutdown                                                                                                        |
| `surrealdb.persistence.enabled`           | `true`                                                                                             | Keep the data on a volume                                                                                                                           |
| `surrealdb.persistence.size`              | `100Gi`                                                                                            | Its size                                                                                                                                            |
| `surrealdb.persistence.storageClassName`  | `""`                                                                                               | Its storage class. Empty uses the cluster's default; fast block storage is best                                                                     |
| `surrealdb.persistence.annotations`       | `helm.sh/resource-policy: keep`                                                                    | Keeps the volume when the release is uninstalled                                                                                                    |
| `surrealdb.podSecurityContext`            | User, group, and `fsGroup` 65532                                                                   | The user of the SurrealDB image                                                                                                                     |
| `surrealdb.securityContext`               | No privilege escalation, no capabilities                                                           | Container security                                                                                                                                  |
| `surrealdb.readinessProbe`                | `/ready` every 5 s                                                                                 | Passes when the server answers queries                                                                                                              |
| `surrealdb.livenessProbe`                 | `/health` after 600 s, every 10 s, 6 failures                                                      | Leaves time for a [3.x conversion](./surrealdb-4-upgrade.md#helm): 30 s per GB                                                                      |

The chart does not create a root user. Give the server `SURREAL_USER` and `SURREAL_PASS` as
[the walkthrough](./kubernetes.md#_2-install-the-database) shows.

::: warning Charts up to 1.7.0 delete the database when you uninstall the release

They have no `helm.sh/resource-policy: keep` by default, so set it in
`surrealdb.persistence.annotations`, as the walkthrough does. Later charts set it and keep the
volume claim. To delete the data for good, also run
`kubectl delete pvc <database service> -n sibyl`.

**An upgrade with `--reuse-values` does not turn this on,** because it keeps the old chart's
defaults. Upgrade with your values file, or with `--reset-then-reuse-values` (Helm 3.14 or later),
which takes the new defaults and then applies the values you set. Before you uninstall, check that
this prints `keep`:

```bash
helm get manifest sibyl-surrealdb -n sibyl | grep resource-policy
```

:::

### Connection of the Jobs

| Value                       | Default                                    | Description                                                                                     |
| --------------------------- | ------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| `connection.existingSecret` | `""`                                       | The Secret with the root password. Empty means `<database service>-root`, which nothing creates |
| `connection.passwordKey`    | `password`                                 | Its key in that Secret                                                                          |
| `connection.username`       | `root`                                     | The user                                                                                        |
| `connection.authLevel`      | `root`                                     | Exports need `root` to find every database                                                      |
| `connection.endpoint`       | `""`                                       | `http://` or `https://` address. Empty uses the chart's own server                              |
| `connection.scheme`         | `http`                                     | Scheme of that default address                                                                  |
| `databases`                 | `sibyl_auth/auth`, `sibyl_content/content` | Databases that must exist. The setup job makes them STRICT, and exports without them fail       |

### Jobs

| Value                                        | Default                                    | Description                                                                                                     |
| -------------------------------------------- | ------------------------------------------ | --------------------------------------------------------------------------------------------------------------- |
| `opsImage.repository`, `.tag`, `.pullPolicy` | `alpine/k8s`, `1.34.1`, `IfNotPresent`     | Image of the setup, export, and drill jobs. Has a shell, curl, jq, and the AWS CLI                              |
| `serviceAccount.create`                      | `true`                                     | Create the jobs' account                                                                                        |
| `serviceAccount.name`                        | `""`                                       | Its name. Empty uses the release's name, with `-jobs` if the server's account has it and `annotations` is empty |
| `serviceAccount.annotations`                 | `{}`                                       | Annotations, such as an IAM role                                                                                |
| `rbac.create`                                | `true`                                     | Let the snapshot job manage snapshots                                                                           |
| `jobDefaults.podAnnotations`                 | `{}`                                       | Annotations of every job's pod                                                                                  |
| `jobDefaults.resources`                      | `{}`                                       | Requests and limits                                                                                             |
| `jobDefaults.podSecurityContext`             | User, group, and `fsGroup` 1000            | Pod security                                                                                                    |
| `jobDefaults.securityContext`                | Read-only root filesystem, no capabilities | Container security                                                                                              |
| `jobDefaults.http.connectTimeoutSeconds`     | `10`                                       | Time to connect to SurrealDB                                                                                    |
| `jobDefaults.http.maxTimeSeconds`            | `3600`                                     | Limit for one request. It must cover the largest single export or import                                        |
| `bootstrap.enabled`                          | `true`                                     | Create the `databases` after each install and upgrade                                                           |
| `bootstrap.readyTimeoutSeconds`              | `1800`                                     | How long that job waits for the server                                                                          |
| `bootstrap.backoffLimit`                     | `3`                                        | Attempts                                                                                                        |
| `bootstrap.ttlSecondsAfterFinished`          | `600`                                      | When Kubernetes removes the finished job                                                                        |
| `bootstrap.annotations`                      | `{}`                                       | Annotations of the job                                                                                          |
| `global.imagePullSecrets`                    | `[]`                                       | Pull secrets for the jobs. The server has `surrealdb.imagePullSecrets`                                          |

::: tip Charts up to 1.7.0 need a name for the jobs' account

With the release name `sibyl-surrealdb`, they give the server's account and the jobs' account the
same name. Set `serviceAccount.name: sibyl-surrealdb-jobs`, as the walkthrough does. Later charts
use that name by themselves, unless you set `serviceAccount.annotations`: a cloud role you name
there may trust the plain name, so the chart keeps it, and a new install still needs
`serviceAccount.name`.

**If a cloud role trusts the plain name without an annotation,** as with EKS Pod Identity, set
`serviceAccount.name: sibyl-surrealdb` before you upgrade, or the role refuses the backup jobs.

:::

### Snapshot, Export, and Restore Drill

These values are the same under `snapshot`, `export`, and `restoreDrill`:

| Value                                                  | `snapshot`  | `export`     | `restoreDrill` |
| ------------------------------------------------------ | ----------- | ------------ | -------------- |
| `enabled`                                              | `false`     | `false`      | `false`        |
| `schedule`                                             | `0 2 * * *` | `30 2 * * *` | `0 4 * * 0`    |
| `successfulJobsHistoryLimit`, `failedJobsHistoryLimit` | `3`         | `3`          | `3`            |
| `concurrencyPolicy`                                    | `Forbid`    | `Forbid`     | `Forbid`       |
| `startingDeadlineSeconds`                              | `900`       | `900`        | `900`          |
| `backoffLimit`                                         | None        | `2`          | `0`            |
| `activeDeadlineSeconds`                                | None        | `21600`      | `21600`        |
| `extraEnv`, `extraEnvFrom`                             | None        | `[]`         | `[]`           |
| `extraVolumes`, `extraVolumeMounts`                    | None        | `[]`         | `[]`           |
| `workspace.emptyDir`                                   | None        | `true`       | `true`         |

Snapshots:

| Value                                                     | Default                                | Description                                      |
| --------------------------------------------------------- | -------------------------------------- | ------------------------------------------------ |
| `snapshot.volumeSnapshotClassName`                        | `""`                                   | Snapshot class. Empty uses the cluster's default |
| `snapshot.persistentVolumeClaimName`                      | `""`                                   | The claim to copy. Empty uses the database's     |
| `snapshot.quiesceDelaySeconds`                            | `10`                                   | Pause before the snapshot                        |
| `snapshot.retention.enabled`                              | `true`                                 | Delete old snapshots                             |
| `snapshot.retention.keep`                                 | `7`                                    | How many to keep                                 |
| `snapshot.kubectlImage.repository`, `.tag`, `.pullPolicy` | `alpine/k8s`, `1.34.1`, `IfNotPresent` | Image of the job                                 |

Exports:

| Value                                                             | Default              | Description                                                                           |
| ----------------------------------------------------------------- | -------------------- | ------------------------------------------------------------------------------------- |
| `export.destination.path`                                         | `/backups`           | Directory in the pod. It is deleted with the pod while `workspace.emptyDir` is `true` |
| `export.destination.uri`                                          | `""`                 | Passed to your commands. It copies nothing by itself                                  |
| `export.filePrefix`                                               | `sibyl`              | Start of each run's directory name. Letters, digits, `_`, and `-`                     |
| `export.encryption.enabled`                                       | `false`              | Encrypt every file                                                                    |
| `export.encryption.command`                                       | `""`                 | The command that does it                                                              |
| `export.syncCommand`                                              | `""`                 | Uploads the finished run                                                              |
| `export.organizationCheck.authNamespace`, `.authDatabase`         | `sibyl_auth`, `auth` | Where the organizations are listed                                                    |
| `export.organizationCheck.graphNamespacePrefix`, `.graphDatabase` | `org_`, `graph`      | Match `backend.surreal.namespacePrefix` and `.database`                               |

Restore drill:

| Value                                                     | Default                                        | Description                                                    |
| --------------------------------------------------------- | ---------------------------------------------- | -------------------------------------------------------------- |
| `restoreDrill.source.path`                                | `/backups`                                     | Where the exports are                                          |
| `restoreDrill.source.run`                                 | `""`                                           | One export to test. Empty uses the newest                      |
| `restoreDrill.fetchCommand`                               | `""`                                           | Downloads the exports first                                    |
| `restoreDrill.decryption.enabled`, `.command`             | `false`, `""`                                  | Decrypt every file                                             |
| `restoreDrill.maxExportAgeHours`                          | `36`                                           | Fail when the newest export is older. `0` turns this off       |
| `restoreDrill.rowDrift.rows`, `.percent`                  | `2`, `1`                                       | Rows a table may lack; the larger of the two counts            |
| `restoreDrill.fixtureChecks`                              | At least 1 row in `users` of `sibyl_auth/auth` | Tables that must have rows                                     |
| `restoreDrill.recallCheck.enabled`, `.command`            | `false`, `""`                                  | A search of your own                                           |
| `restoreDrill.failureNotification.command`                | `""`                                           | Runs once when the drill fails                                 |
| `restoreDrill.receipt.path`                               | `/tmp/restore-drill-receipt.json`              | Where the receipt is written                                   |
| `restoreDrill.restore.path`                               | `surrealkv:/tmp/restore-db`                    | Scratch database on the node's disk. `memory` suits small data |
| `restoreDrill.restore.endpoint`, `.username`, `.password` | `http://127.0.0.1:8000`, `drill`, `drill`      | The scratch server                                             |
| `restoreDrill.server.extraVolumeMounts`                   | `[]`                                           | Mounts of the scratch server, for a `restore.path` on a volume |
