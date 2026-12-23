# Contributing to Sibyl

This guide takes you from a clone to a passing check, a running server, and a first pull request. It
is the one place for development setup. The README of each package says how that package is
organized.

## 1. Set Up a Checkout

You need Git, and Docker or Podman with Compose for the database. The setup script installs the
rest, at the versions pinned in `.prototools`.

```bash
git clone https://github.com/hyperb1iss/sibyl.git   # or your fork
cd sibyl
./setup-dev.sh              # macOS and Linux
pwsh -File .\setup-dev.ps1  # Windows, with PowerShell 7 or later
```

The script ends with `Setup Complete`. If your shell cannot find `moon` afterwards, open a new
terminal.

It installs [proto](https://moonrepo.dev/proto), which manages the tool versions, then moon, node,
pnpm, python and uv, all dependencies, and the pre-commit hooks. To do the same by hand:

```bash
curl -fsSL https://moonrepo.dev/install/proto.sh | bash
proto install               # moon, node, pnpm, python and uv
uv sync --all-groups
pnpm install
uv run pre-commit install
```

## 2. Run the Checks

```bash
moon run :check
```

This lints, type-checks, and tests every project, and it needs no running server. It is what your
change must pass. The first run is the slow one: [moon](https://moonrepo.dev/moon) caches results
and afterwards runs only what your changes affect.

**Use `moon run` for lint, tests, builds, and type checks.** Raw `pnpm` or `uv` commands skip the
cache and miss problems in the packages that depend on yours. While you work, run less:

| Command                | Runs                                                      |
| ---------------------- | --------------------------------------------------------- |
| `moon run api:test`    | One task in one project                                   |
| `moon run core:check`  | Lint, type check, and tests for one project               |
| `moon run '~:check'`   | The same, for the project whose folder you are in         |
| `moon run :lint`       | One task in every project                                 |
| `moon run :fix`        | Automatic lint and format fixes in every project          |
| `moon run docs:fix`    | The same, for the pages under `docs/`                     |
| `moon run trust-gates` | The checks on releases, permissions, and published claims |

Avoid `moon run :test`. It includes the end-to-end tests, which fail without a running server. They
have [their own guide](apps/e2e/README.md).

## 3. Run Sibyl From Your Checkout

```bash
export SIBYL_OPENAI_API_KEY=sk-...   # for embeddings
moon run dev
```

This starts SurrealDB on port 8000, the API on 3334, and the web app on 3337. Background jobs run
inside the API. In another terminal, check that the API answers:

```bash
curl -s http://localhost:3334/api/health   # starts with {"status":"healthy","version":
```

Then open `http://localhost:3337` and create the first account. Ctrl+C stops the API and the web
app, and `moon run stop` also stops the database. Your data stays in `.moon/cache/surreal-dev`.

Some things to know:

- **Edits to `apps/web` and `apps/api` reload by themselves.** After a change to `sibyl-core`,
  restart `moon run dev`: the API watches only its own folder.
- **Settings come from your shell.** The dev server does not read a `.env` file. The
  [environment variable reference](docs/deployment/environment.md) lists every setting, including
  the other embedding and language model providers. You do not need `SIBYL_JWT_SECRET`: the server
  makes one and saves it in `~/.sibyl/jwt.key`.
- **Stop any other local Sibyl first,** for example one that `sibyl up` started, because it uses the
  same ports.
- **`moon run dev-lan`** makes the dev server reachable from other devices on your network.
- **`uv run sibyl` runs the CLI from your checkout.** To use it with the dev server, save that
  server once with `uv run sibyl auth login http://localhost:3334 -c dev`, and then add `-C dev` to
  each command.
- **`moon run install-dev` replaces the `sibyl` and `sibyld` commands of your whole machine** with
  your checkout, and installs its agent skill. Skip it if you use Sibyl for real work on the same
  machine.

## 4. Find Your Way Around

| Folder                                                               | What it is                                         | moon project |
| -------------------------------------------------------------------- | -------------------------------------------------- | ------------ |
| [`apps/api`](apps/api/README.md)                                     | The server, `sibyld`                               | `api`        |
| [`apps/cli`](apps/cli/README.md)                                     | The `sibyl` command                                | `cli`        |
| [`apps/web`](apps/web/README.md)                                     | The web app                                        | `web`        |
| [`apps/e2e`](apps/e2e/README.md)                                     | End-to-end tests                                   | `e2e`        |
| [`packages/python/sibyl-core`](packages/python/sibyl-core/README.md) | Models, database, search, and language model calls | `core`       |
| `docs`                                                               | This documentation                                 | `docs`       |
| `skills`                                                             | The skill that teaches agents to use Sibyl         | `skills`     |
| [`hooks`](hooks/README.md)                                           | The Claude Code hook                               | `hooks`      |
| `infra`                                                              | The Ansible role                                   | `infra`      |
| `charts`, `tools`, `benchmarks`                                      | Helm charts, release and trust checks, benchmarks  | `root`       |

To change how memories are found, start with
[How Recall Works](docs/architecture/retrieval-system.md) and
[Benchmark Methodology](docs/testing/benchmark-methodology.md).

Python uses **uv** for dependencies, **ruff** for lint and format, **ty** for types, and pytest. Add
a dependency with `uv add`, and never run `uv pip`, which bypasses the lock file. The web app uses
**pnpm**, **Biome**, `tsc`, and **Vitest**.

## 5. Open a Pull Request

1. Fork the repository, and branch from `main` with a name such as `fix/login-redirect` or
   `fix/session-timeout`.
2. Make small commits that each do one thing. The pre-commit hooks format Python and reject files
   over 1 MB. If a hook changes a file, add it and commit again.
3. Update the docs in the same pull request when you change what users see.
4. Run `moon run :check`.
5. Open the pull request against `main`, and say what changed and why.

CI must be green before a merge. It picks its jobs from the paths you changed, so a change to the
docs runs less than a change to the server. Code changes also run the end-to-end tests and the live
database tests, so you do not have to run those yourself.

If the **Detect Changes** job fails with `unmatched CI path`, you added a top-level file or folder
that CI does not know. Add it to `tools/release/ci_changes.py`.

### Commit Messages

Sibyl uses [Conventional Commits](https://www.conventionalcommits.org/):
`type(scope): short summary`. The types are `feat`, `fix`, `refactor`, `docs`, `style`, `test`,
`chore`, `perf`, `build`, and `ci`.

- Write the summary as a command ("add", not "added"), in 72 characters or fewer, with no period at
  the end.
- Add a body that says why, wrapped at 72 characters.

```text
fix(cli): keep the project when the server is unreachable

A queued write lost its project, so it was saved to the default one when
the server came back.
```

## License

Sibyl is licensed under [Apache-2.0](LICENSE). By contributing, you agree that your contributions
are licensed under the same terms.
