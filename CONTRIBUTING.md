# Contributing to Sibyl

Thanks for your interest in Sibyl. This guide covers how to set up a development environment, the
quality gates every change must pass, and how we work.

Sibyl is dogfooded: **we use Sibyl to build Sibyl.** Tasks, learnings, and decisions for this
project live in Sibyl itself.

## Development Setup

You need Docker or Podman with Compose, because `moon run dev` runs SurrealDB in a container. The
setup script installs everything else. [proto](https://moonrepo.dev/proto) installs the tool
versions pinned in `.prototools`, and [moon](https://moonrepo.dev/moon) runs the repository's tasks.

```bash
# One command: installs proto, the pinned tools, the dependencies and the pre-commit hooks
./setup-dev.sh              # macOS / Linux
pwsh -File .\setup-dev.ps1  # Windows (PowerShell 7+)

# Or by hand
curl -fsSL https://moonrepo.dev/install/proto.sh | bash
proto install               # moon, node, pnpm, python and uv, at the versions in .prototools
uv sync --all-groups
pnpm install
uv run pre-commit install

# Give the server a key for embeddings and language model calls
export SIBYL_OPENAI_API_KEY=sk-...

# Install the sibyl and sibyld commands in editable mode, then start the stack
moon run install-dev
moon run dev
```

OpenAI is the default provider for embeddings. The
[environment variable reference](docs/deployment/environment.md) lists the other providers and their
settings. You do not need to set `SIBYL_JWT_SECRET` in development: the server generates one and
saves it in `~/.sibyl/jwt.key`.

`moon run dev` starts SurrealDB on `:8000`, the API on `:3334` and the web UI on `:3337`. Background
jobs run inside the API process. Check the API with `curl http://localhost:3334/api/health`, and
stop everything with `moon run stop`.

## Monorepo & moon

Sibyl is one repository with several packages, which moon calls projects. **Always use `moon run`**
for lint, test, build, and typecheck. It caches results, runs only what changed, and respects
cross-package dependencies. Raw `pnpm` or `uv` commands bypass that graph.

```bash
moon run :check           # Lint + typecheck + test in every project
moon run :lint            # Lint every project
moon run :typecheck       # Typecheck every project
moon run '~:check'        # Check only the project you are in
moon run api:test         # Run one task in one project
moon run core:check       # Full check on sibyl-core
```

`moon run :test` also starts the end-to-end tests, which fail without a running stack. Use
`moon run :check`, which leaves them out, or name the project.

Python packages use the Astral stack: **uv** (dependencies), **ruff** (lint/format), **ty** (type
checking). Never run `uv pip`; use `uv add`, `uv sync`, or `uv run`. The web app uses **pnpm**,
**Biome**, and **Vitest**.

## Quality Gates

Every change must pass `moon run :check` before review:

- **Lint:** ruff (Python), Biome (TypeScript)
- **Typecheck:** ty (Python), `tsc` (TypeScript)
- **Tests:** pytest (Python), Vitest (web)

End-to-end tests under `apps/e2e/` require a running stack. See
[`apps/e2e/README.md`](apps/e2e/README.md).

## Commit Conventions

Sibyl uses [Conventional Commits](https://www.conventionalcommits.org/):
`type(scope): short summary`.

- Common types: `feat`, `fix`, `refactor`, `docs`, `style`, `test`, `chore`, `perf`, `build`, `ci`.
- Subject line in imperative mood, 72 characters or fewer, no trailing period.
- Every commit gets a body explaining why, wrapped at 72 characters.

## Pull Requests

1. Fork and branch from `main` (`feat/...`, `fix/...`, `docs/...`).
2. Make focused, atomic commits.
3. Run `moon run :check` and make sure it passes.
4. Open a PR against `main` with a clear description of what changed and why.
5. CI must be green before merge.

## License

Sibyl is licensed under **Apache-2.0**. By contributing, you agree that your contributions are
licensed under the same terms. See [LICENSE](LICENSE).
