---
title: Monitoring
description: Health checks, logs, metrics, and alerts for a Sibyl server
---

# Monitoring

How to see whether a Sibyl server is healthy, and what to watch. The shortest useful setup has three
parts: point your uptime check at `/api/health/ready`, scrape [`/metrics`](#runtime-telemetry), and
set the [alerts](#alerts) below.

```bash
curl -s https://sibyl.example.com/api/health/ready
```

A healthy server answers `200` with `{"status":"ready"`.

## Health Check Endpoints

| Endpoint            | Sign-in              | Answers                                       |
| ------------------- | -------------------- | --------------------------------------------- |
| `/api/health`       | None                 | Is the process up?                            |
| `/api/health/ready` | None                 | Can it serve requests? `200` or `503`         |
| `/api/admin/health` | Owner, admin, member | Is this organization's graph reachable?       |
| `/api/admin/stats`  | Owner, admin, member | How many entities does the organization have? |

### Public Liveness Check

```
GET /api/health
```

Shows only that the process is up. Use it for liveness probes and simple uptime checks.

```json
{
  "status": "healthy",
  "version": "1.11.0",
  "runtime": { "commit": "..." }
}
```

`runtime` describes the build the server runs from, such as its Git commit.

### Public Readiness Check

```
GET /api/health/ready
```

Answers `200` when the server can handle requests and `503` when it cannot. Use it for readiness
probes and load balancers. The body has a `status` of `ready` or `not_ready` and lists what was
checked:

| `name`               | Not ready means                                                                                                     |
| -------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `surrealdb`          | The server cannot connect to SurrealDB or read from it                                                              |
| `coordination`       | The job queue is unavailable. With `backend: "redis"`, Redis cannot be reached                                      |
| `schemas`            | The database schemas have not finished migrating, or a migration failed; `detail` says which                        |
| `cache_invalidation` | Redis coordination only: this replica does not hear when another one revokes a session, so it must not take traffic |

```json
{
  "status": "not_ready",
  "dependencies": [
    { "name": "surrealdb", "ready": false, "detail": "SurrealDB auth storage unavailable" },
    { "name": "coordination", "ready": true, "latency_ms": 0.4, "backend": "redis" },
    { "name": "schemas", "ready": true },
    { "name": "cache_invalidation", "ready": true, "backend": "redis" }
  ]
}
```

### Detailed Health Check

```
GET /api/admin/health
```

Checks the graph database of the organization you are signed in to. Viewers cannot use it.

```json
{
  "status": "healthy",
  "server_name": "sibyl",
  "uptime_seconds": 3600,
  "graph_connected": true,
  "entity_counts": {},
  "errors": []
}
```

An unhealthy answer is still HTTP `200`, so read `status` and `errors` rather than the status code.
`entity_counts` is empty until something has requested the stats below.

### Stats Endpoint

```
GET /api/admin/stats
```

Counts the organization's entities by type.

```json
{
  "entity_counts": {
    "task": 150,
    "pattern": 42,
    "episode": 89
  },
  "total_entities": 281
}
```

## Kubernetes Probes

The Helm chart sets all three probes on the backend:

| Probe     | Endpoint            | When it fails                                                   |
| --------- | ------------------- | --------------------------------------------------------------- |
| Startup   | `/api/health`       | Kubernetes restarts the container after ten minutes of failures |
| Liveness  | `/api/health`       | Kubernetes restarts the container                               |
| Readiness | `/api/health/ready` | The pod stops receiving traffic until the check passes          |

See [Health Probes](./helm-chart.md#health-probes) for the values.

## Logs

### Read the Logs

Sibyl writes its logs to standard output, and the container runtime keeps them:

```bash
# Kubernetes: add -f to follow, --previous for the time before the last restart
kubectl logs -n sibyl deploy/sibyl-backend
kubectl logs -n sibyl deploy/sibyl-worker
kubectl logs -n sibyl -l app.kubernetes.io/name=sibyl --all-containers --timestamps

# One host (Ansible), in /opt/sibyl
sudo docker compose logs backend

# Your own machine
sibyl docker logs
```

Without access to the machine, two commands show a part of them through the API:

| Command              | Shows                                                            | Who may run it                                                                |
| -------------------- | ---------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `sibyl logs tail`    | The newest lines, of the last 1,000 since the API started        | The server's administrator. An organization owner gets `403`                  |
| `sibyl debug status` | The health of the API, the worker, and the graph, and new errors | An owner of the organization. Only the server's administrator sees the errors |

The **server's administrator** is the account created during setup, or the one that the Helm chart's
bootstrap job creates. Both commands read the memory of the API process that answers. They do not
show the log of a separate worker, and with several replicas they show only one of them.

### Log Format

Sibyl writes one line per event to standard output, as text:

```
api     | 14:32:15 | info  | request request_id=req_a1b2c3d4 method=GET path=/api/health status=200 duration_ms=1.23 client=203.0.113.7
api     | 14:32:17 | warning | rate_limit_exceeded request_id=req_e5f6a7b8 path=/api/auth/local/login method=POST client=203.0.113.7
worker  | 14:32:20 | info  | ...
```

The fields are the process (`api` or `worker`), the time in UTC without a date, the level, the event
name, and `key=value` pairs. Take the date from your container runtime or log collector. There is no
setting for JSON output, so parse the text in your log pipeline.

Lines are colored only on a terminal. `NO_COLOR` turns colors off, and `FORCE_COLOR=1` turns them
on.

### Log Levels

Set the level with `SIBYL_LOG_LEVEL`: `DEBUG`, `INFO` (the default), `WARNING`, or `ERROR`. At
`DEBUG`, Sibyl also logs every SurrealDB query, which is a lot of output on a busy server.

```bash
SIBYL_LOG_LEVEL=DEBUG
```

These libraries log only warnings and errors, whatever the level: `uvicorn`, `httpx`, `httpcore`,
`arq`, and `mcp`.

### Access Logging

Every HTTP request is logged as a `request` event with `request_id`, `method`, `path`, `status`,
`duration_ms`, and `client`. If `client` shows a proxy's address instead of the user's, set
[trusted proxies](./environment.md#trusted-proxies).

### Collect Them

In Loki, filter on the level column of the text. The label names depend on your collector:

```
{namespace="sibyl", container="backend"} |~ "\\| error +\\|"
```

For Datadog, tag the container's logs with an annotation:

```yaml
backend:
  podAnnotations:
    ad.datadoghq.com/backend.logs: '[{"source": "python", "service": "sibyl-api"}]'
```

## Error Tracking

When a request fails unexpectedly, the client gets a safe message and a request ID:

```json
{
  "error": "internal_error",
  "message": "An internal error occurred. Please try again later.",
  "request_id": "req_a1b2c3d4",
  "remediation": "Retry the command or inspect server logs with this request ID."
}
```

Search the backend logs for that ID. The `unhandled_exception` event has the same `request_id`, with
`path`, `method`, `error_type`, and `error_message`. The traceback is a separate entry from the web
server (uvicorn) at the same moment, without the request ID.

```bash
kubectl logs -n sibyl deploy/sibyl-backend | grep req_a1b2c3d4
```

## Metrics Endpoints

### Runtime Telemetry

| Endpoint                    | Who can read it                              | Format     |
| --------------------------- | -------------------------------------------- | ---------- |
| `/metrics`                  | Anyone with `SIBYL_METRICS_SCRAPE_TOKEN`     | Prometheus |
| `/api/telemetry/prometheus` | The [server's administrator](#read-the-logs) | Prometheus |
| `/api/telemetry/summary`    | The server's administrator                   | JSON       |

`/metrics` is at the root of the backend, on port 3334, not under `/api`. Set
`SIBYL_METRICS_SCRAPE_TOKEN` and send it as a bearer token or in the `X-Sibyl-Metrics-Token` header.
Without the token setting, `/metrics` answers `404`, except to requests from the same machine when
`SIBYL_ENVIRONMENT=development`.

Two limits to know when you read the numbers:

- **Counters are per process and reset on restart.** Scrape every backend pod, not one address that
  balances between them.
- **The separate worker has no metrics endpoint.** With Redis coordination, work that runs in the
  worker (jobs, reading documentation, memory extraction, and the model calls they make) is not in
  the backend's `/metrics`. Watch the queue from the backend with `sibyl_queue_depth` and
  `sibyl_worker_healthy`, and the worker itself through its logs.

The API also saves a summary once a minute to SurrealDB and keeps it for 24 hours. The web overview
page reads it.

The main metrics. Durations are in milliseconds, with `quantile` labels `0.5`, `0.95`, and `0.99`:

| Area       | Metrics                                                                                                                                               |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Requests   | `sibyl_api_requests_total`, `sibyl_api_request_duration_ms` (labels `method`, `route`, `status`, `status_family`)                                     |
| MCP tools  | `sibyl_mcp_tool_calls_total`, `sibyl_mcp_tool_call_duration_ms` (labels `tool` and `status`: `ok`, `refused`, `error`, or `cancelled`)                |
| SurrealDB  | `sibyl_surreal_queries_total`, `sibyl_surreal_query_duration_ms`, `sibyl_surreal_pool_wait_ms`, `sibyl_surreal_query_retries_total`                   |
| Memory     | `sibyl_memory_operations_total`, `sibyl_memory_operation_duration_ms`, `sibyl_memory_operation_results`                                               |
| Search     | `sibyl_search_operations_total`, `sibyl_search_operation_duration_ms`, `sibyl_search_operation_results`                                               |
| Jobs       | `sibyl_jobs_enqueued_total`, `sibyl_jobs_finished_total`, `sibyl_job_duration_ms`, `sibyl_queue_depth`, `sibyl_queue_healthy`, `sibyl_worker_healthy` |
| Sources    | `sibyl_crawler_runs_total`, `sibyl_crawler_run_duration_ms`, `sibyl_crawler_documents_total`, `sibyl_crawler_errors_total`                            |
| Models     | `sibyl_llm_calls_total`, `sibyl_llm_call_duration_ms`, `sibyl_llm_input_tokens_total`, `sibyl_llm_output_tokens_total`                                |
| WebSockets | `sibyl_websocket_active_connections`, `sibyl_websocket_broadcasts_total`                                                                              |
| Process    | `sibyl_build_info`, and gauges that start with `sibyl_process_`                                                                                       |

In `status`, `refused` means that the caller was told why, such as a missing project. `error` means
that the server failed. The web app does not count refusals or 4xx answers as failures.

A request to `/mcp` is also counted under Requests, usually with status `200`, because MCP puts a
tool's failure inside the answer.

### Project Metrics

```
GET /api/metrics/projects/{project_id}
```

Task figures for one project, for people rather than for a scraper: counts by status and priority,
assignees, tasks created and completed in the last 7 days, and completions over the last 14 days.

### Organization Metrics

```
GET /api/metrics
```

The same figures across the organization's projects, with the top assignees and a summary of each
project.

## Prometheus

With the Prometheus Operator, this ServiceMonitor scrapes every backend pod. Put the value of
`SIBYL_METRICS_SCRAPE_TOKEN` in the `sibyl-metrics` Secret as `token`, and in the backend's own
Secret under its variable name.

```yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: sibyl
  namespace: sibyl
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: sibyl
      # Without this, the frontend Service matches too.
      app.kubernetes.io/component: backend
  endpoints:
    - port: http
      path: /metrics
      interval: 30s
      authorization:
        type: Bearer
        credentials:
          name: sibyl-metrics
          key: token
```

If you enable `networkPolicy`, add the Prometheus pods to `networkPolicy.ingress.from`.

## Alerts

Sibyl ships no alert rules. These are starting points; adjust the numbers to your own traffic.

| Condition                       | Start with | Query or source                                                                                          |
| ------------------------------- | ---------- | -------------------------------------------------------------------------------------------------------- |
| Backend pod not ready           | 2 minutes  | Kubernetes pod status, or `/api/health/ready`                                                            |
| Requests failing (5xx)          | Over 5%    | `sum(rate(sibyl_api_requests_total{status_family="5xx"}[5m])) / sum(rate(sibyl_api_requests_total[5m]))` |
| Slow requests (95th percentile) | Over 5 s   | `max by (route) (sibyl_api_request_duration_ms{quantile="0.95"})`                                        |
| No healthy worker               | 5 minutes  | `max(sibyl_worker_healthy) == 0`                                                                         |
| Jobs piling up                  | Growing    | `max(sibyl_queue_depth)`                                                                                 |
| Backup or restore drill failed  | Any        | Failed Jobs in Kubernetes. See [Restore Drill](../admin/backup-restore.md#restore-drill)                 |

## Startup Messages

A backend that starts normally logs, among others, these events:

```
Bootstrapping Surreal auth schema
Bootstrapping Surreal content schema
Coordination broker ready
```

What happens when a dependency is missing at startup depends on which one:

- **SurrealDB unreachable, or a schema migration fails:** the log says
  `Surreal auth schema bootstrap failed` or `Surreal content schema bootstrap failed` with the
  reason, and the server stops. In `development` it keeps running and reports `not_ready`, unless
  the failure is an index rebuild, which stops it everywhere. See
  [Schema Issues](./troubleshooting.md#schema-issues).
- **Redis unreachable (with Redis coordination):** the server logs
  `Coordination broker unavailable`, keeps running, and reports `not_ready`. Once Redis is back,
  check `/api/health/ready` and restart the backend if it does not recover.

## Recovery on Startup

When the backend starts, it looks for [folders](../guide/sources.md#local-folders) that it was
reading when a crash or restart cut that off:

- A source that no running job owns is logged as `Recovered orphaned source`. It is marked partial
  if documents were stored, and otherwise set back to pending. Read the folder again to add the
  files that are missing.
- A source that a live job still reads is left alone.
- A [website](../guide/sources.md#websites) that version 1.11 or earlier was still crawling, or was
  going to crawl, is marked partial if pages were stored, and otherwise failed.
- `Startup recovery complete` reports the counts. `No stuck sources found during startup recovery`
  means there was nothing to do.
