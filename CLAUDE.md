# Sibyl Development Guide

Sibyl is cross-agent memory for a whole team. A server (`sibyld`), a CLI (`sibyl`), an MCP endpoint
and a web app give agents and people the same memory, search, tasks and messages. Graph, content and
account data all live in SurrealDB.

| Read                                                                           | For                                                    |
| ------------------------------------------------------------------------------ | ------------------------------------------------------ |
| [`CONTRIBUTING.md`](CONTRIBUTING.md)                                           | Setting up, checks, commits and pull requests          |
| [`apps/api/README.md`](apps/api/README.md)                                     | The server: REST, MCP and background jobs              |
| [`apps/cli/README.md`](apps/cli/README.md)                                     | The `sibyl` command                                    |
| [`apps/web/README.md`](apps/web/README.md)                                     | The web app, its components and data hooks             |
| [`packages/python/sibyl-core/README.md`](packages/python/sibyl-core/README.md) | Models, the graph client, search and model calls       |
| [`docs/`](docs/index.md)                                                       | The published docs, for people who use or run a server |

## Use Sibyl to build Sibyl

This project's tasks, decisions and lessons are in Sibyl. Load the `sibyl` skill once per session,
or run `sibyl skill get contract`, and then use the CLI:

1. `sibyl context "<goal>"` before you start, and `sibyl task list --status doing,blocked`.
2. `sibyl task start <id>` when you pick up a task.
3. `sibyl remember "<title>" "<what, why, how>"` as soon as you learn something that took effort.
4. `sibyl task complete <id> --learnings "<what the next person needs>"`.

## Commands

**Use `moon` for lint, tests, types and builds, always.** It runs what changed, in the right order
across packages. A bare `pnpm lint` or `pytest` misses problems in the packages that depend on
yours.

```bash
moon run dev              # SurrealDB, API with in-process jobs, and web
moon run stop             # stop them

moon run :check           # lint, types and tests in every project except e2e
moon run '~:check'        # the same, for the project you are in
moon run core:check       # one project; or one task: web:lint, api:test
moon run :test            # includes e2e, which needs a running stack

moon run install-dev      # editable sibyl and sibyld, and the skills
```

Python dependencies are managed by `uv`: `uv add`, `uv sync` (at the root, for every package) and
`uv run`. **Never run `uv pip`**, because it bypasses the lockfile.

| Service      | Port |
| ------------ | ---- |
| API and MCP  | 3334 |
| Web app      | 3337 |
| SurrealDB    | 8000 |
| Redis/Valkey | 6381 |

### Looking inside a running server

`sibyl debug` needs the organization owner, and `sibyl logs` the server's administrator. Add
`--json` for scripts.

```bash
sibyl debug status              # health of the API, worker, graph and queue, and recent errors
sibyl debug schema              # entity types and counts
sibyl debug query "SELECT name, entity_type FROM entity LIMIT 5;"   # read-only SurrealQL
sibyl logs tail -l error        # server log, with the jobs it runs; -n 100, -f to follow
```

## Layout

```
apps/api/                     sibyld, the server (serve, worker, db, export, migrate)
apps/cli/                     sibyl, the client command
apps/web/                     Next.js 16 web app
apps/e2e/                     end-to-end tests
packages/python/sibyl-core/   models, graph, retrieval, language model calls, services
skills/, hooks/               what `sibyl setup` installs for agents
charts/, infra/               Helm charts, and Ansible for one host
tools/                        dev, release and gate scripts behind the moon tasks
benchmarks/                   benchmark runners, cases and recorded results
docs/                         documentation site (VitePress)
```

## Rules that prevent real bugs

### Every graph operation names its organization

```python
from sibyl_core.services.graph import EntityManager

manager = EntityManager(client, group_id=str(org.id))
```

Each organization has its own SurrealDB namespace, `org_<uuid_hex>`. There is no default: a missing
`group_id` queries the wrong namespace or breaks isolation.

### One client per organization

