# Settings Reference

Every environment variable that configures a Sibyl server (`sibyld`) and its worker, starting with
the ones you need first. On Kubernetes, the [Helm chart](./helm-chart.md) sets many of them from its
own values.

## What to Set First

A production server needs these. Everything further down has a default that works.

| Variable                                           | Required                                  | Set it to                                                                        |
| -------------------------------------------------- | ----------------------------------------- | -------------------------------------------------------------------------------- |
| `SIBYL_ENVIRONMENT`                                | **Yes**                                   | `production`                                                                     |
| `SIBYL_JWT_SECRET`                                 | **Yes**                                   | The output of `openssl rand -hex 32`. Signs everyone's sign-in                   |
| `SIBYL_SETTINGS_KEY`                               | **Yes**, on servers that share a database | Another `openssl rand -hex 32`. [Keep a copy](#settings-key)                     |
| `SIBYL_SURREAL_URL`                                | **Yes**                                   | The database, such as `ws://surrealdb:8000/rpc`                                  |
| `SIBYL_SURREAL_USERNAME`, `SIBYL_SURREAL_PASSWORD` | **Yes**                                   | A root login of that database                                                    |
| `SIBYL_PUBLIC_URL`                                 | **Yes**                                   | The address people open, such as `https://sibyl.example.com`                     |
| `SIBYL_LOCAL_AUTH_ENABLED`, or `SIBYL_OIDC`        | **One of them**                           | `true` for sign-in with passwords, or your [single sign-on](./single-sign-on.md) |
| `SIBYL_ANTHROPIC_API_KEY`, `SIBYL_OPENAI_API_KEY`  | Unless you save them in the web app       | Keys for the default models                                                      |
| `SIBYL_FORWARDED_ALLOW_IPS`                        | Behind a proxy                            | The [address of the proxy](#trusted-proxies), and nothing else                   |

As an env file:

```bash
SIBYL_ENVIRONMENT=production
SIBYL_PUBLIC_URL=https://sibyl.example.com
SIBYL_LOCAL_AUTH_ENABLED=true

# Each from: openssl rand -hex 32
SIBYL_JWT_SECRET=<64 hexadecimal characters>
SIBYL_SETTINGS_KEY=<64 other hexadecimal characters>

SIBYL_SURREAL_URL=ws://surrealdb.internal:8000/rpc
SIBYL_SURREAL_USERNAME=root
SIBYL_SURREAL_PASSWORD=<password>

SIBYL_ANTHROPIC_API_KEY=sk-ant-...
SIBYL_OPENAI_API_KEY=sk-...

# The ingress controller's own addresses, never the pod CIDR
SIBYL_FORWARDED_ALLOW_IPS=10.250.0.0/28
```

`SIBYL_ENVIRONMENT=production` turns on safety checks. The server then refuses to start, and the log
says why:

- without `SIBYL_JWT_SECRET`, with one shorter than 32 bytes, or with a space or line break around
  it;
- with `SIBYL_DISABLE_AUTH=true`, `SIBYL_MCP_AUTH_MODE=off`, or `SIBYL_COOKIE_SECURE=false`;
- with one of the example SurrealDB passwords, or with in-memory storage.

## How Sibyl Reads Them

A variable that is set wins over the default in the tables below. Provider keys, language models,
and embedding settings can also be saved in the web app; [Lookup Priority](#lookup-priority) says
which value applies.

Sibyl does not read a `.env` file by itself. Set the variables where you start it: your shell,
`docker compose --env-file`, a systemd `EnvironmentFile`, or a Kubernetes ConfigMap and Secret. A
Compose file passes on only the variables it names. After a change, restart every API and worker
process. If you run more than one, give them all the same values.

All variables start with `SIBYL_`. A few also work without the prefix:

| Without the prefix                   | Used when this is empty      |
| ------------------------------------ | ---------------------------- |
| `JWT_SECRET`                         | `SIBYL_JWT_SECRET`           |
| `OPENAI_API_KEY`                     | `SIBYL_OPENAI_API_KEY`       |
| `ANTHROPIC_API_KEY`                  | `SIBYL_ANTHROPIC_API_KEY`    |
| `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `SIBYL_GEMINI_API_KEY`       |
| `GITHUB_CLIENT_ID`                   | `SIBYL_GITHUB_CLIENT_ID`     |
| `GITHUB_CLIENT_SECRET`               | `SIBYL_GITHUB_CLIENT_SECRET` |

## Server and Addresses

| Variable                       | Default       | Description                                                                   |
| ------------------------------ | ------------- | ----------------------------------------------------------------------------- |
| `SIBYL_ENVIRONMENT`            | `development` | Runtime environment: development/staging/production                           |
| `SIBYL_SERVER_NAME`            | `sibyl`       | MCP server name                                                               |
| `SIBYL_SERVER_HOST`            | `localhost`   | Server bind host                                                              |
| `SIBYL_SERVER_PORT`            | `3334`        | Server bind port                                                              |
| `SIBYL_LOG_LEVEL`              | `INFO`        | Logging level: DEBUG/INFO/WARNING/ERROR                                       |
| `SIBYL_MINIMUM_CLIENT_VERSION` | (none)        | Oldest `sibyl` CLI version that may use this server. Older ones refuse to run |

| Variable             | Default                 | Description                                     |
| -------------------- | ----------------------- | ----------------------------------------------- |
| `SIBYL_PUBLIC_URL`   | `http://localhost:3337` | The address people open in the browser          |
| `SIBYL_SERVER_URL`   | (derived)               | Base URL of the API, used for sign-in callbacks |
| `SIBYL_FRONTEND_URL` | (derived)               | Base URL of the web app                         |

Set `SIBYL_PUBLIC_URL` to the external address, for example `https://sibyl.example.com`. The other
two follow from it when the web app and the API share that address, which is the usual setup behind
an ingress or reverse proxy. If you leave `SIBYL_PUBLIC_URL` unset, the API URL falls back to
`http://<server host>:<server port>`.

Each must be an `http://` or `https://` URL without credentials, a query, or a fragment.

## SurrealDB

| Variable                                | Default   | Description                                                           |
| --------------------------------------- | --------- | --------------------------------------------------------------------- |
| `SIBYL_STORE`                           | `surreal` | Where data is stored. Only `surreal` works                            |
| `SIBYL_AUTH_STORE`                      | `surreal` | Where accounts are stored. Only `surreal` works                       |
| `SIBYL_SURREAL_URL`                     | (empty)   | Connection URL; see [URL forms](#surrealdb-url-forms) below           |
| `SIBYL_SURREAL_DATA_DIR`                | (empty)   | Local SurrealKV path used when `SIBYL_SURREAL_URL` is unset           |
| `SIBYL_SURREAL_USERNAME`                | (empty)   | Root username for remote runtimes                                     |
| `SIBYL_SURREAL_PASSWORD`                | (empty)   | Root password for remote runtimes                                     |
| `SIBYL_SURREAL_TOKEN`                   | (empty)   | Bearer token for remote runtimes (alternative to username/password)   |
| `SIBYL_SURREAL_NAMESPACE_PREFIX`        | `org_`    | Namespace prefix for per-org isolation (`org_<uuid_hex>`)             |
| `SIBYL_SURREAL_DATABASE`                | `graph`   | Database name inside each org namespace                               |
| `SIBYL_SURREAL_SLOW_QUERY_MS`           | `500`     | Log SurrealDB queries at warning level when elapsed time exceeds this |
| `SIBYL_SURREAL_CONNECT_TIMEOUT_SECONDS` | `3`       | Longest wait for a connection to a remote server (above 0, up to 120) |

Set only one of `SIBYL_SURREAL_URL` and `SIBYL_SURREAL_DATA_DIR`. With neither, Sibyl keeps
everything in memory, which production refuses. [How Sibyl Stores Data](./storage.md) helps you
choose, and [Connection Pooling](#connection-pooling) has the pool sizes.

### SurrealDB URL Forms

| Form                                                | Runs            | Production                                    |
| --------------------------------------------------- | --------------- | --------------------------------------------- |
| `ws://`, `wss://`, `http://`, `https://`            | Remote server   | Allowed                                       |
| `surrealkv://`, `surrealkv+versioned://`, `file://` | Embedded, files | Requires `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER` |
| `memory://`, `mem://`                               | Embedded, RAM   | Rejected                                      |

`sibyld` refuses any other scheme at startup, including `rocksdb://`, `tikv://`, `surrealdb://`, and
a bare `host:port`. `rocksdb://` is a storage path for the SurrealDB server, not an address to
connect to: point `SIBYL_SURREAL_URL` at the server's `ws://` endpoint.

"Embedded" means SurrealDB runs inside the Sibyl process. It always uses one connection, whatever
the pool sizes say, because the embedded engine does not notice two writes that conflict. In
production, set `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER=1` only when a single `sibyld` process owns the
files; without it, startup fails.

Errors, logs, and status output show only the scheme, host, and port of this URL, never a password
or path, so you can paste them into an issue. The exception is the startup message of
`sibyld serve --embedded`, which prints its data directory.

### Connection Pooling

| Variable                                       | Default     | Description                                          |
| ---------------------------------------------- | ----------- | ---------------------------------------------------- |
| `SIBYL_SURREAL_POOL_SIZE`                      | `8`         | Concurrent connections per org graph client (1-256)  |
| `SIBYL_SURREAL_AUTH_POOL_SIZE`                 | `16`        | Auth pool, shared by every org in a process          |
| `SIBYL_SURREAL_CONTENT_POOL_SIZE`              | `32`        | Content pool, shared by every org in a process       |
| `SIBYL_SURREAL_GRAPH_POOL_SIZE`                | (pool size) | Override for org graph client pools                  |
| `SIBYL_SURREAL_GRAPH_CLIENT_CACHE_SIZE`        | `64`        | Org-scoped graph clients kept open per process (LRU) |
| `SIBYL_SURREAL_POOL_HEALTH_INTERVAL_SECONDS`   | `30`        | How often idle connections are checked               |
| `SIBYL_SURREAL_BACKGROUND_CLIENT_CACHE_SIZE`   | `64`        | Org-scoped clients kept open for background jobs     |
| `SIBYL_SURREAL_BACKGROUND_CLIENT_IDLE_SECONDS` | `300`       | Close a background client after this long unused     |
| `SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER`           | `false`     | Allow file-backed embedded storage in production     |

"Org" is short for organization. Sibyl keeps each one in its own SurrealDB namespace.

## Authentication

| Variable                            | Default    | Description                                                     |
| ----------------------------------- | ---------- | --------------------------------------------------------------- |
| `SIBYL_JWT_SECRET`                  | (dev auto) | Signs sign-in tokens. Required in production, at least 32 bytes |
| `SIBYL_JWT_ALGORITHM`               | `HS256`    | JWT signing algorithm                                           |
| `SIBYL_ACCESS_TOKEN_EXPIRE_MINUTES` | `60`       | Access token lifetime in minutes (5-1440)                       |
| `SIBYL_REFRESH_TOKEN_EXPIRE_DAYS`   | `30`       | Refresh token lifetime in days for password sign-in (1-365)     |
| `SIBYL_DISABLE_AUTH`                | `false`    | Disable auth enforcement (dev only)                             |
| `SIBYL_MCP_AUTH_MODE`               | `auto`     | MCP auth: auto/on/off                                           |
| `SIBYL_SETTINGS_KEY`                | (auto)     | Encrypts secrets stored in the database                         |
| `SIBYL_LOCAL_AUTH_ENABLED`          | `false`    | Enable local username/password login after setup                |
| `SIBYL_PUBLIC_SIGNUPS_ENABLED`      | `false`    | Allow public self-serve account creation after setup            |
| `SIBYL_OIDC`                        | `{}`       | JSON object for optional OIDC providers and session UX          |
| `SIBYL_BREAK_GLASS_ENABLED`         | `false`    | Enable bounded emergency local login for SSO outages            |
| `SIBYL_BREAK_GLASS_ALLOWED_IPS`     | `[]`       | JSON array of CIDRs allowed to use break-glass login            |
| `SIBYL_BREAK_GLASS_EXPIRES_AT`      | (empty)    | UTC expiry for break-glass, no more than four hours out         |

**`SIBYL_JWT_SECRET`:** outside production, Sibyl generates one and keeps it in `~/.sibyl/jwt.key`.
Changing it signs everyone out.

**`SIBYL_LOCAL_AUTH_ENABLED`** turns password sign-in on. When unset, it is on in `development` and
off everywhere else, so set it in production if people sign in with passwords. The Helm chart
(`auth.localAuthEnabled: true`) and the Ansible role turn it on; `docker-compose.prod.yml` leaves it
off. The first account created during setup becomes the owner. After that, new accounts need an
invitation unless `SIBYL_PUBLIC_SIGNUPS_ENABLED=true`.

**`SIBYL_OIDC`** holds your single sign-on providers.
[Single Sign-On](./single-sign-on.md#without-helm) has the format, and the safe order for a server
that already has accounts.

**`SIBYL_BREAK_GLASS_*`** opens the emergency sign-in. Follow the
[break-glass runbook](../admin/break-glass.md).

### Settings Key

`SIBYL_SETTINGS_KEY` encrypts the provider keys that are saved in the web app. Without the right
key, nothing can read them again, so keep a copy outside the server.

- **A single process** without the variable generates a key and keeps it in `~/.sibyl/settings.key`.
  In a container, that file is lost with the container unless its directory is on a volume.
- **With Redis,** all processes must have the same key. A server without one refuses to start, with
  `SIBYL_SETTINGS_KEY is required when coordination resolves to redis`. A shared key file that every
  process mounts works too.
- **The first process to start records a fingerprint of its key.** Any process with another key then
  refuses to start.

To change the key on purpose:

1. Delete the fingerprint: `DELETE /api/settings/internal.settings_key_fingerprint`.
2. Restart every process with the new key.
3. Enter the saved provider keys again.

### GitHub Sign-In

| Variable                     | Default | Description                     |
| ---------------------------- | ------- | ------------------------------- |
| `SIBYL_GITHUB_CLIENT_ID`     | (empty) | GitHub OAuth application ID     |
| `SIBYL_GITHUB_CLIENT_SECRET` | (empty) | GitHub OAuth application secret |

### Cookies

| Variable              | Default | Description                                  |
| --------------------- | ------- | -------------------------------------------- |
| `SIBYL_COOKIE_DOMAIN` | (none)  | Cookie domain override                       |
| `SIBYL_COOKIE_SECURE` | (auto)  | Force Secure cookies (auto-detects from URL) |

### Password Hashing

| Variable                    | Default  | Description                                    |
| --------------------------- | -------- | ---------------------------------------------- |
| `SIBYL_PASSWORD_PEPPER`     | (empty)  | Optional pepper for password hashing           |
| `SIBYL_PASSWORD_ITERATIONS` | `310000` | PBKDF2-HMAC-SHA256 iterations (100000-2000000) |

Set the pepper before the first account is created. If you change or lose it, existing passwords
stop working.

## Provider Keys

| Variable                  | Default | Description                        |
| ------------------------- | ------- | ---------------------------------- |
| `SIBYL_OPENAI_API_KEY`    | (empty) | OpenAI API key (LLM or embeddings) |
| `SIBYL_ANTHROPIC_API_KEY` | (empty) | Anthropic API key                  |
| `SIBYL_GEMINI_API_KEY`    | (empty) | Gemini API key (LLM or embeddings) |

The `bedrock` provider needs none of these: it signs with AWS credentials, or a Bedrock API key from
`SIBYL_BEDROCK_API_KEY`. That key comes from the environment only and is never stored in the
database.

### Lookup Priority

Provider keys, language model settings, and embedding settings can come from the environment or from
the database, where the web app's settings and the setup wizard save them:

1. **The environment wins.** If any variable for a setting is set, that value applies. The AI
   settings page shows the setting as read-only and names the variable, and the API refuses a
   different value with `409 LOCKED_BY_ENV`.
2. **Otherwise the saved value applies,** on every API replica and worker, moments after it is
   saved.

The [monthly token budgets](#llm-configuration) are the exception: there the saved value wins.

Saved keys are encrypted with the [settings key](#settings-key). Give the API and worker the same
values for all these variables, or they work with different models. The Helm chart does this for
you.

Only an instance admin can save them: the account created during setup, or the one that the Helm
chart's bootstrap job creates. Someone who signs in through single sign-on is never one, not even as
an owner, so on a server with single sign-on only, set the keys in the environment.

## LLM Configuration

| Variable                               | Default            | Description                                                                        |
| -------------------------------------- | ------------------ | ---------------------------------------------------------------------------------- |
| `SIBYL_LLM_PROVIDER`                   | `anthropic`        | LLM provider: anthropic, bedrock, gemini, openai                                   |
| `SIBYL_LLM_MODEL`                      | `claude-haiku-5-5` | Language model                                                                     |
| `SIBYL_LLM_TIMEOUT_SECONDS`            | `60`               | Longest wait for one attempt                                                       |
| `SIBYL_LLM_MEMORY_TIMEOUT_SECONDS`     | `600`              | The same for the `MEMORY` surface                                                  |
| `SIBYL_LLM_MAX_TOKENS`                 | (per model)        | Output token limit of one call                                                     |
| `SIBYL_LLM_EFFORT`                     | (per model)        | `low`, `medium`, `high`, `xhigh`, or `max`, for models that take an effort setting |
| `SIBYL_LLM_TEMPERATURE`                | `0.0`              | Sampling temperature, for models that take one                                     |
| `SIBYL_LLM_TRANSPORT_MAX_RETRIES`      | `2`                | Retries after a failed request                                                     |
| `SIBYL_LLM_BUDGET_MONTHLY_USER_TOKENS` | `1000000`          | Tokens one person's work may use per month                                         |
| `SIBYL_LLM_BUDGET_MONTHLY_ORG_TOKENS`  | `30000000`         | Tokens one organization may use per month                                          |

When a monthly budget is used up, Sibyl refuses further model calls for that person or organization
until the next month. A budget saved through the settings API wins over the two variables.

Sibyl separates its model calls into surfaces, so you can give each kind of work its own model:
`MEMORY` (extracting and consolidating memories), `CRAWLER` (documents), `SYNTHESIS` (sample data
from `sibyld generate`), and `DEFAULT` (anything else). Every `SIBYL_LLM_*` setting except the
budgets also has a form for one surface, `SIBYL_LLM_<SURFACE>_<SETTING>`, which wins over the
general one. For example, `SIBYL_LLM_MEMORY_MODEL=claude-opus-5-5` changes the model for memories
only.

`MEMORY` waits ten minutes because consolidation sends many memories in one request. If you set
`SIBYL_LLM_TIMEOUT_SECONDS`, it applies to `MEMORY` too, unless you also set the `MEMORY` form.

### Amazon Bedrock

The `bedrock` provider runs Claude through Amazon Bedrock. The same settings apply when `bedrock` is
an embedding provider, which then uses Cohere Embed v4. It needs no API key: Sibyl signs requests
with the standard AWS credentials, such as an instance role, an SSO profile, static keys, or, on
Kubernetes, IRSA or EKS Pod Identity.

| Variable                        | Default  | Description                                                                                  |
| ------------------------------- | -------- | -------------------------------------------------------------------------------------------- |
| `SIBYL_BEDROCK_REGION`          | (unset)  | Bedrock Region; falls back to `AWS_REGION`, then `AWS_DEFAULT_REGION`                        |
| `SIBYL_BEDROCK_INFERENCE_SCOPE` | `us`     | Geographic profile (`us`, `eu`, `apac`, `jp`, `au`, `ca`, `us-gov`), `global`, or `regional` |
| `SIBYL_BEDROCK_API`             | `invoke` | `invoke` (InvokeModel on bedrock-runtime) or `mantle` (bedrock-mantle)                       |
| `SIBYL_BEDROCK_PROFILE`         | (unset)  | AWS profile for local development                                                            |
| `SIBYL_BEDROCK_API_KEY`         | (unset)  | Bedrock API key, sent as a bearer token instead of SigV4 signing                             |

**Region.** Required. Without one, every Bedrock model call fails with a message that names these
variables, and Bedrock embeddings are off.

**Inference scope.** This decides in which Regions AWS may run the request. It defaults to `us`
whatever your Region is, so set it yourself outside the US, for example `eu`. Most current Claude
models and Cohere Embed v4 cannot run in a single Region on demand, so `regional` works only where
the AWS model card lists In-Region support.

**API key.** `SIBYL_BEDROCK_API_KEY` falls back to `AWS_BEARER_TOKEN_BEDROCK` and cannot be combined
with `SIBYL_BEDROCK_PROFILE`. On `mantle`, Claude calls also use `ANTHROPIC_AWS_API_KEY` when no
profile is set. Watch for leftovers: the Anthropic library reads these variables itself, so a stray
value replaces your AWS credentials.

**Models.** Name models as on the `anthropic` provider. Sibyl adds the scope, so `claude-opus-5-5`
becomes `us.anthropic.claude-opus-5-5` under `us` and `global.anthropic.claude-opus-5-5` under
`global`. A full inference profile ID or any Bedrock ARN is sent as you wrote it.

::: warning Application inference profiles and provisioned throughput

These ARNs hide which model is behind them, so Sibyl cannot apply the settings that model needs.
Claude Haiku 5.5 behind one is sent a `temperature` it rejects. For Haiku 5.5, Sonnet 5.5, Opus 5,
and Opus 5.5, use an inference profile ID instead.

:::

**Structured output.** Sibyl uses Claude's native JSON output on Bedrock for Haiku 4.5 and 5.5,
Sonnet 4.5, 4.6, and 5.5, and Opus 4.5 and 4.6. For other models, and for every model on `mantle`,
it asks for the result through a tool call. Setting `SIBYL_CONSOLIDATION_OUTPUT_MODE=native_strict`
with one of those fails before any request is sent. Leave it at `tool`, the default: Sibyl then uses
native output on its own where the model does well with it.

**Permissions.** The IAM role needs `bedrock:InvokeModel` and
`bedrock:InvokeModelWithResponseStream` on each inference profile it uses, and on the models behind
it in every Region the profile can route to. For example:

- `arn:aws:bedrock:*:<account>:inference-profile/us.anthropic.claude-*`
- `arn:aws:bedrock:*::foundation-model/anthropic.claude-*`
- the matching resources for `cohere.embed-v4:0`, if you use it

The `mantle` API needs `bedrock-mantle:CreateInference` instead. It serves single-Region model IDs
only and is available in fewer Regions, which is why `invoke` is the default.

**Test it** with **check keys** under **settings**, **AI models**, once a job uses Bedrock. It
checks the Region and credentials, then makes one small Claude Haiku 5.5 call. `missing_credentials`
means the Region or the credentials are missing, and `model_not_found` that the model is not
available to you.

### Consolidation Input Budget

Consolidation is the nightly work, also called dreaming, in which a model reads related memories and
proposes a summary of what they have in common. These settings limit how much it reads and spends:

| Variable                                  | Default           | Description                                                       |
| ----------------------------------------- | ----------------- | ----------------------------------------------------------------- |
| `SIBYL_CONSOLIDATION_MAX_INPUT_CHARS`     | unset (per model) | Most characters in one request, instructions and schema included  |
| `SIBYL_CONSOLIDATION_RUN_MAX_TOKENS`      | `10000000`        | Most tokens one nightly run may use across all of its model calls |
| `SIBYL_CONSOLIDATION_OUTPUT_MODE`         | `tool`            | How the model returns its answer: `tool` or `native_strict`       |
| `SIBYL_CONSOLIDATION_OPENROUTER_PROVIDER` | (none)            | When calls go to OpenRouter, the only upstream provider to use    |

**Per-model input.** When `SIBYL_CONSOLIDATION_MAX_INPUT_CHARS` is unset, `claude-opus-5`,
`claude-opus-5-5`, and `claude-sonnet-5-5` get 1,600,000 characters per request on the `anthropic`
and `bedrock` providers. Every other model gets 40,000, Claude Haiku 5.5 included, because its
prompts cost five times as much past 100,000 tokens. The model name must match exactly: a dated ID,
a `[1m]` suffix, or an `anthropic/` prefix gets 40,000. A Bedrock ID such as
`us.anthropic.claude-opus-5-5` counts as its short name.

A full request at 1,600,000 characters is about 420,000 input tokens. A lower value makes requests
smaller and splits large groups of memories into more of them. Changing this value, or the memory
model, repeats the consolidation work that was not finished.

### Dream Run Spend

The nightly run counts against the same monthly token budgets as memory extraction: that of the
person who owns the memories, and that of the organization. Before each call Sibyl reserves an
estimate, and afterwards it books what the call used.

- **When a monthly budget refuses a call,** nothing is sent. The run report lists it, the run goes
  on with the next group of memories, and the refused step runs again once there is room.
- **When the next call would pass `SIBYL_CONSOLIDATION_RUN_MAX_TOKENS`,** the run stops. The report
  shows `stopped_reason: run_token_ceiling` and the totals under `spend`. What is left is picked up
  on later runs.

One large group on an Opus model reserves about 900,000 tokens, so the default allows about ten a
night. With a 40,000-character input budget a call reserves about 11,000 tokens, and the default is
not reached in practice.

## Embeddings

An embedding is a list of numbers that stands for the meaning of a text. Sibyl uses them to find
related memories and documents. Two sets of settings apply: one for document chunks, one for the
graph (entities and relationships).

| Variable                                       | Default                  | Description                                                       |
| ---------------------------------------------- | ------------------------ | ----------------------------------------------------------------- |
| `SIBYL_EMBEDDING_PROVIDER`                     | `openai`                 | Document chunk embedding provider: openai, gemini, or bedrock     |
| `SIBYL_EMBEDDING_MODEL`                        | `text-embedding-3-small` | Document chunk embedding model                                    |
| `SIBYL_EMBEDDING_DIMENSIONS`                   | `1536`                   | Document chunk embedding vector dimensions                        |
| `SIBYL_GRAPH_EMBEDDING_PROVIDER`               | `openai`                 | Graph embedding provider: openai, gemini, local, or bedrock       |
| `SIBYL_GRAPH_EMBEDDING_MODEL`                  | `text-embedding-3-small` | Graph node/relationship embedding model                           |
| `SIBYL_GRAPH_EMBEDDING_DIMENSIONS`             | `1024`                   | Graph embedding dimensions (sizes vector indexes)                 |
| `SIBYL_GRAPH_EMBEDDING_TIMEOUT_SECONDS`        | `20`                     | Longest wait for the provider when saving (0-600; 0: no limit)    |
| `SIBYL_GRAPH_SEARCH_EMBEDDING_TIMEOUT_SECONDS` | `5`                      | Longest wait for the provider when searching (0-120; 0: no limit) |

Dimensions can be 128 to 3072. If you change only the provider and leave the model at the OpenAI
default, Sibyl uses that provider's own default model:

- **`gemini`:** `gemini-embedding-2`.
- **`bedrock`:** Cohere Embed v4 (`cohere.embed-v4:0`), through the
  [Amazon Bedrock](#amazon-bedrock) settings above. The dimensions must be 256, 512, 1024, or 1536,
  so both defaults fit.
- **`local`** (graph only): `sentence-transformers/all-MiniLM-L6-v2`, which runs inside the Sibyl
  process and needs no API key. The dimensions follow from the model.

### Changing the Embedding Model

Every stored vector records which provider, model, and dimensions made it. When you change these
settings, a background job that runs every minute makes new vectors for everything the old model
made. It continues where it stopped, also after a restart. `sibyl debug status` shows how far it is.
Only an owner of the organization can run it. A text that still waits for its new vector is not
found by meaning, only by its words.

This costs provider calls for every stored text. Two changes behave differently:

- **Graph dimensions:** the graph vector indexes are rebuilt when the server starts, then the job
  fills them again.
- **Document chunk dimensions:** the field that stores them is sized once. After a change, the
  status shows `skipped_dimension_mismatch` and nothing is re-embedded until that field is rebuilt.

After changing an environment variable, restart every API and worker process. A change saved in the
web app reaches all of them within moments, without a restart. If both are set, the environment
variable wins.

#### Upgrading From Before 1.4.2

Skip this section if your data was first written by Sibyl 1.4.2 or later. If you are upgrading and
keep the same embedding model, the defaults work; read only the last paragraph.

Older releases did not record a model on every vector. The first time a newer release starts, it has
to decide whether those vectors came from the model you have configured. If you upgrade **and**
change the embedding provider or model in the same deploy, do one of these:

- **Set `SIBYL_EMBEDDING_LEGACY_VECTORS=reembed`** for that deploy. Every older vector is made again
  with the new model.
- **Deploy twice.** Upgrade with the old provider and wait until `sibyl debug status` shows
  `complete` for every line under Embeddings. Then change the provider.

Replace every API and worker process in the deploy that changes the model. An old process that keeps
running writes vectors nobody can tell apart from the older ones.

| `SIBYL_EMBEDDING_LEGACY_VECTORS` | Vectors without a recorded model are                                             |
| -------------------------------- | -------------------------------------------------------------------------------- |
| `auto` (default)                 | Made again when there is a sign that another model made them, and kept otherwise |
| `adopt`                          | Kept, as if the configured model had made them                                   |
| `reembed`                        | Made again                                                                       |

**What `auto` looks at.** Sibyl decides once per organization, separately for the graph and for
document chunks. It makes the vectors again if any of these names another model than the configured
one:

- the vectors of that organization that do have a record;
- for document chunks, the embedding settings saved in the web app, or, if none were saved, the
  records on raw captures anywhere on the server;
- the graph vectors of any other organization, because all of them share one configuration;
- the models that earlier passes of the job ran with;
- what was found for the other kind (graph or document chunks).

When the signs conflict, the vectors are made again. When every sign names the configured model,
they are kept without any provider call.

**What the status means** (`sibyl debug status`):

| Status                           | Meaning                                                                                                                                | What to do                                                            |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| `complete`                       | Every vector is from the configured model                                                                                              | Nothing                                                               |
| `sweeping`                       | The job is making vectors. The line shows how many are left                                                                            | Wait                                                                  |
| `awaiting_schema_upgrade`        | The API has not finished its database migration                                                                                        | Wait, or check the API log                                            |
| `awaiting_evidence`              | Other organizations have not reported yet                                                                                              | Wait. It settles within `SIBYL_EMBEDDING_SWEEP_EVIDENCE_WAIT_SECONDS` |
| `adopted_on_deployment_evidence` | Kept, because other organizations' vectors name the configured model                                                                   | Nothing, unless these vectors were imported from elsewhere            |
| `adopted_on_incomplete_evidence` | Kept for now, although some organization has not reported. It is checked again every pass, and corrected if a sign of a change appears | Check why that organization cannot be reached                         |
| `adopted_without_evidence`       | Kept, with no sign either way. An undetected model change would look the same                                                          | If the model did change, make the vectors again                       |

**If people you do not trust could write to the server** while it ran 1.4.1 or earlier, use
`SIBYL_EMBEDDING_LEGACY_VECTORS=reembed` for the upgrade. Those releases accepted a model record
sent with a write, so a false one could make other organizations' vectors be made again. That costs
provider calls; it does not put wrong vectors in search. Later releases write these records
themselves and ignore any that a client sends.

#### Repair Missing Vectors

Run this once after an upgrade from 1.7.0 or earlier. Those releases left many rows without a
vector, and search by meaning cannot find them:

- tasks made with `sibyl task create`;
- what a crawl or a recorded session added to the graph;
- entities whose text was edited;
- entities, links and document chunks saved while the provider refused the call.

Later releases leave none of these behind, but the job does not look for the older ones on its own.

```bash
sibyld db reembed --missing --dry-run      # count them; changes nothing
sibyld db reembed --missing --org-id <id>  # mark them; the job makes the vectors
```

Run it when no change of the embedding model is under way, so not while a line under Embeddings in
`sibyl debug status` shows `sweeping`. During a change, the added rows can push the share of
converted vectors back below 5%, and search by meaning is off again until the job has caught up.

`--missing` keeps every stored vector, and search by meaning goes on finding what it finds now. The
provider is sent the rows that were counted, and any that were already waiting for a vector, so a
few more than the count. `sibyl debug status` then shows `sweeping` until the last one is done. A
line that shows an `adopted_` state keeps showing that one; `sibyl debug status --json` has the
number of rows still waiting, as `pending`.

- **Rows that readers are not shown** are counted apart, and the provider is not sent their text.
  Examples are deleted memories, steps that a newer recording of a session left out, lessons whose
  source has changed, and chunks of a deleted source. They get a vector once readers are shown them
  again.
- **Chunks stored by `sibyl crawl ingest --no-embed`** look the same as refused ones and are
  included. Add `--plane graph` to leave them alone.
- **An organization whose database upgrade has not run yet** is named by the dry run and left out of
  its count. The server does that upgrade by itself.

#### Replace Every Vector

Do this only when stored vectors came from another model than the one Sibyl has on record for them,
as `adopted_without_evidence` can mean:

```bash
sibyld db reembed --dry-run                                  # how many rows this affects
sibyld db reembed --org-id <id> --plane graph|documents|all  # mark them; the job does the rest
```

It marks good vectors too. The provider is sent the whole organization again, every entity, link and
chunk that readers are shown, and search by meaning misses each row until its new vector is made.
See [Search While Vectors Are Re-Embedded](#search-while-vectors-are-re-embedded).

#### Upgrade Time

The upgrade to 1.4.2 or later reads the existing rows once before it can answer:

- **Raw captures:** about 16 seconds per 100,000 rows, before the API answers any request. A million
  add about three minutes to that start.
- **Each organization's graph:** about 5.4 seconds per 100,000 entities, the first time the
  organization is used.

These were measured on a SurrealDB 3.2 server. The Helm chart's `startupProbe` allows ten minutes;
raise its `failureThreshold` for a larger store, or Kubernetes restarts the pod in the middle of the
migration.

Keeping vectors only writes their records: about 1,600 a second on the same server, with no provider
calls.

#### Bedrock and Restored Archives

Changing how Bedrock routes a model (`us.`, `eu.`, `apac.`, or `global.` prefixes, or an ARN that
names the model) keeps the vectors. An application inference profile ARN hides the model, so moving
to or from one makes every vector again.

Restored archives keep each vector's recorded model. Vectors restored without a record are made
again.

#### Search While Vectors Are Re-Embedded

Search by meaning only compares a query with vectors from the same model. Right after a change there
are almost none, so graph and document search answer from the words alone until 5% of the vectors
are converted. After that, search by meaning returns more with every pass and is complete when the
job is.

`/api/rag/search` and `/api/rag/code-examples` search only by meaning. They miss every chunk that
has not been converted yet. `/api/rag/hybrid-search` still finds those by their words. When the
embedding provider gives no answer, the first two return `503` and hybrid search uses the words
alone.

If the provider refuses a text, Sibyl does not send it again until the text or the model changes, an
import touches it, or you replace every vector. The status counts these as refused by the provider.

Text that Sibyl no longer shows to anyone is not sent either, such as a memory that was deleted,
redacted or hidden, or a chunk whose source was deleted. If someone restores the memory, the job
makes its vector then.

These settings control the job. The defaults suit most installations:

| Variable                                        | Default | Description                                                         |
| ----------------------------------------------- | ------- | ------------------------------------------------------------------- |
| `SIBYL_EMBEDDING_SWEEP_BUDGET_SECONDS`          | `45`    | Time one pass spends per organization on each kind of vector        |
| `SIBYL_EMBEDDING_SWEEP_PAGE_SIZE`               | `256`   | Rows read per page (raised to batch size times concurrency)         |
| `SIBYL_EMBEDDING_SWEEP_BATCH_SIZE`              | `96`    | Texts sent to the provider per request                              |
| `SIBYL_EMBEDDING_SWEEP_CONCURRENCY`             | `4`     | Most requests in flight; halves on provider throttling, then climbs |
| `SIBYL_EMBEDDING_SWEEP_VERIFY_INTERVAL_SECONDS` | `3600`  | How often finished vectors are checked again                        |
| `SIBYL_EMBEDDING_SWEEP_EVIDENCE_WAIT_SECONDS`   | `600`   | Longest wait in the status `awaiting_evidence`                      |

## Email

Sibyl sends one kind of mail: password resets. It does not mail invitations. It uses SMTP when
`SIBYL_SMTP_HOST` is set, and otherwise Resend when `SIBYL_RESEND_API_KEY` is set. With neither, no
mail is sent. If `SIBYL_EMAIL_OUTBOX_PATH` is set, each mail is also written to that file.

In a Compose env file, write a literal `$` in the password as `$$`.

| Variable                     | Default                     | Description                                                   |
| ---------------------------- | --------------------------- | ------------------------------------------------------------- |
| `SIBYL_RESEND_API_KEY`       | (empty)                     | Resend API key for transactional email                        |
| `SIBYL_SMTP_HOST`            | (empty)                     | SMTP host for transactional email                             |
| `SIBYL_SMTP_PORT`            | `587`                       | SMTP port                                                     |
| `SIBYL_SMTP_USERNAME`        | (empty)                     | SMTP authentication username                                  |
| `SIBYL_SMTP_PASSWORD`        | (empty)                     | SMTP authentication password                                  |
| `SIBYL_SMTP_STARTTLS`        | `true`                      | Upgrade SMTP connection with STARTTLS                         |
| `SIBYL_SMTP_SSL`             | `false`                     | Use implicit TLS instead of STARTTLS                          |
| `SIBYL_SMTP_TIMEOUT_SECONDS` | `20`                        | SMTP connection timeout                                       |
| `SIBYL_EMAIL_FROM`           | `Sibyl <noreply@sibyl.dev>` | Default from address                                          |
| `SIBYL_EMAIL_OUTBOX_PATH`    | (empty)                     | File that gets a copy of every mail, one JSON object per line |

An example with a Google app password:

```bash
SIBYL_SMTP_HOST=smtp.gmail.com
SIBYL_SMTP_PORT=587
SIBYL_SMTP_USERNAME=sibyl@example.com
SIBYL_SMTP_PASSWORD=<google-app-password>
SIBYL_EMAIL_FROM="Sibyl <sibyl@example.com>"
```

## Trusted Proxies

| Variable                    | Default         | Description                                      |
| --------------------------- | --------------- | ------------------------------------------------ |
| `SIBYL_FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` | Comma-separated IPs and CIDRs of trusted proxies |

Behind a reverse proxy, ingress controller, or load balancer, every request reaches Sibyl from the
proxy's address, so all users look like one client. Sign-in allows five attempts per minute per
address: the sixth attempt in a minute, from anyone, is refused for everyone. List the proxies in
`SIBYL_FORWARDED_ALLOW_IPS`, and Sibyl takes the client address from the `X-Forwarded-For` header
instead.

Set it when a proxy sits between users and the backend: the Helm chart
(`backend.forwardedAllowIps`), the Ansible stack (`sibyl_forwarded_allow_ips`, which trusts Caddy by
default), or your own nginx or Caddy in front of `docker-compose.prod.yml`. Leave it unset when
clients connect to the backend port directly.

With `docker-compose.prod.yml`, run the proxy as a container on the same network, list only its
address, and stop publishing port 3334 (or bind it to `127.0.0.1`). Docker's userland proxy delivers
host-loopback and IPv6 connections to a published port from the bridge gateway, so trusting a bridge
range there would let those clients choose their address.

**How the address is found.** If the request comes from an address that is not in the list, the
header is ignored. If it is in the list, Sibyl reads `X-Forwarded-For` from right to left and takes
the first entry that is not in the list. If every entry is in the list, it takes the leftmost.

For example, with `SIBYL_FORWARDED_ALLOW_IPS=10.250.0.0/28,10.0.0.0/28`, a request from the ingress
pod `10.250.0.7` carries `X-Forwarded-For: 203.0.113.99, 198.51.100.10, 10.0.0.5`. The load balancer
`10.0.0.5` is in the list and is skipped, so the client is `198.51.100.10`. The entry
`203.0.113.99`, which the client wrote itself, is never reached.

That address is used for rate limits, request logs, session and audit records, and the break-glass
address list.

**Accepted values.**

- Unset keeps the loopback default (`127.0.0.1` and `::1`), unless uvicorn's own
  `FORWARDED_ALLOW_IPS` variable is set, in which case its list applies.
- Set but empty (or only commas and spaces) means loopback only. Once the Sibyl variable exists in
  the environment, even empty, `FORWARDED_ALLOW_IPS` is ignored.
- A configured list replaces the loopback default rather than adding to it. Include `127.0.0.0/8` if
  a proxy in the same pod or on the same host also fronts the backend; some sidecar proxies connect
  from loopback addresses other than `127.0.0.1`.
- Entries are comma-separated, not a JSON array (unlike `SIBYL_BREAK_GLASS_ALLOWED_IPS`). Each must
  be an IP address or a CIDR range written with its network address (`10.20.0.0/16`, not
  `10.20.3.4/16`). Anything else, a hostname included, fails startup, because uvicorn would
  otherwise ignore the entry and leave every login on the proxy's budget.
- A lone `*` trusts every sender and cannot be combined with other entries. Any client can then
  choose its own address, unless every proxy in front overwrites the header. Sibyl logs
  `forwarded_allow_ips_trusts_every_peer` at startup when it is set, and also for any range broader
  than an IPv4 `/8` or an IPv6 `/32`, such as `0.0.0.0/0` or `0.0.0.0/1,128.0.0.0/1`.

::: warning Security note

Anything whose address is in the list can claim to be any client. It can get around the per-address
rate limits and pass `SIBYL_BREAK_GLASS_ALLOWED_IPS`.

- **List only proxies,** never an address that could be a client. Make sure nothing else in those
  ranges can reach the backend port, with a NetworkPolicy or by not publishing the port.
- **Trust only a proxy that writes the address it saw** into `X-Forwarded-For`. Prefer one that
  replaces the header for clients it does not trust.
- **Never list a pod CIDR, node range, or VPC CIDR,** with or without a NetworkPolicy. Many proxies
  append to the header instead of replacing it (gateways based on Envoy, AWS ALB, nginx with
  `$proxy_add_x_forwarded_for`), so a caller inside a trusted range could forge an entry through
  them.
- **Do not list something that only forwards packets,** such as nodes that rewrite the source
  address or a layer 4 load balancer without source preservation. The next entry, which the client
  wrote, would then decide.
- **Do not list the web app (Next.js).** It keeps an `X-Forwarded-For` the client sent. Route `/api`
  and `/mcp` straight to the backend, as the Helm chart and the Ansible role do.

:::

If you allowlisted the proxy's range in `SIBYL_BREAK_GLASS_ALLOWED_IPS` because that was the only
address the backend saw, replace it with the operators' real addresses when you set this. To confirm
the setting took, sign in through the proxy and check that the backend's `request` log lines carry
your own address in `client`.

## Rate Limiting

| Variable                   | Default | Description                                            |
| -------------------------- | ------- | ------------------------------------------------------ |
| `SIBYL_RATE_LIMIT_ENABLED` | `true`  | Limit sign-in and password requests                    |
| `SIBYL_RATE_LIMIT_STORAGE` | (auto)  | Where counts are kept: `memory://` or a `redis://` URL |

By default the counts are kept in memory. With Redis coordination they are kept in database 4 of the
configured Redis, so all replicas share them.

Signing in is limited per client address, so behind a reverse proxy set
[`SIBYL_FORWARDED_ALLOW_IPS`](#trusted-proxies). Without it every user shares the proxy's budget.

## Redis/Valkey Coordination

You need Redis or Valkey only to run more than one API process or a separate worker.

| Variable                     | Default     | Description                                                        |
| ---------------------------- | ----------- | ------------------------------------------------------------------ |
| `SIBYL_COORDINATION_BACKEND` | `auto`      | Who runs jobs, locks, and live events: `auto`, `local`, or `redis` |
| `SIBYL_REDIS_HOST`           | `127.0.0.1` | Redis/Valkey host                                                  |
| `SIBYL_REDIS_PORT`           | `6381`      | Redis/Valkey port                                                  |
| `SIBYL_REDIS_PASSWORD`       | -           | Redis/Valkey password                                              |
| `SIBYL_REDIS_JOBS_DB`        | `1`         | Redis DB for job queue                                             |

`local` runs jobs inside the API process. `redis` hands them to a separate worker. `auto` picks
`redis` when any of these Redis settings is present, and `local` otherwise.

Each API replica keeps sessions, saved settings, and the model configuration in memory. When one of
them ends a session or saves a setting, it tells the others through Redis, and they drop their copy.
If Redis is unreachable, the message is retried until it goes through. A replica that lost its
connection drops everything it had cached when it reconnects. Until then, `/api/health/ready`
reports `cache_invalidation` as not ready, so the replica gets no traffic.

## Backups

Every organization is backed up on `SIBYL_BACKUP_SCHEDULE`, unless an admin turns that off in its
backup settings. An organization is skipped once every person in it has asked for their account to
be deleted. [Back Up and Restore](../admin/backup-restore.md) covers what an archive holds and how
to restore it.

**With Redis coordination,** the API and the worker run separately and must open the same archive
store. Until `SIBYL_BACKUP_ARCHIVE_URL` or `SIBYL_BACKUP_DIR` names one, no backups are scheduled.
The log has a warning, and creating a backup by hand returns `409 backup_archive_store_not_shared`.

| Variable                             | Default            | Description                                                                                                           |
| ------------------------------------ | ------------------ | --------------------------------------------------------------------------------------------------------------------- |
| `SIBYL_BACKUP_ENABLED`               | `true`             | Enable scheduled automatic backups                                                                                    |
| `SIBYL_BACKUP_DIR`                   | `~/.sibyl/backups` | Archive directory, shared by every API and worker process                                                             |
| `SIBYL_BACKUP_ARCHIVE_URL`           | (empty)            | `s3://bucket[/prefix][?region=name]`; replaces the directory                                                          |
| `SIBYL_BACKUP_FREE_SPACE_RESERVE_MB` | `512`              | MiB a directory store keeps free on its volume; a backup that would use it is refused                                 |
| `SIBYL_BACKUP_RETENTION_DAYS`        | `30`               | Days until the cleanup removes an archive. [The last good one stays](../admin/backup-restore.md#schedule-api-backups) |
| `SIBYL_BACKUP_SCHEDULE`              | `0 2 * * *`        | [Cron schedule](#backup-schedule) for automatic backups (2 AM daily)                                                  |

**A shared directory** must be mounted in every API and worker process. **S3** needs no shared
volume: Sibyl uses the standard AWS credentials, `AWS_REGION` when the URL names no Region, and
`AWS_ENDPOINT_URL_S3` for an S3-compatible service. Use a different prefix from the validation
receipts. The server refuses a malformed URL at startup.

**Archives are not encrypted by Sibyl and contain secrets.** See
[Backup Archives](./helm-chart.md#backup-archives) for encryption, permissions, and lifecycle rules.

If you upgrade from a release that kept archives in `./backups`, set `SIBYL_BACKUP_DIR` to that
directory or move the files to `~/.sibyl/backups`. Otherwise you cannot download them any more.

### Backup Schedule

`SIBYL_BACKUP_SCHEDULE` is a standard cron expression with five fields: minute (0 to 59), hour (0 to
23), day of month (1 to 31), month (1 to 12), and weekday (0 to 7, where 0 and 7 are both Sunday).

| Schedule        | Backs up                                |
| --------------- | --------------------------------------- |
| `0 */6 * * *`   | Every six hours                         |
| `0 2 * * 1-5`   | At 02:00 from Monday to Friday          |
| `0 2 * * sun`   | At 02:00 on Sundays                     |
| `30 1,13 * * *` | At 01:30 and 13:30                      |
| `0 2 1 * 1`     | At 02:00 on the 1st and on every Monday |

- **Each field** takes `*`, a value, a range such as `1-5`, or a list such as `1,15`. A step follows
  `*` or a range: `*/6`, `1-10/3`. Months and weekdays also take their three-letter English names.
- **With both a day of month and a weekday,** a backup runs on a day that matches either one. When
  one of the two starts with `*`, as `*/2` does, a day has to match both.
- **Times are UTC.** With Redis coordination, the worker uses the time zone of its own system, which
  in Sibyl's images is UTC unless you set `TZ`.
- **The cleanup** of expired archives runs one hour after each backup.

`sibyld` refuses to start when it cannot read the schedule, or when its date never comes, as with 31
February. To turn scheduled backups off, set `SIBYL_BACKUP_ENABLED=false`; the schedule is then
ignored.

**If you upgrade from 1.7.0 or earlier with a weekday in the schedule,** backups move to the day you
wrote. Those releases ran a weekday number one day late: `0 2 * * 0` ran on Mondays. If you shifted
the number to make up for that, change it back. They also ran no scheduled backups at all, with only
a warning in the log, when the schedule had a step, a range, or a name. With both a day of month and
a weekday they waited for a day that matched both, so `0 2 1 * 1` ran a few times a year.

### Restore and Import Limits

These cap the size of an archive you upload. Raise them when the server refuses a large archive, and
check that it has the memory for it:

| Variable                                          | Default                           | Limit on                       |
| ------------------------------------------------- | --------------------------------- | ------------------------------ |
| `SIBYL_ARCHIVE_IMPORT_COMPRESSED_BYTES`           | 16 MiB                            | The archive file               |
| `SIBYL_ARCHIVE_IMPORT_INFLATED_BYTES`             | 32 MiB                            | Its unpacked size              |
| `SIBYL_ARCHIVE_IMPORT_MEMBER_BYTES`               | 32 MiB                            | One file inside it             |
| `SIBYL_ARCHIVE_IMPORT_MEMBERS`                    | `16`                              | Number of files inside it      |
| `SIBYL_ARCHIVE_IMPORT_PARSED_ROWS`                | `50000`                           | Rows                           |
| `SIBYL_ARCHIVE_IMPORT_JSON_NODES`                 | `1000000`                         | JSON values                    |
| `SIBYL_ARCHIVE_IMPORT_JSON_DEPTH`                 | `32`                              | JSON nesting                   |
| `SIBYL_ARCHIVE_IMPORT_JSON_SCALAR_BYTES`          | 16 MiB                            | One JSON value                 |
| `SIBYL_ARCHIVE_IMPORT_ENCODED_ARTIFACT_BYTES`     | 48 MiB                            | The stored copy of the archive |
| `SIBYL_ARCHIVE_IMPORT_ENCODED_PLAN_BYTES`         | 16 MiB                            | The stored import plan         |
| `SIBYL_ARCHIVE_IMPORT_METADATA_TRANSACTION_BYTES` | 4 MiB over HTTP, 64 MiB otherwise | One database write             |
| `SIBYL_ARCHIVE_IMPORT_REQUEST_BYTES`              | (derived)                         | The whole upload request       |
| `SIBYL_ARCHIVE_IMPORT_OPTIONS_BYTES`              | 1 MiB                             | The options sent with it       |
| `SIBYL_ARCHIVE_IMPORT_HEADER_BYTES`               | 16 KiB                            | The headers of one upload part |

Write the values in bytes, for example `67108864` for 64 MiB.

## Validation Receipts

| Variable                       | Default                        | Description                                                  |
| ------------------------------ | ------------------------------ | ------------------------------------------------------------ |
| `SIBYL_VALIDATION_RECEIPT_DIR` | `~/.sibyl/validation-receipts` | Receipt directory, shared by every API and worker process    |
| `SIBYL_VALIDATION_RECEIPT_URL` | (empty)                        | `s3://bucket[/prefix][?region=name]`; replaces the directory |

When a model has checked a consolidated memory, Sibyl saves the result as an encrypted receipt
before it writes to the database. If the database is down at that moment, Sibyl does not have to pay
for the same model call twice. With `SIBYL_VALIDATION_RECEIPT_URL` set, receipts live in Amazon S3
and processes on different hosts need no shared volume. The S3 store uses the default AWS credential
chain, `AWS_REGION` when the URL names no region, and `AWS_ENDPOINT_URL_S3` for an S3-compatible
endpoint. The server refuses a malformed URL at startup. See
[Durable Validation Receipts](./helm-chart.md#durable-validation-receipts) for the IAM policy and
what each guarantee means in S3.

## Worker

| Variable                                   | Default | Description                                                                |
| ------------------------------------------ | ------- | -------------------------------------------------------------------------- |
| `SIBYL_WORKER_MAX_JOBS`                    | (auto)  | Most background jobs at once (1-1024)                                      |
| `SIBYL_LIFECYCLE_REPAIR_CONCURRENCY`       | `4`     | Organizations the repair job works on at once (1-64)                       |
| `SIBYL_LOCAL_QUEUE_SHUTDOWN_GRACE_SECONDS` | `30`    | With local coordination, how long shutdown waits for running jobs (0-3600) |

When `SIBYL_WORKER_MAX_JOBS` is unset, the limit is twice the number of CPU cores, at least 3 and at
most the content pool size. While you upgrade from 1.8.0 or earlier with Redis, a worker process can
run up to twice as many jobs as the limit, because it works on the older servers' queue as well and
counts those jobs separately.

## Runtime Telemetry

| Variable                     | Default | Description                              |
| ---------------------------- | ------- | ---------------------------------------- |
| `SIBYL_METRICS_SCRAPE_TOKEN` | (empty) | Token a scraper sends to read `/metrics` |

Without it, `/metrics` answers `404`, except to the same machine in `development`. See
[Monitoring](./monitoring.md#metrics-endpoints).

## Memory Extraction

How Sibyl turns what you save into connected memories.

| Variable                                          | Default  | Description                                                                                     |
| ------------------------------------------------- | -------- | ----------------------------------------------------------------------------------------------- |
| `SIBYL_AUTO_EXTRACT_ENTITIES`                     | `false`  | Let a model find people, tools, and topics in saved text                                        |
| `SIBYL_MEMORY_EXTRACTION_MAX_CONCURRENCY`         | `2`      | Model calls of that kind at once (1-10)                                                         |
| `SIBYL_MEMORY_EXTRACTION_MAX_QUEUE_DEPTH`         | `250`    | Most extraction jobs that may wait                                                              |
| `SIBYL_MEMORY_EXTRACTION_MAX_SOURCES_PER_JOB`     | `24`     | Memories handled in one job (1-100)                                                             |
| `SIBYL_MEMORY_EXTRACTION_MAX_SOURCE_CHARS`        | `12000`  | Characters read from one memory (500-50000)                                                     |
| `SIBYL_MEMORY_EXTRACTION_MAX_JOB_CHARS`           | `192000` | Characters read in one job (1000-500000)                                                        |
| `SIBYL_MEMORY_EXTRACTION_MAX_ENTITIES_PER_SOURCE` | `4`      | Entities taken from one memory (1-12)                                                           |
| `SIBYL_MEMORY_EXTRACTION_MAX_TOKENS`              | `8192`   | Output tokens of one extraction call (256-8192)                                                 |
| `SIBYL_OPERATIONAL_NOTE_DISTILLATION_MAX_TOKENS`  | `2048`   | Output tokens of one note summary (256-8192)                                                    |
| `SIBYL_NET_THREAD_IDLE_MINUTES`                   | `30`     | Quiet time before a [sibylnet](../guide/sibylnet.md) thread is summarized into memory (1-10080) |
| `SIBYL_RAW_CAPTURE_CHANGEFEED_POLL_ENABLED`       | `true`   | Check regularly for new captures to process                                                     |
| `SIBYL_RAW_CAPTURE_LIVE_QUERY_ENABLED`            | `false`  | Be told of new captures at once, through SurrealDB live queries                                 |
| `SIBYL_RAW_CAPTURE_LIVE_QUERY_RETRY_SECONDS`      | `5.0`    | Wait before reconnecting that live query                                                        |

Remove `SIBYL_NATIVE_WRITE` from your configuration if you still have it. Sibyl 1.4 and later ignore
it. To see what a reflection would save without saving it, send `persist=false` with the request.

## Retrieval Tuning

These trade search quality against speed. The defaults suit most installations. The two index
settings affect only indexes built after the change.

| Variable                               | Default                                | Description                                                           |
| -------------------------------------- | -------------------------------------- | --------------------------------------------------------------------- |
| `SIBYL_GRAPH_HNSW_EFC`                 | `150`                                  | Effort spent building the graph vector index (HNSW `EFC`)             |
| `SIBYL_GRAPH_HNSW_M`                   | `12`                                   | Connections per entry in that index (HNSW `M`)                        |
| `SIBYL_GRAPH_KNN_EF`                   | `40`                                   | Least effort spent on one graph vector search                         |
| `SIBYL_RERANK_ENABLED`                 | `false`                                | Let a second model reorder the best results                           |
| `SIBYL_RERANK_MODEL`                   | `cross-encoder/ms-marco-MiniLM-L-6-v2` | The model that reorders them                                          |
| `SIBYL_RERANK_TOP_K`                   | `20`                                   | How many results it reorders (1-100)                                  |
| `SIBYL_TEMPORAL_DECAY_DAYS`            | `365`                                  | Age in days at which the bonus for recent memories has fallen to 37%  |
| `SIBYL_RECALL_MAX_CONCURRENT_PER_USER` | `3`                                    | Recalls one person can run at once. Organization owners have no limit |
| `SIBYL_RECALL_QUEUE_TIMEOUT_SECONDS`   | `30`                                   | Longest a recall waits for its turn                                   |

Sibyl raises the search effort by itself when a search needs more results than `SIBYL_GRAPH_KNN_EF`,
so a low value never cuts results off.

Reranking needs the optional `reranking` extra (sentence-transformers). Without it, results keep
their normal order and nothing fails.

## Content Ingestion

| Variable                     | Default            | Description                                             |
| ---------------------------- | ------------------ | ------------------------------------------------------- |
| `SIBYL_CHUNK_MAX_TOKENS`     | `1000`             | Maximum tokens per chunk                                |
| `SIBYL_CHUNK_OVERLAP_TOKENS` | `100`              | Token overlap between chunks                            |
| `SIBYL_SOURCE_IMPORT_DIR`    | `./source-imports` | Directory of local source archives API imports may read |

## Evaluation

| Variable             | Default | Description                                                                              |
| -------------------- | ------- | ---------------------------------------------------------------------------------------- |
| `SIBYL_EVAL_ISSUERS` | `[]`    | JSON list of the issuers whose signed results Sibyl accepts for an evaluation experiment |

You need this only when a program of yours reports evaluation results to `/api/memory/eval`. Each
entry trusts one issuer for one experiment and has six text fields: `issuer_id`, `organization_id`,
`experiment_id`, `experiment_revision`, `public_key_base64` (a 32-byte Ed25519 public key), and
`controller_policy_sha256` (64 lowercase hexadecimal characters).
