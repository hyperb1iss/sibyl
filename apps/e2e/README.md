# Sibyl End-to-End Tests

These tests drive a running Sibyl through its API, its CLI, and its web app. CI runs them on every
code change, so you need them here to debug a failure, or to add a test.

## Run Them

First [set up a checkout](../../CONTRIBUTING.md). The tests do not start Sibyl, so start it
yourself, from the root of the repository:

```bash
moon run dev                    # SurrealDB, the API on 3334, and the web app on 3337
```

Then, in another terminal:

```bash
moon run e2e:test-api           # The API and the CLI
moon run e2e:test-browser       # The web app. Installs the Chromium that Playwright needs
moon run e2e:test               # Both. Run moon run e2e:playwright-install once before it
moon run e2e:test-perf          # The performance suite, which the others leave out
```

The moon tasks set `SIBYL_E2E_CLI_COMMAND`, so the CLI tests use the CLI from this checkout, not the
`sibyl` on your `PATH`.

### Keep Them Out of Your Development Data

The tests create users and memories. To keep those out of your development database, run the API
against a separate SurrealDB container on port 8011:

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

## Where Tests Go

```
tests/
├── conftest.py       # Shared fixtures (auth, clients, health checks)
├── api/              # API endpoint tests
├── cli/              # CLI command tests, run as separate processes
├── browser/          # Browser tests, with Playwright
└── perf/             # Multi-user performance suite
```

Give each test the marker of its folder: `api`, `cli`, `browser`, or `perf`. The moon tasks select
tests by marker, so a test without one runs only with `moon run e2e:test`. `slow` and `stress` mark
long-running and load tests.

## Sign In as Rarely as You Can

The login route allows five attempts a minute per client address, and a CI job signs in from a
single machine. A test that signs in once more than it needs to can make an unrelated one fail:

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

Each user signs up from your address, and the API takes ten sign-ups a minute from one address. For
more users than that, start the API with `SIBYL_RATE_LIMIT_ENABLED=false`.
