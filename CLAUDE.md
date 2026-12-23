# Sibyl Development Guide

## Project Overview

**Sibyl** is cross-agent memory for a whole team. A server (`sibyld`), a CLI (`sibyl`), an MCP
endpoint and a web app give agents and people the same persistent memory, search, tasks, and
messages. Graph, content, and auth data all live in SurrealDB.

**See package READMEs for detailed documentation:**

- [`README.md`](README.md): project overview, quickstart, philosophy
- [`apps/api/README.md`](apps/api/README.md): server daemon (`sibyld`), MCP API, REST endpoints
- [`apps/cli/README.md`](apps/cli/README.md): client CLI (`sibyl`), user commands
- [`apps/web/README.md`](apps/web/README.md): web UI, components, React Query hooks
- [`packages/python/sibyl-core/README.md`](packages/python/sibyl-core/README.md): core library,
  models, graph client

---

## Sibyl Integration

**This project uses Sibyl as its own knowledge repository.**

### ALWAYS Use Skills

**Use `/sibyl`** for ALL Sibyl operations. This skill knows the correct patterns and handles
authentication properly.

- `/sibyl` - Search, explore, add knowledge, manage tasks, project audits, sprint planning

**Never call Sibyl MCP tools or CLI directly** without going through a skill first.

**Use `/uv`** before running any `uv` commands. The skill provides current best practices and
prevents common mistakes.

- **NEVER run `uv pip`**: it bypasses the project's dependency management. Use `uv add`, `uv sync`,
  or `uv run` instead.

### Research → Do → Reflect Cycle

Every significant task follows this cycle:

**1. RESEARCH** (before coding)

```
/sibyl context "topic"
/sibyl search "patterns for topic"
```

**2. DO** (while coding)

```
/sibyl task start <id>
```

**3. REFLECT** (after completing)

```
/sibyl task complete <id> --learnings "What I learned"
/sibyl remember "Pattern Title" "What, why, how, caveats"
```

---

## Quick Reference

### Monorepo Structure

```
sibyl/
├── apps/
│   ├── api/              # sibyld - Server daemon (serve, worker, db)
│   ├── cli/              # sibyl - Client CLI (context, remember, task, etc.)
│   ├── web/              # Next.js 16 frontend
│   └── e2e/              # End-to-end tests
├── packages/python/
│   └── sibyl-core/       # Shared library (models, graph, ai, retrieval, services)
├── skills/               # Agent skills (installed for Claude Code and Codex)
├── hooks/                # Claude Code SessionStart hook
├── charts/               # Helm charts
├── infra/                # Ansible self-host
├── tools/                # Dev, test, release, and gate scripts behind the moon tasks
├── benchmarks/           # Benchmark runners, cases, and recorded results
├── docs/                 # Documentation site (VitePress)
└── docker-compose*.yml   # Local, quickstart, and production compose files
```

### CLI Executables

| Binary   | Package    | Purpose                                                                 |
| -------- | ---------- | ----------------------------------------------------------------------- |
| `sibyld` | `apps/api` | Server daemon (serve, worker, db, bootstrap, export, generate, migrate) |
| `sibyl`  | `apps/cli` | Client CLI (context, remember, reflect, search, task, project, explore) |

### Development Commands

**⚡ Always use `moon` for monorepo operations.** Moon handles task orchestration, caching, and
cross-package dependencies. Never use raw `pnpm`/`uv` commands for lint, test, build, or typecheck.

```bash
# Lifecycle
moon run dev              # Start SurrealDB, API with in-process jobs, and web. Default.
moon run stop             # Stop all services

# Quality (from any directory)
moon run :lint            # Lint every project
moon run :test            # Test every project (includes e2e, which needs a running stack)
moon run :typecheck       # Typecheck every project
moon run :check           # Lint + typecheck + test in every project except e2e
moon run '~:check'        # Same, for the project you are in

# Target specific packages
moon run web:lint         # Lint web app
moon run api:test         # Test API
moon run core:check       # Full check on sibyl-core

# Build & Install
moon run install-dev      # Install everything editable (sibyl, sibyld, skills)
moon run install          # Install everything (production)
```

**Why moon?** Caches results, runs only what changed, handles dependencies between packages. A bare
`pnpm lint` won't respect the monorepo graph and may miss cross-package issues.

### Dev Introspection Tools

**Use these when debugging Sibyl itself.** Requires OWNER role.

