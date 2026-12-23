# Sibyl E2E Tests

End-to-end tests that drive a running Sibyl through its API, its CLI and its web app.

## Prerequisites

The tests do not start Sibyl. Start it first:

```bash
moon run dev          # SurrealDB, the API on :3334 and the web UI on :3337
```

The tests create users and memories. To keep those out of your development database, run the API
against a separate SurrealDB container on port 8011 instead:

```bash
moon run e2e-up       # Start the E2E database
SIBYL_SURREAL_URL=ws://localhost:8011/rpc \
SIBYL_SURREAL_USERNAME=root \
SIBYL_SURREAL_PASSWORD=root \
moon run api:serve
moon run web:dev      # In another terminal; only the browser tests need it
moon run e2e-down     # Afterwards: stop the E2E database and delete its data
```

Background jobs run inside the API process unless you configure Redis. With Redis, also start
`moon run api:worker`.

## Running Tests

```bash
# All tests except the performance suite
moon run e2e:test

# API & CLI tests only
moon run e2e:test-api

# Browser tests only
moon run e2e:test-browser

# Live multi-user performance suite
moon run e2e:test-perf
```

The moon tasks run the CLI from this checkout, not the `sibyl` on your `PATH`, by setting
`SIBYL_E2E_CLI_COMMAND="uv run --project ../cli sibyl"`.

## Sign-In Budget

The login route allows five attempts a minute per client address, and a CI job signs in from a
single machine, so the tests sign in as rarely as they can:

- Each pytest process signs in once through the API, with `SIBYL_E2E_EMAIL` and
  `SIBYL_E2E_PASSWORD`. If you set `SIBYL_E2E_ACCESS_TOKEN` to an access token for that account, it
  does not sign in at all. CI passes the token from the session its data-seeding step opened.
- The browser run also signs in once through the real login page, with or without a token.
- The test that replays the whole sign-in lifecycle uses its own forwarded client address, as a user
  on another machine would.

Set `SIBYL_E2E_API_LOG` to the path of the API server's log to check this. The browser run then
fails if any client address signed in five or more times over the whole job.

## Performance Suite

`moon run e2e:test-perf` puts load on the running API. Use the separate E2E database for it, because
it signs up test users and saves many memories.

Several users at once save memories, create graph entities, recall memories, search, and request
context packs. The suite then writes a JSON report under `.moon/cache/perf-results/`.

These variables change the load and the limits:

```bash
SIBYL_PERF_USERS=8 \
SIBYL_PERF_ITERATIONS=10 \
SIBYL_PERF_MAX_ERROR_RATE=0 \
SIBYL_PERF_MAX_P95_MS=2500 \
moon run e2e:test-perf
```

`SIBYL_PERF_MAX_P95_MS` fails the run when 95th-percentile latency is above the value. Leave it
unset, or set it to `0`, to record latency without a limit. `SIBYL_PERF_MAX_ERROR_RATE` defaults to
`0`, so any failed request fails the run.

## Test Categories

These are pytest markers, for use with `pytest -m`.

| Marker    | Description                           |
| --------- | ------------------------------------- |
| `api`     | REST API endpoint tests               |
| `cli`     | CLI command tests (via subprocess)    |
| `browser` | Browser automation tests (Playwright) |
| `perf`    | Live multi-user performance tests     |
| `slow`    | Long-running tests                    |
| `stress`  | Load tests                            |

## Browser Tests Setup

Browser tests use Playwright. `moon run e2e:test-browser` installs the Chromium build they need.
Before `moon run e2e:test`, install it yourself:

```bash
moon run e2e:playwright-install
```

## Structure

```
tests/
├── conftest.py       # Shared fixtures (auth, clients, health checks)
├── api/              # API endpoint tests
├── cli/              # CLI command tests
├── browser/          # Browser automation tests
└── perf/             # Multi-user performance suite
```
