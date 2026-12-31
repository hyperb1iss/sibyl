# Sibyl Web App

The web app for Sibyl: browse and search shared memory, manage tasks and sources, follow what agents
and teammates are doing, and administer the server. It is a Next.js 16 app that talks to the Sibyl
API. [Web App](https://hyperb1iss.github.io/sibyl/guide/web-app.html) describes it for users. This
page is for people who change it.

## Run and Test It

First [set up a checkout](../../CONTRIBUTING.md). Then, from the root of the repository:

```bash
moon run dev                  # SurrealDB, the API and the web app together
moon run web:dev              # Only the web app, on port 3337
moon run web:check            # Biome, type check, and tests
moon run web:test             # Only the tests (Vitest). No server needed
moon run web:storybook        # Component stories, on port 6006
moon run web:generate-types   # API types, from the API running on port 3334
```

`web:dev` needs a running API to sign in and load data. Run `web:generate-types` after you change a
request or response in the API.

It is built with React 19, Tailwind CSS v4, and React Query, with live updates over a WebSocket.

## How the Code Is Organized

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
│   │   ├── sources/  # Documentation sources and their documents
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

## What to Watch Out For

**The browser never needs the API's address.** It calls `/api` on the web app's own address, and
`next.config.ts` forwards that to the API server. When an ingress or gateway sits in front of both,
it routes `/api/*` to the API itself. Set both variables when the API runs somewhere else:

| Variable            | Default                     | Use                                            |
| ------------------- | --------------------------- | ---------------------------------------------- |
| `SIBYL_BACKEND_URL` | `http://127.0.0.1:3334`     | Where `/api/*` is forwarded                    |
| `SIBYL_API_URL`     | `http://127.0.0.1:3334/api` | API base URL for requests the web server makes |

**Middleware is in `src/proxy.ts`,** which is the name Next.js 16 uses for it.

**Colors come from tokens.** Use classes such as `text-sc-purple`, never a hex value, so that both
themes work. [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) has the tokens, the components, and the rules
for new interface code.

**Some settings pages need a server admin.** Organization owners and admins see **AI models** in the
menu, but only a server admin can read or change it. A field that an environment variable controls
is disabled, because the API rejects the change with status `409` and error `locked_by_env`.
