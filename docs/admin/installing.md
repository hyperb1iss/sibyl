---
title: Installing Sibyl
description:
  Team and enterprise install guide (Kubernetes, Helm, OIDC). For a personal instance, see Run Sibyl
  for Yourself.
---

# Installing Sibyl

This guide covers team and enterprise installations on Kubernetes.

::: tip Just want Sibyl for yourself?

[Run Sibyl for Yourself](../guide/self-hosting.md) starts a personal instance with one command, and
the [Ansible deployment](../deployment/ansible.md) sets up an always-on virtual machine. Both are
simpler than this page.

:::

Users sign in to a Sibyl server in one of two ways:

- **Email and password (the default):** the first person to sign up becomes the owner. After that,
  accounts are created by invitation, unless you turn public signups on.
- **Single sign-on (SSO):** people sign in through your company's identity provider over OIDC.
  Password sign-in is turned off.

Both keep all their data in SurrealDB. You also need Valkey or Redis when you run more than one
backend or worker replica, and an ingress or Gateway API controller for TLS and routing.

## Prerequisites

- A Kubernetes cluster with a block-storage CSI driver. The SurrealDB chart needs Kubernetes 1.29 or
  later.
- A persistent claim that the API and the worker both mount. It holds validation receipts (records
  Sibyl keeps of finished validation runs) and, by default, backup archives. Replicas on more than
  one node need ReadWriteMany access. Both can live in S3 instead; see
  [Backup Archives](../deployment/helm-chart.md#backup-archives).
- Helm 3.
- A Gateway API-compatible controller or classic Ingress controller.
- A secrets injector such as External Secrets Operator, Sealed Secrets, or your cloud KMS-backed
  secret manager.
- SurrealDB 4.0.1, either through `charts/surrealdb` or a separately managed endpoint. A store a 3.x
  server wrote needs the one-way [SurrealDB 4.0 upgrade](../deployment/surrealdb-4-upgrade.md).
- Valkey or Redis when you run more than one backend or worker replica.
- For SSO only: an OIDC app registration at your identity provider, with MFA enforced there.

## Install The Charts

These commands use the charts in a source checkout. To install the published charts instead, see
[Kubernetes](../deployment/kubernetes.md#quick-start).

Write the two values files first: `values-surrealdb.yaml` from [SurrealDB Values](#surrealdb-values)
and `values-enterprise.yaml` from [Minimal Enterprise Values](#minimal-enterprise-values). Create
the [secrets](#secrets) they name. Then render both charts and read the result:

```bash
helm lint charts/sibyl charts/surrealdb
helm template sibyl charts/sibyl -n sibyl -f values-enterprise.yaml
helm template sibyl-surrealdb charts/surrealdb -n sibyl -f values-surrealdb.yaml
```

Install SurrealDB first when using the wrapper chart. Its values file must set the root login; copy
[the example in the Kubernetes guide](../deployment/kubernetes.md#install-surrealdb-with-the-chart):

```bash
helm upgrade --install sibyl-surrealdb charts/surrealdb \
  -n sibyl \
  --create-namespace \
  -f values-surrealdb.yaml
```

Then install Sibyl:

```bash
helm upgrade --install sibyl charts/sibyl \
  -n sibyl \
  -f values-enterprise.yaml
```

## SurrealDB Values

The SurrealDB chart does not create a root password. Put one in a Secret, give it to the server as
its first root user, and point the chart's own jobs at the same Secret:

```bash
kubectl create namespace sibyl
kubectl create secret generic sibyl-surreal -n sibyl \
  --from-literal=password="$(openssl rand -hex 32)"
```

```yaml
connection:
  existingSecret: sibyl-surreal

surrealdb:
  # Helm replaces lists, so the first three entries restate the chart's defaults.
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

SurrealDB creates the root user on its first start with an empty store. Changing the Secret later
does not change the password of an existing store.

Without `connection.existingSecret`, the chart's jobs read a Secret named `sibyl-surrealdb-root`
(for this release name), which nothing creates. The bootstrap job that runs after every install then
cannot start.

## Minimal Enterprise Values

```yaml
publicUrl: "https://sibyl.example.com"
coordinationBackend: redis

auth:
  localAuthEnabled: false
  publicSignupsEnabled: false

oidc:
  providers:
    - name: entra
      issuer: "https://login.microsoftonline.com/<tenant-id>/v2.0"
      client_id: "<app-client-id>"
      client_secret_env: "SIBYL_OIDC_ENTRA_CLIENT_SECRET"
      organization_slug: "acme"
      scopes: ["openid", "profile", "email"]
  role_claim: "roles"
  session_minutes: 60
  silent_refresh_enabled: false
  extra_providers_enabled: false

# Creates the organization that organization_slug names.
bootstrap:
  enabled: true
  organization:
    name: "Acme"
    slug: "acme"

backend:
  existingSecret: sibyl-secrets
  validationReceipts:
    existingClaim: sibyl-validation-receipts
    # Or keep receipts in S3 and leave existingClaim empty:
    # url: "s3://sibyl-receipts/prod?region=us-west-2"
  env:
    SIBYL_ENVIRONMENT: "production"
  surreal:
    url: "ws://sibyl-surrealdb:8000/rpc"
    existingSecret: sibyl-surreal
  redis:
    host: valkey.sibyl.svc.cluster.local
    existingSecret: sibyl-redis

ingress:
  gatewayApi:
    enabled: true
    parentRefs:
      - name: shared-gateway
        namespace: gateway-system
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
```

`organization_slug` is required for every OIDC provider and must exactly match an existing
organization that is not a personal one. `bootstrap.enabled: true` creates it with a job that runs
after the install. Until it exists, OIDC sign-in answers `503` with the code
`oidc_organization_unavailable`. A verified role claim creates or updates membership only in that
organization.

Add [network policies](../deployment/helm-chart.md#network-policy) and
[Pod Security enforcement](../deployment/helm-chart.md#pod-security) once the install works. Both
block Sibyl's own traffic or pods until you add the rules those sections list for your cluster.

Keep cloud-specific annotations, certificate issuers, secret references, object storage mounts, and
SIEM wiring in a separate values file for your deployment.

By default the chart leaves password sign-in on, and public signup, OIDC providers, silent refresh,
extra OAuth providers, and break-glass access off.

## OIDC Provider Setup

Use one corporate provider in production. Non-corporate providers such as Google or GitHub require
`oidc.extra_providers_enabled=true`; leave it false for enterprise installs.

| Provider           | Admin setup                                                                                                                            |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| Microsoft Entra ID | Create App Roles named `Sibyl.Member`, `Sibyl.Admin`, and `Sibyl.Owner`; assign users or groups; require MFA with Conditional Access.  |
| Okta               | Map groups or app assignments into the configured role claim, often `groups`; include any required scope in `oidc.providers[].scopes`. |
| Auth0              | Use an Action to copy RBAC roles into a namespaced custom claim such as `urn:sibyl:roles`.                                             |
| Keycloak           | Configure a mapper or set `oidc.role_claim` to a dotted path such as `resource_access.sibyl.roles`.                                    |

The redirect URI must match the provider name:

```text
https://sibyl.example.com/api/auth/oidc/<provider>/callback
```

For silent refresh, also allow:

```text
https://sibyl.example.com/api/auth/oidc/<provider>/refresh
```

## Secrets

At minimum, the backend secret should provide:

```text
SIBYL_JWT_SECRET
SIBYL_SETTINGS_KEY
SIBYL_OIDC_ENTRA_CLIENT_SECRET
```

Add the API key for each model provider the server routes to, such as `SIBYL_ANTHROPIC_API_KEY` and
`SIBYL_OPENAI_API_KEY`. On AWS, [Amazon Bedrock](../deployment/helm-chart.md#amazon-bedrock) serves
Claude and Cohere embeddings through the service account's IAM role and needs no provider key. An
admin can also enter keys in the web app, which stores them encrypted with `SIBYL_SETTINGS_KEY`.

That page needs an instance admin: the account created during setup, or the one the `bootstrap` job
creates. People who sign in through single sign-on are never instance admins, not even owners. On an
SSO-only server, put the provider keys in the Secret.

Use a generated 32-byte or stronger `SIBYL_JWT_SECRET`. Keep `SIBYL_SETTINGS_KEY` stable so
encrypted settings can be read after a restart. With Redis coordination, every API replica and
worker must carry the same `SIBYL_SETTINGS_KEY` (or mount one shared key file), and sibyld refuses
to start without one rather than encrypt with a key no other process holds. The first process to
start records a fingerprint of its key, and any process whose key differs refuses to start. To
rotate the key on purpose, delete the `internal.settings_key_fingerprint` setting
(`DELETE /api/settings/internal.settings_key_fingerprint`), restart every process with the new key,
and enter the encrypted settings again.

### Transactional Email

Sibyl sends one kind of email: password-reset links. It does not email invitations; the person who
invites someone [copies the link](inviting-users.md#inviting-users-local--default-install) and sends
it. For password resets, configure either SMTP or Resend, plus a from address:

```text
# Option A: SMTP
SIBYL_SMTP_HOST
SIBYL_SMTP_PORT
SIBYL_SMTP_USERNAME
SIBYL_SMTP_PASSWORD
SIBYL_EMAIL_FROM

# Option B: Resend
SIBYL_RESEND_API_KEY
SIBYL_EMAIL_FROM
```

SMTP is used when both are set. With neither, Sibyl drops the email and logs `email_skipped`, and
the user never gets a link. For testing, set `SIBYL_EMAIL_OUTBOX_PATH` to a file and Sibyl appends
each message to it as a line of JSON. When setting SMTP passwords in a Compose `.env` file, escape
literal `$` characters as `$$`.

## Database Schema

The backend applies the auth and content schemas to SurrealDB automatically at startup, records
applied migrations in `schema_version`, and refuses to start if bootstrap fails outside development
mode, so a fresh store needs no manual step. To apply or repair the schemas by hand (an empty store,
a restore, a bootstrap failure named in the logs), run:

```bash
sibyld db init
```

The command is non-destructive and safe to run repeatedly: it never drops tables, skips migrations
already recorded, and verifies schema invariants after applying. If requests fail with
`table ... does not exist`, see
[the troubleshooting entry](../deployment/troubleshooting.md#schema-issues).

## First Owner

**Password sign-in.** The first person to sign up becomes the owner, so open the web app and sign up
before you give anyone the address. After that, accounts need an invitation unless
`SIBYL_PUBLIC_SIGNUPS_ENABLED=true` (`auth.publicSignupsEnabled: true` in the chart) is set.

**Single sign-on.** Set `auth.localAuthEnabled: false` from the first install, as the values above
do, and assign yourself the `Sibyl.Owner` role in the identity provider. Your first OIDC sign-in
makes you the owner. While password sign-in is on and nobody has an account yet, anyone who reaches
the server can sign up and become its owner, OIDC or not.

If OIDC does not work and nobody can get in, use [break-glass access](break-glass.md). It creates a
local owner account through the same bootstrap job:

```yaml
bootstrap:
  enabled: true
  organization:
    name: "Acme"
    slug: "acme"

breakGlass:
  enabled: true
  allowedIPs:
    - 203.0.113.0/24
  expiresAt: "<UTC timestamp no more than four hours out>"
  existingSecret: sibyl-break-glass
```

Keep `allowedIPs` to the operators' network. Sibyl denies the sign-in when either field is missing,
when the expiry has passed, or when it is more than four hours out.

## Connect Machines

Once the owner can sign in, each person connects their machine with one line. The web app shows it
under **connect an agent** on its home page, in the setup wizard's last step, and in each user's
onboarding, with your server's URL filled in:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

[`sibyl setup`](../cli/setup.md) signs the user in through the browser (with your OIDC provider when
SSO is on), installs the Sibyl skill, and adds the Claude Code SessionStart hook. People can also
hand the job to an agent with the sentence shown there, such as
`Set up Sibyl on this machine by following https://sibyl.example.com/agent`. The web app serves
`/agent`; the API serves the same document at `/api/setup/agent.md`. When the web app and API have
separate origins (`SIBYL_FRONTEND_URL` differs from the server URL), the card points agents at the
API form. The `/agent` page and the `/api/setup/connect` and `/api/setup/agent.md` routes carry only
facts anyone who reaches the server can already see: the public URL, the minimum CLI version, and
the sign-in methods.

Users never enter model provider keys. When every provider the server uses is ready (each language
model surface plus both embedding planes), onboarding skips the API keys step for everyone; when any
one is not, only an instance admin sees it.
