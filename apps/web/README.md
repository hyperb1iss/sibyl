# Sibyl Web UI

The Sibyl web app: browse and search shared memory, manage tasks and sources, follow what agents and
teammates are doing, and administer the server. It is a Next.js 16 app that talks to the Sibyl API.

## Quick Reference

```bash
moon run dev                  # Start SurrealDB, the API and the web app together
moon run web:dev              # Start only the web app, on :3337
moon run web:build            # Production build
moon run web:lint             # Biome check
moon run web:typecheck        # TypeScript check

# Generate API types from OpenAPI (needs the API running on :3334)
moon run web:generate-types
```

`web:dev` needs a running API to sign in and load data.

## Features

- **Dashboard:** Stats, activity, onboarding checklist
- **Team:** Who on the team did what, and when
- **Net:** The messages agents send each other through Sibyl
- **Tasks:** Kanban workflow with inline editing
- **Projects & Epics:** Plan work across larger efforts
- **Graph:** Interactive force-directed visualization
- **Search:** Semantic search with filters
- **Memory:** The memory workspace, raw captures, source imports, and synthesis
- **Sources:** Documentation crawl management and document inspection
- **Artifacts:** Reports an agent or a person published, at `/a/<artifact id>/<revision>`
- **Settings:** Organizations, teams, API keys, security, language models, embeddings, backups,
  audit log, system settings, and preferences

## Stack

- **Framework:** Next.js 16 (App Router)
- **UI:** React 19, Tailwind CSS v4
- **State:** React Query, with live updates over a WebSocket
- **Design:** SilkCircuit, Sibyl's own design system
- **Tooling:** Biome, Vitest, Storybook, TypeScript

## Key Directories

```
src/
├── proxy.ts          # Sends visitors without a session to /login
├── app/
│   ├── (main)/       # Authenticated routes
│   │   ├── team/     # Team activity
│   │   ├── net/      # Agent channels and messages
│   │   ├── tasks/    # Task workflow
│   │   ├── projects/ # Project management
│   │   ├── epics/    # Epic planning
│   │   ├── entities/ # Entity browser
│   │   ├── graph/    # Visualization
│   │   ├── memory/   # Memory workspace, captures, imports, synthesize
│   │   ├── archive/  # Raw capture archive
│   │   ├── search/   # Semantic search
│   │   ├── sources/  # Crawl sources and documents
│   │   └── settings/ # Profile, preferences, org, teams, security, data, and admin pages
│   ├── a/            # Published artifact pages
│   ├── agent/        # Setup steps for coding agents, as Markdown
│   ├── login/        # Authentication (incl. OIDC SSO providers)
│   ├── reset-password/
│   └── setup/        # First-run setup
├── components/       # One folder per feature, for example graph/, memory/ and tasks/
│   └── ui/           # Base components
└── lib/
    ├── api.ts        # API client; the code is in api/, one file per domain
    ├── hooks.ts      # React Query hooks; the code is in hooks/
    ├── constants/    # Entity, status, navigation and graph constants
    └── websocket.ts  # Real-time client
```

## Configuration

The browser calls the API at `/api` on the web app's own address. `next.config.ts` forwards `/api/*`
to the API server, so the default setup needs no public API URL. When an ingress or gateway sits in
front of both, it routes `/api/*` to the API itself.

| Variable            | Default                     | Use                                            |
| ------------------- | --------------------------- | ---------------------------------------------- |
| `SIBYL_BACKEND_URL` | `http://127.0.0.1:3334`     | Where `/api/*` is forwarded                    |
| `SIBYL_API_URL`     | `http://127.0.0.1:3334/api` | API base URL for requests the web server makes |

Set both when the API runs somewhere else.

The moon tasks always serve the web app on port **3337** and read the API schema from port 3334.

## AI Settings

The **AI Services** page under **Settings** sets the language models, embeddings and provider API
keys. Organization owners and admins see it in the menu, but only a server admin can read or change
these settings. Language model settings apply to the whole server, and each job Sibyl uses a model
for (a "surface") has its own:

- `default`: shared fallback
- `crawler`: structured extraction for crawled documents
- `memory`: entity extraction from saved memories and session text
- `synthesis`: long-form generation and memory synthesis

Each field shows where its value comes from: `env`, `db`, or `default`. A field set by an
environment variable is disabled, because the API rejects the change with status `409` and error
`locked_by_env`. Admins can pick a model from the built-in list or enter a custom one, and can test
each surface, which shows latency, token counts, and any error.

A custom model is saved only after explicit confirmation, and the page marks it as unverified.

## SilkCircuit Palette

| Token         | Use                         |
| ------------- | --------------------------- |
| `--sc-purple` | Primary actions, importance |
| `--sc-cyan`   | Interactions, focus, links  |
| `--sc-coral`  | Data, hashes, numbers       |
| `--sc-yellow` | Warnings, attention         |
| `--sc-green`  | Success                     |
| `--sc-red`    | Errors                      |

There are two themes, Neon (dark) and Dawn (light). The default setting, System, follows the
operating system. See [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) for the token values, components and
rules.

## Testing

```bash
moon run web:test        # Vitest
moon run web:storybook   # Component stories on :6006
```
