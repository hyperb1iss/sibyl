# Troubleshooting Guide

Common problems with a Sibyl server and how to fix them.

The commands use the names from the Helm chart (namespace `sibyl`) and from
`docker-compose.prod.yml`. For Compose, `sibyl-compose` below stands for your full command:

```bash
alias sibyl-compose='docker compose --env-file ~/.sibyl/prod.env -f docker-compose.prod.yml'
```

The backend service is called `backend` there, and `api` in the quickstart and in the files the CLI
writes. For those, run `sibyl docker logs` or use the matching `-f` file.

**To see a setting the server really uses,** ask the container. Your own shell does not have it:

```bash
sibyl-compose exec backend printenv SIBYL_PUBLIC_URL
kubectl exec -n sibyl deploy/sibyl-backend -- printenv SIBYL_PUBLIC_URL
```

## Connection Issues

### Cannot Connect to API

**Symptoms:**

- Connection refused on port 3334
- The web app loads but shows no data

**Solutions:**

1. **Check if server is running:**

   ```bash
   # Docker Compose
   sibyl-compose ps

   # Kubernetes
   kubectl get pods -n sibyl
   ```

2. **Check server logs:**

   ```bash
   # Docker Compose
   sibyl-compose logs backend

   # Kubernetes
   kubectl logs -n sibyl -l app.kubernetes.io/component=backend
   ```

3. **Verify port binding:**

   ```bash
   # Check what's listening
   lsof -i :3334
   ```