```bash
# System health at a glance
sibyl debug status              # API/worker/graph/queue health + recent errors

# Inspect the graph directly
sibyl debug schema              # Entity types and counts
sibyl debug query "SELECT name, entity_type FROM entity LIMIT 5;"   # Run read-only SurrealQL queries

# Server logs
sibyl logs tail                 # Last 50 log entries
sibyl logs tail -n 100          # More entries
sibyl logs tail -l error        # Filter by level (debug/info/warning/error)
sibyl logs tail -s api          # Filter by service (api/worker)
sibyl logs tail -f              # Stream in real-time (Ctrl+C to stop)

# JSON output for scripting
sibyl debug status --json
sibyl logs tail --json
```

**When to use:**

- Tests failing mysteriously → `sibyl logs tail -l error`
- Graph queries returning unexpected results → `sibyl debug query "SELECT * FROM entity LIMIT 5;"`
- Need to understand entity distribution → `sibyl debug schema`
- Something feels broken → `sibyl debug status`

### Ports

| Service             | Port |
| ------------------- | ---- |
| API + MCP           | 3334 |
| Frontend            | 3337 |
| SurrealDB (default) | 8000 |
| Redis/Valkey        | 6381 |

---

## Key Patterns

### Multi-Tenancy

**Every graph operation requires org context - NO defaults:**

```python
manager = EntityManager(client, group_id=str(org.id))
```

Each organization gets its own isolated Surreal namespace (`org_<uuid_hex>`). Forgetting org scope
queries the wrong namespace or breaks isolation.

### Surreal Connection Pooling & Concurrency

Each org gets a dedicated, connection-pooled SurrealDB client scoped to its namespace. Get it via
`get_surreal_graph_client(group_id)` (or pass `group_id` to `EntityManager`); never share one client
across orgs. The pool hands out independent sockets (one query per socket at a time), so queries
within an org run concurrently. Clients are cached per `group_id` in an LRU
(`surreal_graph_client_cache_size`, default 64). Evicting a client marks its schema dirty at once;
the client itself closes after it has been idle for 60 seconds. Embedded URLs (`memory://`,
`mem://`, `surrealkv://`, `surrealkv+versioned://`, `file://`) are clamped to a single connection,
and that is a correctness boundary: the embedded engine misses write-write conflicts, so each
namespace must write through one client. Don't lift the clamp as a tuning knob.

### Package Imports

```python
# Core library
from sibyl_core.models import Task, Entity
from sibyl_core.services.graph import EntityManager

# Server-side (apps/api)
from sibyl.auth.dependencies import get_current_user
from sibyl.cli.common import ELECTRIC_PURPLE
```

---

## Common Gotchas

### SurrealDB (default)

- **Port 8000** for ws/http; RPC path is `/rpc`
- **Dev server:** `moon run dev` runs a SurrealKV-backed SurrealDB 4.0 server with data in
  `.moon/cache/surreal-dev`. A directory a 3.x server wrote is refused until it is converted once:
  back it up, then run `SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X=true moon run dev`
- **Embedded mode** (`SIBYL_SURREAL_DATA_DIR`, SurrealKV) is single-writer and single-process; give
  it its own directory
- **Namespace-per-org** (`org_<uuid_hex>`): missing group_id routes queries to the wrong namespace
- **Memory mode** (`memory://`) is test-only; forbidden in production via config validator

### Next.js 16

- Server components are default - add `'use client'` only when needed
- Middleware file is `proxy.ts` (not `middleware.ts`)
- API rewrites: `/api/*` proxies to backend `:3334`

### Monorepo

- **Use `moon run` for everything**: lint, test, build, typecheck. No exceptions.
- **Run `/uv` skill first** before any uv commands to get current best practices
- **NEVER use `uv pip`**: always use `uv add`, `uv sync`, or `uv run` instead
- Run from workspace root unless working on isolated package
- `uv sync` at root syncs all Python deps
- Raw `pnpm`/`uv` commands bypass moon's caching and dependency graph

---

## Task Workflow

When working on Sibyl itself:

1. **Run `/sibyl`** at session start
2. **Check current tasks:** `sibyl task list --status doing`
3. **Start a task:** `sibyl task start <id>`
4. **Search for context:** Query Sibyl for relevant patterns
5. **Implement** following patterns in the READMEs
6. **Complete with learnings:** `sibyl task complete <id> --learnings "..."`
7. **Capture new knowledge:** Add patterns for gotchas discovered

---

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

---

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