Get it with `get_surreal_graph_client(group_id)`, or pass `group_id` to `EntityManager`. Never share
one across organizations. Its pool gives each query its own socket, so queries within an
organization run concurrently. Clients are kept in an LRU (`surreal_graph_client_cache_size`,
default 64). Evicting one marks its schema dirty at once, and the client closes after 60 idle
seconds.

Embedded URLs (`memory://`, `mem://`, `surrealkv://`, `surrealkv+versioned://`, `file://`) are
clamped to one connection. **Don't lift that clamp as a tuning knob:** the compare-and-set fences
(dream checkpoints, source states, revisions, schema leases) have only run with one query at a time
per embedded namespace. In memory, every connection also has a store of its own.

### SurrealDB

- The RPC path is `/rpc`, over ws or http.
- `moon run dev` runs a SurrealDB 4.0 server with its data in `.moon/cache/surreal-dev`. It refuses
  a directory that a 3.x server wrote until you convert it once: back it up, then run
  `SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X=true moon run dev`.
- Embedded mode (`SIBYL_SURREAL_DATA_DIR`) has one writer in one process. Give it its own directory.
- `memory://` is for tests. The config validator refuses it in production.

### Next.js 16

- Components are server components. Add `'use client'` only where one is needed.
- The middleware file is `proxy.ts`, not `middleware.ts`.
- `/api/*` is forwarded to the API on port 3334.

## Documentation

- `moon run docs-truth-test` holds the docs to the code: links, endpoints, request bodies, MCP
  arguments, settings and their defaults, chart values, moon tasks and paths. The CLI tests do the
  same for `sibyl` commands. When one fails, fix the page, or the code if the page is right.
- When you move or merge a page, add its old address to `docs/.vitepress/redirects.mts`.
- [`MARKETING_POSITIONING.md`](docs/architecture/MARKETING_POSITIONING.md) decides what the README,
  the docs home and the website may claim.
- Never put real people, companies, hostnames or private projects in an example.

## Releases

Releases go through the Release workflow (`.github/workflows/release.yml`), following
[`docs/admin/releasing.md`](docs/admin/releasing.md). The workflow proves every release gate on the
exact candidate commit: the image CVE scans, the E2E fixture, same-SHA Nightly Regression and CI
evidence, and the forced RC gate bundle.

- **Never hand-run the release gate list or cut a release manually.** No local `moon run` sequence,
  hand-made version commit, tag, or `gh release create` stands in for the workflow. Run a gate
  locally only to debug a failure the workflow reported (the runbook appendix maps each one).
- **Agents may dispatch the dry run:**
  `gh workflow run release.yml --ref main -f version=X.Y.Z -f dry_run=true`. Leave `nightly_run_id`
  empty; the workflow finds or dispatches the same-SHA nightly itself.
- **The real run needs the maintainer's explicit approval** for the version commit on `main`, the
  tag, and the publish run, given after a green dry run. A green dry run is evidence for that
  request, not the approval. The real run takes the `expected_sha` the dry run's summary prints, so
  it cuts only the approved commit. No agent dispatches `dry_run=false` on its own.

## Design: Hex

SilkCircuit colors as flat, solid blocks: wide Saira type, square edges, hexagons, 4px gaps instead
of borders, and lowercase headings with real names in their real casing. Magenta means one thing:
selected, or the action you are about to take.

```css
--color-fill-magenta: #e135ff; /* selected, your action */
--color-fill-cyan: #80ffea; /* projects, decisions, live */
--color-fill-coral: #ff6ac1; /* rules, gotchas */
--color-fill-yellow: #f1fa8c; /* tasks, warnings */
--color-fill-green: #50fa7b; /* done, sources */
--color-fill-red: #ff6363; /* blocked, errors */
```

Those are solid blocks, always with near-black text on them. Text and icons use the `sc-*` tokens,
which each theme (Neon, Dawn) tunes for its own background. Read
[`apps/web/DESIGN_SYSTEM.md`](apps/web/DESIGN_SYSTEM.md) before building any screen.

The logo files are in `docs/public/brand/`. The tagline is "collective intelligence", and
[`MARKETING_POSITIONING.md`](docs/architecture/MARKETING_POSITIONING.md) says where it goes.
