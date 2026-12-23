# Sibyl API Server

`sibyld` is the server behind [Sibyl](https://github.com/hyperb1iss/sibyl), shared memory for AI
coding tools. It stores what people and agents learn (decisions, fixes, plans, tasks) in a knowledge
graph, and gives it back when someone works on something related.

AI tools talk to the server over MCP (Model Context Protocol). Applications, the web app, and the
`sibyl` command line use its REST API.

**Most people do not install this package by itself.** Start with
[Installation](https://hyperb1iss.github.io/sibyl/guide/installation.html) to run Sibyl on your own
machine, or [Deployment](https://hyperb1iss.github.io/sibyl/deployment/index.html) to run it for a
team. To connect to a server that is already running, you only need the
[`sibyl` CLI](https://hyperb1iss.github.io/sibyl/cli/setup.html).

This page is for people who run or change the server from source.

## Quick Reference

```bash
# Install the server and the CLI on one machine, without the web app
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh -s -- --daemon

# From a checkout of the repository
moon run dev              # Database, API, and web app
moon run api:serve        # Only the API
moon run api:test         # Tests
moon run api:lint         # Lint
moon run api:typecheck    # Type check
```

[CONTRIBUTING](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md) explains how to set up
a checkout.

## What It Serves

```
Port 3334
├── /mcp                 MCP server, for AI tools (streamable HTTP, 13 tools)
├── /api/*               REST API
├── /api/docs            Interactive REST documentation
├── /api/openapi.json    OpenAPI document
├── /api/ws              WebSocket, with changes as they happen
├── /api/health          Health check
└── /metrics             Prometheus metrics
```

The same process runs the background jobs: crawling documentation, making backups, and the nightly
review of new memories.

The [API reference](https://hyperb1iss.github.io/sibyl/api/index.html) covers every tool, the REST
endpoints, and how to authenticate.

## CLI Commands

```bash
sibyld serve                # Start the server
sibyld serve --embedded     # Start it with its own built-in database, in ~/.sibyl/data/surreal
sibyld worker               # Start a separate job worker (needs Redis)
sibyld up                   # Start the local database and the API
sibyld down                 # Stop them
sibyld setup                # Check this machine and guide you through setup
sibyld db backup            # Back up the graph database
sibyld migrate export ...   # Write a migration archive
sibyld migrate import ...   # Read one into another server
sibyld generate realistic   # Create sample data
```

Run any of them with `--help` for the options.

## Configuration

Settings come from environment variables. These get a server going:

```bash
SIBYL_JWT_SECRET=...                       # Signs sessions. Required in production

# Where data is stored. Without this or SIBYL_SURREAL_DATA_DIR,
# data stays in memory and is lost when the server stops.
SIBYL_SURREAL_URL=ws://127.0.0.1:8000/rpc
SIBYL_SURREAL_USERNAME=root
SIBYL_SURREAL_PASSWORD=...

# The language model, used for crawling and for reviewing memories
SIBYL_LLM_PROVIDER=anthropic               # anthropic, openai, gemini, or bedrock
SIBYL_ANTHROPIC_API_KEY=...

# Embeddings, used to search by meaning
SIBYL_EMBEDDING_PROVIDER=openai            # openai, gemini, or bedrock
SIBYL_OPENAI_API_KEY=...
```

Gemini keys go in `SIBYL_GEMINI_API_KEY`, `GEMINI_API_KEY`, or `GOOGLE_API_KEY`. Amazon Bedrock
needs no key: it uses your AWS credentials and `AWS_REGION`.

[Environment Variables](https://hyperb1iss.github.io/sibyl/deployment/environment.html) lists all of
them, with defaults.

**Changing the embedding model.** Vectors from different models cannot be compared. After a change,
a background job makes the stored vectors again with the new model. Until a text has its new vector,
it is found only by its words. Read
[Changing the Embedding Model](https://hyperb1iss.github.io/sibyl/deployment/environment.html#changing-the-embedding-model)
first, because a change of dimensions can need an extra step.

**Model settings in the web app.** An administrator can also choose models in the web app or through
`/api/settings/ai/llm`. They apply to the whole server. An environment variable always wins, and
trying to change a setting it controls returns `409` with `locked_by_env`.

## Runtime Modes

By default everything runs in one process, and you need no Redis. That covers one machine and small
teams.

To run several API processes, or jobs on their own machine, set `SIBYL_COORDINATION_BACKEND=redis`
with `SIBYL_REDIS_HOST` and `SIBYL_REDIS_PORT` (default 6381). Then start one or more workers with
`sibyld worker`. With the default `auto`, the server chooses Redis when you set any Redis variable.

## Key Directories

Under `src/sibyl/`:

| Directory       | Purpose                                                                 |
| --------------- | ----------------------------------------------------------------------- |
| `api/routes/`   | REST endpoints                                                          |
| `mcp_tools/`    | MCP tools                                                               |
| `auth/`         | Sessions, API keys, single sign-on, roles                               |
| `persistence/`  | Everything that reads or writes SurrealDB                               |
| `crawler/`      | Crawls documentation sites                                              |
| `ingestion/`    | Imports mail and other sources                                          |
| `jobs/`         | Background jobs                                                         |
| `coordination/` | Job queue, locks, and messages between processes, in memory or in Redis |
| `ai/`           | Model settings                                                          |
| `cli/`          | The `sibyld` command                                                    |
| `email/`        | Outgoing mail, such as password resets                                  |
| `generator/`    | Sample data                                                             |

Models, search, and the graph itself are in
[`sibyl-core`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/README.md).

## Key Patterns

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

**Routes check access themselves.** The server connects to SurrealDB as a system user, which table
permissions do not limit. Every route must filter by organization, project, and user:

```python
from sibyl.auth.dependencies import get_auth_context, get_current_organization, require_org_role
from sibyl.auth.authorization import verify_entity_project_access
```

The database schema also defines table permissions for direct access by limited users. API keys,
sessions, tokens, and system settings are closed to them.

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
