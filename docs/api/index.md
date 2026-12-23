# Sibyl API Reference

Sibyl is a shared memory for AI agents and the people who work with them. Its server, `sibyld`,
offers two programming interfaces on one port:

- **MCP tools**, for AI assistants and agents that speak the
  [Model Context Protocol](https://modelcontextprotocol.io).
- **A REST API**, for applications, scripts, and integrations. The Sibyl web app and the `sibyl`
  command line are both REST clients.

Both read and write the same data, and both apply the same accounts, roles, and project access.

## Architecture Overview

```
sibyld (port 3334)
|-- /api/*    --> REST API
|-- /api/ws   --> WebSocket for live updates
'-- /mcp      --> MCP server (streamable HTTP, 13 tools, 2 resources)
```

Background jobs run inside the server process by default. Set `SIBYL_COORDINATION_BACKEND=redis` to
run them in separate worker processes.

## Base URL

| Environment       | Base URL                                                |
| ----------------- | ------------------------------------------------------- |
| Local development | `http://localhost:3334`                                 |
| Production        | Your server's address, e.g. `https://sibyl.example.com` |

## API Interfaces

### MCP Tools (for Assistant Clients)

| Tool               | Purpose                                                          | Documentation                          |
| ------------------ | ---------------------------------------------------------------- | -------------------------------------- |
| `search`           | Search memories, tasks, and imported documents                   | [mcp-search.md](./mcp-search.md)       |
| `context`          | Gather what an agent should know before it starts on a goal      | [mcp-context.md](./mcp-context.md)     |
| `explore`          | List entities and follow their links                             | [mcp-explore.md](./mcp-explore.md)     |
| `expand_neighbors` | Find what surrounds memories you already have                    | [mcp-traverse.md](./mcp-traverse.md)   |
| `fetch_slice`      | Read one memory in full, or the part of it around a passage      | [mcp-traverse.md](./mcp-traverse.md)   |
| `remember`         | Save a decision, lesson, or fact as durable memory               | [mcp-remember.md](./mcp-remember.md)   |
| `add`              | Create any kind of entity, including tasks and epics             | [mcp-add.md](./mcp-add.md)             |
| `reflect`          | Turn session notes into proposed memories                        | [mcp-reflect.md](./mcp-reflect.md)     |
| `manage`           | Move tasks through their workflow, correct memories, crawl sites | [mcp-manage.md](./mcp-manage.md)       |
| `synthesis_plan`   | Outline a document from stored memories                          | [mcp-synthesis.md](./mcp-synthesis.md) |
| `synthesis_draft`  | Write that document with a citation for each source              | [mcp-synthesis.md](./mcp-synthesis.md) |
| `synthesis_verify` | Check a draft's citations and report gaps                        | [mcp-synthesis.md](./mcp-synthesis.md) |
| `logs`             | Read recent server logs (server administrators only)             | [mcp-logs.md](./mcp-logs.md)           |

**MCP endpoint:** `POST /mcp`. The server keeps no session between requests, so `GET /mcp` returns
405 and any server replica can answer any call. To connect an assistant, see
[MCP configuration](../guide/mcp-configuration.md).

The MCP server also exposes two resources: `sibyl://health` (connectivity and entity counts) and
`sibyl://stats` (counts for the caller's organization).

### REST API (for Applications)

These pages cover the most used parts of the REST API:

| Category  | Endpoints                              | Documentation                                   |
| --------- | -------------------------------------- | ----------------------------------------------- |
| Entities  | `/api/entities`                        | [rest-entities.md](./rest-entities.md)          |
| Tasks     | `/api/tasks`, `/api/epics`             | [rest-tasks.md](./rest-tasks.md)                |
| Projects  | `/api/entities?entity_type=project`    | [rest-projects.md](./rest-projects.md)          |
| Search    | `/api/search`                          | [rest-search.md](./rest-search.md)              |
| Memory    | `/api/memory`, `/api/context`          | [rest-memory.md](./rest-memory.md)              |
| Synthesis | `/api/synthesis`                       | [rest-synthesis.md](./rest-synthesis.md)        |
| Accounts  | `/api/auth`, `/api/users`, `/api/bots` | [Authentication](#authentication-authorization) |

A running server describes every endpoint at `/api/docs` (Swagger UI), `/api/redoc`, and
`/api/openapi.json`. Paths in the OpenAPI document leave out the `/api` prefix.

#### Endpoints Without a Page Here

| Paths                                       | What they do                                                               |
| ------------------------------------------- | -------------------------------------------------------------------------- |
| `/api/net`                                  | Agent messaging and handoffs. See [sibylnet](../guide/sibylnet.md)         |
| `/api/continuity`                           | Why work is parked and what settles it                                     |
| `/api/sources`                              | Add, crawl, and link documentation sites                                   |
| `/api/rag`                                  | Search and read the pages those crawls stored                              |
| `/api/ingestion`                            | Import mail archives and documents. See [`sibyl ingest`](../cli/ingest.md) |
| `/api/graph`                                | Nodes, edges, and clusters for drawing the knowledge graph                 |
| `/api/session/bundle`                       | The starting context the CLI hands an agent                                |
| `/api/resolve/{prefix}`                     | Turn a shortened ID into a full one                                        |
| `/api/metrics`, `/api/activity/team`        | Project, organization, and team activity figures                           |
| `/api/orgs`, `/api/invitations`             | Organizations, members, and invitations                                    |
| `/api/jobs`                                 | Background job status (owners and admins)                                  |
| `/api/backups`, `/api/archive-imports`      | Backups and archive checks                                                 |
| `/api/settings`, `/api/setup`               | Server settings and first-run setup                                        |
| `/api/admin`, `/api/logs`, `/api/telemetry` | Operations and diagnostics                                                 |
| `/api/artifacts`                            | Publish, revise, and share reports                                         |

### Health Checks

Neither endpoint needs a credential.

| Endpoint                | Answers                                                                             |
| ----------------------- | ----------------------------------------------------------------------------------- |
| `GET /api/health`       | 200 while the process is up, with the server `version`                              |
| `GET /api/health/ready` | 200 when the server can reach what it depends on, 503 with the failing check if not |

## Authentication & Authorization

| Topic                | Use it for                                     | Documentation                                       |
| -------------------- | ---------------------------------------------- | --------------------------------------------------- |
| Sessions (JWT)       | Browsers and interactive clients               | [auth-jwt.md](./auth-jwt.md)                        |
| GitHub and SSO login | Signing people in through an identity provider | [auth-jwt.md](./auth-jwt.md)                        |
| OAuth for MCP        | MCP clients that open a browser to sign in     | [auth-jwt.md](./auth-jwt.md#mcp-authentication)     |
| API keys             | Scripts, CI, and automation                    | [auth-api-keys.md](./auth-api-keys.md)              |
| Bot accounts         | Automation that needs its own identity         | [auth-api-keys.md](./auth-api-keys.md#bot-accounts) |
| Roles and access     | Who can read and change what                   | [auth-authorization.md](./auth-authorization.md)    |

### Quick Start

**REST API**, with an access token from login or an API key in the same header:

```bash
curl http://localhost:3334/api/entities \
  -H "Authorization: Bearer $TOKEN"
```

An API key needs the `api:read` scope for `GET` requests and `api:write` for everything else.
Searching is a `POST`, so it needs `api:write` too.

**MCP**, with an API key that has the `mcp` scope:

```bash
curl -X POST http://localhost:3334/mcp \
  -H "Authorization: Bearer $SIBYL_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-06-18" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "search",
      "arguments": {"query": "OAuth patterns", "all_projects": true}
    }
  }'
```

## Multi-Tenancy

An organization is Sibyl's outer boundary: no request reads or writes data in two organizations.

- Each organization's knowledge graph lives in its own SurrealDB namespace, named `org_<uuid_hex>`.
- Accounts, documents, and raw memories live in shared tables. Every query on them names the
  organization.
- A session token carries its organization in the `org` claim. To work in another organization,
  [switch the session](./auth-jwt.md#organization-context).
- An API key belongs to one organization for its whole life.

Inside an organization, [roles, projects, and memory scopes](./auth-authorization.md) decide who
sees what.

## Rate Limiting

Sibyl limits the sign-in endpoints. Other endpoints have no request limit.

| Endpoint                       | Limit     |
| ------------------------------ | --------- |
| `POST /api/auth/local/login`   | 5/minute  |
| `POST /api/auth/device`        | 10/minute |
| `POST /api/auth/device/token`  | 60/minute |
| `GET /api/auth/device/verify`  | 30/minute |
| `POST /api/auth/device/verify` | 10/minute |
| `POST /api/auth/refresh`       | 30/minute |
| `POST /_oauth/login`           | 10/minute |

The server counts per signed-in user, or per client IP address when nobody is signed in. A request
over the limit gets status 429 with the error code `rate_limited`. Responses carry no rate limit
headers, so wait a minute and retry. Operators can turn the limits off with
`SIBYL_RATE_LIMIT_ENABLED=false`.

Memory recall has a separate cap on requests running at the same time. Going over it returns 429
with the code `recall_concurrency_limit_exceeded`.

## Idempotent Requests

These writes accept an `Idempotency-Key` header of up to 255 characters: creating entities, creating
and changing tasks, capturing and correcting raw memory, publishing artifacts, and posting sibylnet
messages. Repeating a request with the same key returns the first response again, so a client can
retry after a timeout without writing twice. Keys are kept per organization, caller, method, and
path.

If the first attempt was cut off before it recorded its response, the retry runs the write again.
Send `?replay_interrupted=false`, where the endpoint offers it, to be told instead: the server
answers 409 `idempotency_reconciliation_required`. Look up the record the write was meant to create
before you go on, and do not switch to a new key.

Two more 409 answers are possible. `idempotency_in_progress` means the first request is still
running. `conflict` means the key was already used with a different request body.

## WebSocket Events

Connect to `/api/ws` to hear about changes in the organization as they happen. Authenticate with the
`sibyl_access_token` cookie or an `Authorization: Bearer` header holding an access token. API keys
are not accepted. A connection with no valid session is closed with code 1008.

```javascript
// Browsers send the sibyl_access_token cookie by themselves.
const ws = new WebSocket("ws://localhost:3334/api/ws");

ws.onmessage = (message) => {
  const { event, data } = JSON.parse(message.data);
  if (event === "heartbeat") {
    ws.send(JSON.stringify({ type: "pong" }));
    return;
  }
  if (event === "entity_updated") {
    // The event names the entity. Fetch it to read its content.
    console.log(data.id, data.entity_type);
  }
};
```

The server sends a `heartbeat` every 30 seconds and drops a client that does not answer with `pong`
within 10 seconds. Entity events carry IDs and types but no titles or content, because every
connection in the organization receives them.

To receive only some events, send `{"type": "subscribe", "topics": ["entity_updated"]}`. The topics
are the event names:

- Entities and notes: `entity_created`, `entity_updated`, `entity_deleted`, `entity_pending`,
  `note_created`, `note_pending`, `graph_updated`, `raw_capture_changed`
- Crawls and imports: `crawl_started`, `crawl_progress`, `crawl_complete`, `crawl_sync_complete`,
  `source_import_updated`
- Backups: `backup_started`, `backup_complete`, `backup_failed`
- Other: `search_complete`, `question_answered`, `net_message_posted`, `permission_changed`,
  `health_update`

## Error Responses

REST errors share one shape:

```json
{
  "error": "not_found",
  "message": "The requested resource was not found.",
  "request_id": "req_a1b2c3d4e5f6",
  "remediation": "Check the ID or prefix and try again."
}
```

- `error` is a stable code. Branch on this field in your client.
- `message` is for people. The server swaps in a generic message when the original could reveal a
  credential, a file path, or a query.
- `remediation` is a short hint, when there is one.
- `details` appears when there is something structured to say, such as `field` on a validation error
  or `expected` and `actual` on a refused role.
- `request_id` is also in the `X-Request-ID` response header. Quote it when you report a problem.
  Send your own `X-Request-ID` to use an ID from your side.

Two endpoints differ: `POST /api/auth/refresh` returns `{"detail": "..."}`, and
`POST /api/auth/device/token` returns `{"error": "..."}` as OAuth device login specifies.

| Status | Usual `error` code        | Meaning                                                 |
| ------ | ------------------------- | ------------------------------------------------------- |
| 400    | `invalid_request`         | A parameter is wrong or two of them conflict            |
| 401    | `authentication_required` | The credential is missing, invalid, expired, or revoked |
| 403    | `forbidden`               | The caller's role, scope, or project access is too low  |
| 404    | `not_found`               | It does not exist, or the caller may not see it         |
| 409    | `conflict`                | Another write got there first                           |
| 422    | `validation_error`        | The request body failed validation                      |
| 429    | `rate_limited`            | Too many requests                                       |
| 500    | `internal_error`          | The server failed                                       |
| 503    | `internal_error`          | A service the request needs is unavailable              |

Some failures have their own code. The two you will meet most on writes are both status 409:

- `entity_locked`: another request is changing the same record. Retry it.
- `revision_conflict`: the record changed since the `expected_revision` you sent. Read it again,
  then decide.

## Version Headers

Every REST response carries `X-Sibyl-Version`. When the operator sets a minimum client version, the
response also carries `X-Sibyl-Min-Client`.

## Configuration

A development server creates its own signing secret, so it can start with no configuration.
Production needs a secret, and the features that call a model need a provider key.

| Variable                     | Purpose                                                                   |
| ---------------------------- | ------------------------------------------------------------------------- |
| `SIBYL_JWT_SECRET`           | Signs access tokens. Required in production, at least 32 bytes            |
| `SIBYL_OPENAI_API_KEY`       | Embeddings with the default provider. Gemini and Amazon Bedrock also work |
| `SIBYL_MCP_AUTH_MODE`        | `auto` (default), `on`, or `off`. Production refuses `off`                |
| `SIBYL_COORDINATION_BACKEND` | `auto` (default), `local`, or `redis`                                     |
| `SIBYL_LOG_LEVEL`            | `DEBUG`, `INFO`, `WARNING`, or `ERROR`                                    |

The [environment reference](../deployment/environment.md) lists every variable.

## Next Steps

- [MCP Search Tool](./mcp-search.md)
- [MCP Context Tool](./mcp-context.md)
- [REST Entities API](./rest-entities.md)
- [Sessions and sign-in](./auth-jwt.md)
- [Roles and access](./auth-authorization.md)