4. **Ask the server what is missing.** `not_ready` names the dependency that fails; see
   [Monitoring](./monitoring.md#public-readiness-check):

   ```bash
   curl http://localhost:3334/api/health/ready
   ```

5. **Check firewall rules** (if applicable)

### Database Connection Errors

The backend log or `/api/health/ready` says that SurrealDB is unavailable.

**Solutions:**

1. **Verify SurrealDB is running:**

   ```bash
   sibyl-compose ps surrealdb
   kubectl get pods -A -l app.kubernetes.io/name=surrealdb
   ```

   In Compose, if `surrealdb` was never started, read `sibyl-compose logs surreal-init`. It refuses
   to start a database on data that server would open wrong, and says why. After an upgrade, the
   usual reason is a store from SurrealDB 3.x: see
   [SurrealDB 4.0 Upgrade](./surrealdb-4-upgrade.md).

2. **Check connection settings:**

   ```bash
   sibyl-compose exec backend printenv SIBYL_SURREAL_URL
   kubectl exec -n sibyl deploy/sibyl-backend -- printenv SIBYL_SURREAL_URL
   ```

   In a container, `localhost` is the container itself. The URL must name the SurrealDB service.

3. **Test direct connection:**

   ```bash
   curl http://localhost:8000/health
   ```

   In Kubernetes, first run `kubectl port-forward -n <ns> svc/<surrealdb-service> 8000:8000`.

## Authentication Issues

### Forbidden After Login

**Symptoms:**

- The API answers `403` with `"error": "forbidden"` and the hint "Check your organization and
  project permissions."
- Signing in works, but the next project, search, admin, or MCP request fails.

**What it usually means:**

The session is valid, but the person has no access to that organization, project, or memory space,
or needs a higher role. The identity provider is not the problem.

If the refusal comes while signing in and says "Local sign-in is disabled for this instance",
password sign-in is off: see `SIBYL_LOCAL_AUTH_ENABLED` under
[Authentication](./environment.md#authentication).

**Solutions:**

1. **Check who you are and which organization is active:**

   ```bash
   sibyl auth status
   sibyl config context
   ```

   A common cause is a CLI context that points at another organization or project. Change it with
   `sibyl config context use <name>`.

2. **Ask an owner or admin** to add you to the project or raise your role.

3. **With single sign-on,** check that the identity provider sends `Sibyl.Member`, `Sibyl.Admin`, or
   `Sibyl.Owner` in the role claim. A changed role applies at the next sign-in.

4. **On a new server,** finish the setup first. The first account becomes the owner. After that,
   others need an invitation, unless `SIBYL_PUBLIC_SIGNUPS_ENABLED=true`.

### JWT Token Invalid

**Symptoms:**

- 401 Unauthorized responses
- "Invalid token" errors

**Solutions:**

1. **Sign in again.** An access token lasts 60 minutes by default. The CLI and the web app renew it
   by themselves until the session ends:

   ```bash
   sibyl auth login
   ```

2. **Check whether the signing secret changed.** Tokens are valid only with the `SIBYL_JWT_SECRET`
   that made them, so a new secret signs everyone out. The API and the worker must use the same one.

3. **Check the server's clock.** Tokens carry times, and a wrong clock makes them look expired.

### GitHub OAuth Failing

**Symptoms:**

- GitHub shows an error about the redirect or callback URL
- Signing in ends on an error page

**Solutions:**

1. **Check that both credentials reach the server:** `SIBYL_GITHUB_CLIENT_ID` and
   `SIBYL_GITHUB_CLIENT_SECRET`.

2. **Check the callback URL in the GitHub OAuth app.** It must be
   `<server URL>/api/auth/github/callback`, for example
   `https://sibyl.example.com/api/auth/github/callback`. The server URL is `SIBYL_SERVER_URL`, or
   `SIBYL_PUBLIC_URL` when that is not set.

## Schema Issues

### "table ... does not exist" on a Fresh Store

**Symptoms:**

- API requests return HTTP 500 `internal_error` with a generic message.
- Server logs show `NotFoundError: table projects does not exist` (or `team_projects`,
  `raw_captures`, another core table) against a newly provisioned SurrealDB.
- The instance was just installed, restored onto an empty database, or pointed at a new
  `SIBYL_SURREAL_URL`.

**What it usually means:**

The database tables for accounts and content were never created. The server creates them at startup
and, outside `development`, stops if that fails. If you see this on a running server, it probably
runs in `development` mode and the step failed at startup.

**Solutions:**

1. **Create the tables.** This is safe to run again: it applies only what is missing and never drops
   a table.

   ```bash
   sibyl-compose exec backend sibyld db init
   kubectl exec -n sibyl deploy/sibyl-backend -- sibyld db init
   ```

2. **Find out why it failed at startup.** In the backend log, look for
   `Surreal auth schema bootstrap failed` or `Surreal content schema bootstrap failed`; each names
   the version and the error.

3. **Check readiness.** `/api/health/ready` lists `schemas` as not ready until this is fixed. A
   backend that keeps restarting in Compose or Kubernetes is often this same failure.

## Performance Issues

### Slow Queries

**Symptoms:**

- API responses take more than 5 seconds
- Searches time out

**Solutions:**

1. **Check graph size:**

   ```bash
   curl -H "Authorization: Bearer $TOKEN" \
     https://sibyl.example.com/api/admin/stats
   ```

2. **Look for slow database queries.** Sibyl logs every SurrealDB query slower than 500 ms as a
   warning. Lower `SIBYL_SURREAL_SLOW_QUERY_MS` to see more of them.

3. **Look for a wait on connections.** If `sibyl_surreal_pool_wait_ms` in the
   [metrics](./monitoring.md#runtime-telemetry) is high, raise the
   [pool sizes](./environment.md#connection-pooling).

4. **Ask for less at a time.** Use the `limit` parameter on list endpoints and page through the
   rest.

### High Memory Usage

**Symptoms:**

- OOMKilled pods in Kubernetes
- Container restarts

**Solutions:**

1. **Increase resource limits:**

   ```yaml
   backend:
     resources:
       limits:
         memory: 2Gi
       requests:
         memory: 512Mi
   ```

2. **Watch the memory use:**

   ```bash
   kubectl top pods -n sibyl
   ```

3. **Run fewer jobs at once** with `SIBYL_WORKER_MAX_JOBS`. By default a worker runs two per CPU
   core.

### Worker Queue Backlog

**Symptoms:**

- Jobs not completing
- Crawl tasks stuck

**Solutions:**

1. **Check worker status:**

   ```bash
   kubectl logs -n sibyl -l app.kubernetes.io/component=worker -f
   ```

2. **Scale workers:**

   ```bash
   kubectl scale deployment sibyl-worker -n sibyl --replicas=3
   ```

   This lasts only until the next `helm upgrade`, or until the autoscaler changes it. To keep it,
   set the worker's replica count in the chart values.

3. **Check the queue in Redis** (Redis coordination only). This counts the waiting jobs:

   ```bash
   sibyl-compose exec redis redis-cli -n 1 ZCARD arq:queue
   ```

   Without Redis coordination, jobs run inside the backend and wait in its memory, so look at the
   backend log.

## Port Conflicts

### Local Data-Service Port Conflict

**Error:** SurrealDB or Redis from the development `docker-compose.yml` cannot bind its port

**Solutions:**

1. **Find conflicting process:**

   ```bash
   lsof -i :8000
   lsof -i :6381
   ```

2. **Change port in compose:**

   Set `SIBYL_SURREAL_PORT` or `SIBYL_REDIS_PORT` before starting Docker Compose.

3. **Update environment:**
   ```bash
   SIBYL_SURREAL_URL=ws://127.0.0.1:<surreal-port>/rpc
   ```

## Kubernetes-Specific Issues

### Pods Stuck in Pending

**Solutions:**

1. **Check node resources:**

   ```bash
   kubectl describe nodes
   kubectl top nodes
   ```

2. **Check resource requests:**

   ```bash
   kubectl describe pod <pod-name> -n sibyl
   ```

3. **Reduce resource requests:**
   ```yaml
   resources:
     requests:
       cpu: 50m # Reduce from 100m
       memory: 128Mi # Reduce from 256Mi
   ```

### Pods CrashLoopBackOff

**Solutions:**

1. **Check logs:**

   ```bash
   kubectl logs <pod-name> -n sibyl --previous
   ```

2. **Check events:**

   ```bash
   kubectl get events -n sibyl --sort-by='.lastTimestamp'
   ```

3. **Common causes:**
   - A required secret is missing, or `SIBYL_JWT_SECRET` is shorter than 32 characters
   - SurrealDB cannot be reached
   - A database migration takes longer than the startup probe allows. Raise its `failureThreshold`;
     see [Health Probes](./helm-chart.md#health-probes)
   - A setting that production refuses; the last log line names it

### Gateway or Ingress Issues

The pods are healthy, but the site does not answer or some paths fail.

1. **Skip the gateway** to see whether Sibyl itself works:

   ```bash
   kubectl port-forward -n sibyl svc/sibyl-backend 3334:3334
   curl http://localhost:3334/api/health/ready
   ```

2. **Check the routes.** `/api`, `/mcp`, and the OAuth paths go to the backend, and everything else
   to the frontend. [Kubernetes](./kubernetes.md) lists the paths.

   ```bash
   kubectl get ingress,httproute -n sibyl
   kubectl describe httproute -n sibyl
   ```

   A route that is not `Accepted` names the reason in its status.

3. **Check the gateway itself** in its own namespace, with its controller's logs.

## Getting Help

If you're still stuck:

1. **Check logs thoroughly:**

   ```bash
   # All logs with timestamps
   kubectl logs -n sibyl --all-containers --timestamps -l app.kubernetes.io/name=sibyl
   ```

2. **Describe resources:**

   ```bash
   kubectl describe pod <pod-name> -n sibyl
   kubectl describe deployment <deploy-name> -n sibyl
   ```

3. **Check events:**

   ```bash
   kubectl get events -n sibyl --sort-by='.lastTimestamp' | tail -50
   ```

4. **File an issue:**
   - Include logs and error messages, after removing tokens and other secrets
   - Describe reproduction steps
   - Include environment details (OS, K8s version, etc.)
