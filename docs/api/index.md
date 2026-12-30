# Sibyl API

Build on Sibyl from your own code, or connect an agent to it. This page takes you to a first
authenticated request, helps you choose between REST and MCP, and explains what all endpoints have
in common.

Every server describes its complete REST API at `/api/docs`, with a machine-readable version at
`/api/openapi.json`. The pages here cover the endpoints people build on.

## Make a First Request

Set the address of your server, and create an API key. You need to be signed in with
`sibyl auth login`, as an owner or admin of the organization:

```bash
SERVER=http://localhost:3334
TOKEN=$(sibyl auth api-key create --name "first request" --scopes mcp,api:write | jq -r .api_key)
```

A member cannot create a key, but can use the key of a [bot account](../guide/bot-accounts.md) or
the token from [signing in](./auth-jwt.md#sign-in-with-a-password). Ask the server who you are:

```bash
curl -s "$SERVER/api/auth/me" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "user": { "id": "4f4b1383-db51-4548-a2e7-b5d69a78d196", "name": "Ada", "is_admin": true, ... },
  "organization": { "id": "158de1d8-fcde-4bdd-9803-14a12e7e5fd7", "slug": "storefront", ... },
  "org_role": "owner",
  "handle": "ada",
  "inbox": "@ada"
}
```

Then search your memories:

```bash
curl -s "$SERVER/api/search" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"query": "why are session cookies lax", "limit": 3}'
```

The same search as an MCP tool call:

```bash
curl -s "$SERVER/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "search",
      "arguments": { "query": "why are session cookies lax", "all_projects": true, "limit": 3 }
    }
  }'
```

## REST or MCP?

Both work on the same data, with the same accounts, roles, and project access. Use REST when your
own code decides what to call, and MCP when a model does.

|                       | REST, under `/api`                                         | MCP, at `/mcp`                                       |
| --------------------- | ---------------------------------------------------------- | ---------------------------------------------------- |
| Made for              | Applications, scripts, and CI jobs                         | AI assistants and agents                             |
| What it offers        | Everything the web app and the `sibyl` command can do      | 20 tools that a model can read about and choose from |
| A new entry is stored | Before the answer                                          | Before the answer                                    |
| A refused call        | A status code, an error code, and the reason               | `isError: true` and [the reason](#errors-over-mcp)   |
| Long lists            | Paging with `limit` and `offset`                           | Up to `limit` results                                |
| Key scope             | `api:write`, or `api:read` for a key that only makes `GET` | `mcp`                                                |

### MCP Tools

| Tool                                                                 | Purpose                                                        |
| -------------------------------------------------------------------- | -------------------------------------------------------------- |
| [`context`](./mcp-context.md)                                        | Gather what an agent should know before it starts on a goal    |
| [`remember`](./mcp-remember.md)                                      | Save a decision, lesson, or fact                               |
| [`reflect`](./mcp-reflect.md)                                        | Turn session notes into proposed memories                      |
| [`search`](./mcp-search.md)                                          | Find memories, tasks, and imported documents                   |
| [`explore`](./mcp-explore.md)                                        | List entries, and see what one links to                        |
| [`expand_neighbors`, `fetch_slice`](./mcp-traverse.md)               | Find what surrounds an entry, and read one in full             |
| [`add`](./mcp-add.md)                                                | Create a task, an epic, or another kind of entry               |
| [`change_task`, `analyze_tasks`](./mcp-change-task.md)               | Move, edit and hand over tasks, and plan them                  |
| [`correct_memory`, `cite`](./mcp-correct-memory.md)                  | Fix, hide or restore a memory, and say which ones helped       |
| [`crawl_docs`](./mcp-crawl-docs.md)                                  | Read a documentation site                                      |
| [`read_messages`, `send_message`, `list_inboxes`](./mcp-messages.md) | Read and write messages between the agents of different people |
| [`synthesis_plan`, `_draft`, `_verify`](./mcp-synthesis.md)          | Build a document from memories, with a source for every line   |
| [`logs`](./mcp-logs.md)                                              | Read recent server logs, for server administrators             |

Two resources, `sibyl://health` and `sibyl://stats`, report the server's health and how many entries
of each type the organization has.

The server also declares the
[Skills extension](https://modelcontextprotocol.io/extensions/skills/overview),
`io.modelcontextprotocol/skills`, and offers [one skill](../guide/mcp.md#skill) that explains the
tools to an agent. Its text is also an ordinary resource, `skill://sibyl-tools/SKILL.md`.

[Connect an MCP Client](../guide/mcp.md) covers Claude Code, Cursor, and other clients. For a client
of your own: `/mcp` speaks streamable HTTP and keeps no session. It accepts only `POST`, the
`Accept` header has to allow both `application/json` and `text/event-stream`, and each answer
arrives as one event, on a line that starts with `data: `.

### REST Endpoints

| Page                             | Endpoints                                  |
| -------------------------------- | ------------------------------------------ |
| [Memory](./rest-memory.md)       | `/api/memory`, `/api/context`              |
| [Search](./rest-search.md)       | `/api/search`                              |
| [Tasks](./rest-tasks.md)         | `/api/tasks`, `/api/epics`                 |
| [Projects](./rest-projects.md)   | `/api/entities?entity_type=project`        |
| [Entities](./rest-entities.md)   | `/api/entities`                            |
| [Synthesis](./rest-synthesis.md) | `/api/synthesis`                           |
| [Sessions](./auth-jwt.md)        | `/api/auth`, `/api/users`                  |
| [API Keys](./auth-api-keys.md)   | `/api/auth/api-keys`, `/api/bots`          |
| [Roles](./auth-authorization.md) | `/api/projects`, `/api/teams`, `/api/orgs` |

These have no page here. Read about them at `/api/docs` on your server:

| Paths                                       | What they do                                                           |
| ------------------------------------------- | ---------------------------------------------------------------------- |
| `/api/net`                                  | Agent messaging and handoffs. See [sibylnet](../guide/sibylnet.md)     |
| `/api/continuity`, `/api/artifacts`         | Why work is waiting and what settles it, and reports used as evidence  |
| `/api/sources`, `/api/rag`                  | Crawl [documentation sites](../guide/sources.md), and read their pages |
| `/api/ingestion`                            | Import mail archives and documents                                     |
| `/api/graph`                                | Everything you can see as one map, and nodes, edges, and counts        |
| `/api/session/bundle`                       | The starting context the CLI gives an agent                            |
| `/api/resolve/{prefix}`                     | Turn a shortened ID into a full one                                    |
| `/api/metrics`, `/api/activity/team`        | Project, organization, and team activity                               |
| `/api/jobs`                                 | Background job status, for owners and admins                           |
| `/api/backups`, `/api/archive-imports`      | Backups and archive checks                                             |
| `/api/settings`, `/api/setup`               | Server settings and first-run setup                                    |
| `/api/admin`, `/api/logs`, `/api/telemetry` | Operations and diagnostics                                             |

## Credentials

Send any credential in the same header, `Authorization: Bearer <credential>`.

| You are building                                      | Use                                                               |
| ----------------------------------------------------- | ----------------------------------------------------------------- |
| A script, a CI job, or an agent that works as you     | An [API key](./auth-api-keys.md)                                  |
| An agent that needs an identity and access of its own | The API key of a [bot account](./auth-api-keys.md#bot-accounts)   |
| An app where people sign in                           | A [session](./auth-jwt.md), which gives short-lived tokens        |
| An MCP client that can open a browser                 | Nothing. [It signs in by itself](../guide/mcp.md#browser-sign-in) |

Each credential works in one organization, and no request reaches two.
[Roles and Permissions](./auth-authorization.md) decide the rest.

## IDs

| Entry                           | What its ID looks like                                                                   |
| ------------------------------- | ---------------------------------------------------------------------------------------- |
| Project, epic, decision, others | The type and 12 characters: `project_ff36e7926972`                                       |
| Task                            | A UUID from `POST /api/tasks`, `task_` and 12 characters from the MCP tools              |
| Raw memory                      | A UUID. Search and context write it as `raw_memory:<uuid>`, which the MCP tools take too |

`GET /api/resolve/{prefix}` turns the first characters of an entity's ID into the full one.

## Errors

REST errors have one shape:

```json
{
  "error": "not_found",
  "message": "Entity not found: decision_1a2b3c4d5e6f",
  "request_id": "req_55303bcd5590",
  "remediation": "Check the ID or prefix and try again."
}
```

- `error` is a stable code. Branch on it in your client.
- `message` is for people. The server puts a general message in its place when the original could
  reveal a credential, a file path, or a query.
- `remediation` is a short hint, when there is one.
- `details` appears when there is more to say, such as `field` on a validation error, or `expected`
  and `actual` on a role that is too low.
- `request_id` is also in the `X-Request-ID` response header. Quote it when you report a problem, or
  send your own `X-Request-ID` to use an ID from your side.

| Status | Usual `error` code        | Meaning                                                   |
| ------ | ------------------------- | --------------------------------------------------------- |
| 400    | `invalid_request`         | A parameter is wrong, or two of them conflict             |
| 401    | `authentication_required` | The credential is missing, invalid, expired, or revoked   |
| 403    | `forbidden`               | Your role, key scope, or project access does not allow it |
| 404    | `not_found`               | It does not exist, or you may not see it                  |
| 409    | `conflict`                | Another write got there first                             |
| 422    | `validation_error`        | The request has a missing, unknown, or invalid field      |
| 429    | `rate_limited`            | Too many requests                                         |
| 500    | `internal_error`          | The server failed                                         |
| 503    | `internal_error`          | A service the request needs is unavailable                |

Some failures have a code of their own. You will meet two of them on writes, both with status 409:

- `entity_locked`: another request is changing the same entry. Retry it.
- `revision_conflict`: the entry changed since the `expected_revision` you sent. Read it again, then
  decide.

Three answers do not have this shape. A path that does not exist and a refused
`POST /api/auth/refresh` both return `{"detail": "..."}`. `POST /api/auth/device/token` returns
`{"error": "..."}`, as OAuth device login specifies.

### Errors Over MCP

A tool that cannot do what you asked returns `isError: true` and the reason:

```text
Error executing tool search: Project access denied: project_ff36e7926972
```

Each tool's page lists the reasons it gives. The tools that save or change something can also answer
with `success: false` and a `message`.

A tool ignores the arguments that it does not have, because some clients add their own to every
call. `ignored_arguments` in the answer names them. A call that saves or changes something is
refused, and nothing is done, if the tool does not know an argument of one of these kinds:

- Who can read it: a name with `scope`, `visibility`, `private`, `public`, `shared`, `audience`, or
  `reader` in it. To choose who can read a memory, use the `memory_scope` argument.
- Only a trial: a name with `dry_run`, `dryRun`, `preview`, or `simulate` in it, unless its value is
  `false`. Such a call has no trial run.
- A mistake: a name that is almost one that the tool has, such as `learning` for `learnings`, or the
  `data` that the earlier tool `manage` took. It is ignored if its value is `null`, or if you also
  sent the argument that it looks like.

Only REST reads the scope from `metadata`. So `add` and `remember` refuse `memory_scope` and
`scope_key` there, and any other key with one of the words about readers if its value says who
reads: `true`, `false`, or an audience such as `private`, `team`, or `everyone`. With any other
value the key is yours, such as a `public_url` with an address or a `scope` of `frontend`.

An entry that you may not read has the same answer as one that does not exist.

When the text ends at the tool's name, as in `Error executing tool search`, the server itself
failed. The cause is only in its log, which an administrator of the server can read with
`sibyl logs tail` or the [`logs`](./mcp-logs.md) tool.

## Retries

Send an `Idempotency-Key` header, up to 255 characters, and you can repeat a write after a timeout
without writing twice: the same key returns the first response again. These writes accept it:

- creating entities
- creating and changing tasks
- saving and correcting raw memories
- saving what `reflect` proposes, or a synthesis
- recording an agent's run
- publishing artifacts
- posting sibylnet messages

The server keeps keys apart by organization, caller, method, and path. Three answers, all 409, tell
you more:

| `error`                               | Meaning                                                                                    |
| ------------------------------------- | ------------------------------------------------------------------------------------------ |
| `idempotency_in_progress`             | The first request is still running                                                         |
| `conflict`                            | The key was already used with a different body                                             |
| `idempotency_reconciliation_required` | The write may already be saved. Look for the entry before you retry, and keep the same key |

A retry after a request that was cut off runs the write again, unless you send
`?replay_interrupted=false`. Then it gets `idempotency_reconciliation_required`. A retry after a
`5xx` answer runs again too. A `5xx` does not say whether the write was saved, so keep your copy and
send it again with the same key.

The second run finishes what the first one saved, so a memory, a message, an entity, a task or a
task note is there once. A reflection or a synthesis can be saved twice, so look for the first copy
before you retry one of those. When the server knows that it saved one of these two but could not
store the answer, it returns `idempotency_reconciliation_required` at once, and `sibyl` does not
send the write again by itself. The same goes for a new entity or raw memory that was sent with
`?replay_interrupted=false`.

## Limits

Only the sign-in and password endpoints limit how often you call them:

| Endpoint                                                                      | Limit     |
| ----------------------------------------------------------------------------- | --------- |
| `POST /api/auth/local/login`, `POST /api/users/password/reset`                | 5/minute  |
| `POST /api/auth/local/signup`, `POST /api/users/password/reset/confirm`       | 10/minute |
| `POST /api/auth/device`, `POST /api/auth/device/verify`, `POST /_oauth/login` | 10/minute |
| `POST /api/users/me/password`, `PATCH /api/auth/me`                           | 10/minute |
| `GET /api/auth/device/verify`, `POST /api/auth/refresh`                       | 30/minute |
| `POST /api/auth/device/token`                                                 | 60/minute |

The server counts per IP address, whatever token the request carries. Password changes and refreshes
come from someone with a session, so those count per account. The answer to a request over the limit
is 429 `rate_limited`, with no header that says when to retry, so wait a minute. An operator can
turn the limits off with `SIBYL_RATE_LIMIT_ENABLED=false`.

Search has no request limit, but recall and context requests that run at the same time do. Over that
limit you get 429 `recall_concurrency_limit_exceeded`. See [Memory](./rest-memory.md#limits).

## Live Updates

Connect a WebSocket to `/api/ws` to hear about changes in the organization as they happen. It
accepts a session's `sibyl_access_token` cookie or access token, and not an API key. Without a valid
session, or when its holder isn't a member of the organization, the server closes the connection
with code 1008. It does the same to an open connection before the next message, once the session has
ended or the person has been removed. Renewing an access token doesn't end the session, so the
connection stays open.

```javascript
// In a browser, the sign-in cookie goes along by itself.
const ws = new WebSocket("wss://sibyl.example.com/api/ws");

ws.onmessage = (message) => {
  const { event, data } = JSON.parse(message.data);
  if (event === "heartbeat") {
    ws.send(JSON.stringify({ type: "pong" }));
  } else if (event === "entity_updated") {
    // The event names the entity. Fetch it to read its content.
    console.log(data.id, data.entity_type);
  }
};
```

The server sends a `heartbeat` every 30 seconds and drops a client that does not answer with `pong`
within 10. Events carry IDs, types, and the names of changed fields, but no titles or content,
because every connection in the organization receives them.

To receive only some events, send `{"type": "subscribe", "topics": ["entity_updated"]}`. The topics
are:

- Entities and notes: `entity_created`, `entity_updated`, `entity_deleted`, `note_created`,
  `graph_updated`, `raw_capture_changed`
- Crawls and imports: `crawl_started`, `crawl_progress`, `crawl_complete`, `crawl_sync_complete`,
  `source_import_updated`
- Backups: `backup_started`, `backup_complete`, `backup_failed`
- Other: `search_complete`, `question_answered`, `net_message_posted`, `permission_changed`,
  `health_update`

## Health and Version

`GET /api/health` returns 200 and the server's `version` while the process is up.
`GET /api/health/ready` returns 200 when the server can also reach what it depends on, and 503 with
the failing check when it cannot. Neither needs a credential.

Every REST response has the version in `X-Sibyl-Version`. When the operator requires a minimum
version of the `sibyl` command, `X-Sibyl-Min-Client` names it.
