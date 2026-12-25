# Sibyl API Server

`sibyld` is the server behind [Sibyl](https://github.com/hyperb1iss/sibyl), cross-agent memory for a
whole team. It stores what people and agents learn (decisions, fixes, plans, tasks) in a knowledge
graph, and gives it back when someone works on something related.

AI tools talk to the server over MCP (Model Context Protocol). Applications, the web app, and the
`sibyl` command line use its REST API.

**Most people do not install this package by itself.** Start with
[Installation](https://hyperb1iss.github.io/sibyl/guide/installation.html) to run Sibyl on your own
machine, or [Deployment](https://hyperb1iss.github.io/sibyl/deployment/index.html) to run it for a
team. To connect to a server that is already running, you only need the
[`sibyl` CLI](https://hyperb1iss.github.io/sibyl/cli/setup.html).

This page is for people who change the server: how the code is organized, how to run and test it,
and what to watch out for.

## Run and Test It

First [set up a checkout](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md). Then, from
the root of the repository:

```bash
moon run dev              # Database, API, and web app
moon run api:serve        # Only the API, with the settings in your shell
moon run api:check        # Lint, type check, and tests
moon run api:test         # Only the tests. No server needed
moon run api:extended-test   # Five test files that api:test leaves out
```

## What It Serves

```
Port 3334
├── /mcp                 MCP server, for AI tools (streamable HTTP, 13 tools, one skill)
├── /api/*               REST API
├── /api/docs            Interactive REST documentation
├── /api/openapi.json    OpenAPI document
├── /api/ws              WebSocket, with changes as they happen
├── /api/health          Health check
└── /metrics             Prometheus metrics
```

The [API reference](https://hyperb1iss.github.io/sibyl/api/index.html) covers every tool, the REST
endpoints, and how to authenticate. `sibyld --help` lists the commands for running a server, moving
its data, and creating sample data.

## How the Code Is Organized

A request arrives in `api/routes/` or `mcp_tools/`, is checked by `auth/`, and reads or writes
through `persistence/` or `sibyl-core`. Slow work goes to `jobs/`. Under `src/sibyl/`:

| Directory       | Purpose                                                                       |
| --------------- | ----------------------------------------------------------------------------- |
| `api/`          | The REST application: `routes/`, request `schemas/`, WebSocket, rate limits   |
| `mcp_tools/`    | MCP tools, and in `skills/` the skill that teaches a client to use them       |
| `auth/`         | Sessions, API keys, single sign-on, roles                                     |
| `persistence/`  | Accounts, settings, content, backups, and other reads and writes to SurrealDB |
| `services/`     | Document imports, server settings, and other logic that routes and jobs share |
| `jobs/`         | Background jobs: crawls, backups, embeddings, and the nightly memory review   |
| `coordination/` | Job queue, locks, and messages between processes, in memory or in Redis       |
| `crawler/`      | Crawls documentation sites                                                    |
| `ingestion/`    | Turns Markdown files into entities and relationships                          |
| `ai/`           | Model settings                                                                |
| `email/`        | Outgoing mail, such as password resets                                        |
| `cli/`          | The `sibyld` command                                                          |
| `generator/`    | Sample data                                                                   |

Models, search, and the graph itself are in
[`sibyl-core`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/README.md).

## What to Watch Out For

**Routes check access themselves.** The server connects to SurrealDB as a system user, which table
permissions do not limit. Every route must filter by organization, project, and user:

```python
from sibyl.auth.dependencies import get_auth_context, get_current_organization, require_org_role
from sibyl.auth.authorization import verify_entity_project_access
```

The database schema also defines table permissions for direct access by limited users. API keys,
sessions, tokens, and system settings are closed to them.

**Every graph operation names its organization.** Each organization has its own SurrealDB namespace.
Without the ID, a query reads the wrong one.

```python
from sibyl_core.services.graph import EntityManager
from sibyl_core.services.graph_client import get_surreal_graph_client

client = await get_surreal_graph_client(str(org.id))
manager = EntityManager(client, group_id=str(org.id))
```

`get_surreal_graph_client` returns a pool of connections for that organization, so queries can run
at the same time. Do not share a client between organizations.

**Without a database setting, data stays in memory.** `api:serve` and `sibyld serve` keep data only
if you set `SIBYL_SURREAL_URL` or `SIBYL_SURREAL_DATA_DIR`, or pass `--embedded`, which uses
`~/.sibyl/data/surreal`. `moon run dev` sets the URL for you.

**One process runs everything, until you add Redis.** To run several API processes, or jobs on their
own machine, set `SIBYL_COORDINATION_BACKEND=redis` with `SIBYL_REDIS_HOST` and `SIBYL_REDIS_PORT`
(default 6381), and start workers with `sibyld worker`. With the default `auto`, setting any Redis
variable chooses Redis. Code that keeps state in the process has to work in both cases.

**Environment variables win over saved settings.** An administrator can choose models in the web app
or through `/api/settings/ai/llm`. Trying to change a setting that a variable controls returns `409`
with `locked_by_env`.

[Environment Variables](https://hyperb1iss.github.io/sibyl/deployment/environment.html) lists all
the settings, with their defaults.

## Archive Checks

Before memories move from one Sibyl server to another, the archive check says what would happen to
each record. It saves a plan and changes no memories. The endpoint that applies a plan does not
exist yet.

| Endpoint                            | Purpose                                  |
| ----------------------------------- | ---------------------------------------- |
| `POST /api/archive-imports/check`   | Uploads an archive and saves the plan    |
| `GET /api/archive-imports/{run_id}` | Returns the counts and digests of a plan |

Send the check as `multipart/form-data` with two parts: `archive`, the exported file, and `options`,
a JSON object:

```json
{
  "mappings": {
    "source_private_owner_id": "<user ID on the old server>",
    "projects": {},
    "teams": {},
    "quarantine": {
      "memory_scope": "private",
      "scope_key": "<your user ID on this server>"
    }
  },
  "conflict_policy": "additive"
}
```

- `projects` and `teams` map names in the archive to projects and teams here that you can write to.
- Private memories of the old owner become yours.
- Protected or retired records, and records that depend on them, are quarantined: set aside in your
  private scope.

You need the owner, admin, or member role. Your API key's project and memory limits apply.

An `Idempotency-Key` header makes a retry return the original plan. The same key with a different
request or API key returns `409`. An invalid archive returns `422`, and one that is too large
returns `413`. Limits are the settings that start with `SIBYL_ARCHIVE_IMPORT_`. Raise
`SIBYL_ARCHIVE_IMPORT_METADATA_TRANSACTION_BYTES` (4 MiB over HTTP, 64 MiB over WebSocket or with
the built-in database) only as far as your SurrealDB server accepts.

You can read a plan with any valid session or API key of yours that has read access, even after the
key that created it is revoked.

## License

[Apache 2.0](https://github.com/hyperb1iss/sibyl/blob/main/LICENSE)
