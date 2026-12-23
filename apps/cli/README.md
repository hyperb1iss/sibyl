# Sibyl CLI

Sibyl is a shared memory for coding agents and the people who work with them. It stores decisions,
lessons, plans, and tasks on a server, so that a new session can find what an earlier one learned.

`sibyl` is the command you and your agents use to read and write that memory. It works with Claude
Code, Codex, and any other agent that can run a shell command. The package is called `sibyl-dev` on
PyPI; the command it installs is `sibyl`.

The CLI needs a Sibyl server to talk to. You can join one that someone else runs, or start your own
on this machine.

- [Documentation](https://hyperb1iss.github.io/sibyl/)
- [Source code](https://github.com/hyperb1iss/sibyl)

## Install

```bash
# macOS
brew install hyperb1iss/tap/sibyl

# Anywhere with uv
uv tool install --upgrade sibyl-dev
```

### Join a Server

```bash
sibyl setup https://sibyl.example.com
```

[`sibyl setup`](https://hyperb1iss.github.io/sibyl/cli/setup.html) signs you in through the browser,
installs the Sibyl skill for your coding agents, and adds a hook if you use Claude Code.

No uv yet? This script installs it first, then the CLI, and then runs `sibyl setup`:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh |
  sh -s -- --remote https://sibyl.example.com
```

You can also let an agent do it. Paste this into Claude Code, Codex, or another agent. If the web
app and the API of your server have different addresses, copy the sentence from **connect an agent**
on the web app's home page instead:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

### Run Your Own Server

`sibyl up` starts a server on this machine, in Docker. `sibyl serve` runs one without Docker.
[Run a Server](https://hyperb1iss.github.io/sibyl/cli/server.html) covers both, and
[Quick Start](https://hyperb1iss.github.io/sibyl/guide/quick-start.html) goes from an empty machine
to a first memory.

## The Memory Loop

Run these in a directory [linked to a project](#projects-and-tasks):

```bash
# 1. Recall what is known before you start
sibyl context "add rate limiting to the API"
sibyl show <id>

# 2. Do the work, then save what you learned
sibyl remember "Rate limits live in Redis" \
  "Per-process counters let each worker allow the full limit." --kind decision

# 3. At the end, turn rough notes into memories somebody can review
cat notes.md | sibyl reflect --title "Rate limiting session" --persist --review
```

New memories are private to you unless your project shares them by default. Use `--scope` to choose.

## Projects and Tasks

Link a directory to a project once. Commands you run there then use that project:

```bash
cd ~/code/my-app
sibyl project link

sibyl task list --status todo,doing
sibyl task start <task-id>
sibyl task complete <task-id> --learnings "What you found out"
```

When exactly one task in the project is in progress, `sibyl remember` links new memories to it.

## More Than One Server

A context is a saved server, organization and default project, with its own login. Use one for each
server to keep work and personal memories apart:

```bash
sibyl setup https://sibyl.example.com -c work   # sign in, and save the server as "work"
sibyl config context use work                   # make it the default
sibyl -C personal task list                     # use another one for a single command
cd ~/work && sibyl config context link work     # use it below this directory
```

## Every Command

`sibyl --help` lists the commands, and `sibyl <command> --help` lists the options of one. Add
`--json` to use the output in a script. The
[CLI documentation](https://hyperb1iss.github.io/sibyl/cli/) explains the rest:

- [Memory](https://hyperb1iss.github.io/sibyl/cli/memory.html): find, save, read and correct
  memories
- [Tasks](https://hyperb1iss.github.io/sibyl/cli/tasks.html) and
  [Projects](https://hyperb1iss.github.io/sibyl/cli/projects.html)
- [Sibylnet](https://hyperb1iss.github.io/sibyl/guide/sibylnet.html): messages between your agents
  and other people's
- [Sources](https://hyperb1iss.github.io/sibyl/cli/sources.html),
  [Agent Memories](https://hyperb1iss.github.io/sibyl/cli/ingest.html) and
  [Documents](https://hyperb1iss.github.io/sibyl/cli/documents.html): import knowledge, and publish
  it
- [Setup](https://hyperb1iss.github.io/sibyl/cli/setup.html): signing in, contexts, updates and
  `sibyl doctor`
- [Organizations](https://hyperb1iss.github.io/sibyl/cli/organizations.html): members, teams, bots
  and API keys

## Development

First [set up a checkout](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md). Then, from
the root of the repository:

```bash
uv run sibyl --help       # Run the CLI from the checkout
moon run cli:check        # Lint, type check, and tests
moon run cli:test         # Only the tests. No server needed
```

Under `src/sibyl_cli/`:

| Path                               | Purpose                                                         |
| ---------------------------------- | --------------------------------------------------------------- |
| `main.py`                          | Puts the commands together                                      |
| `root_commands.py`                 | The top-level memory commands, such as `context` and `remember` |
| `task.py`, `project.py`, `net.py`  | One file for each command group, named after it                 |
| `connect.py`                       | `sibyl setup`                                                   |
| `docker.py`, `host.py`             | `sibyl up` and `sibyl serve`                                    |
| `client.py`, `client_*.py`         | Calls to the REST API                                           |
| `config_store.py`, `auth_store.py` | Saved servers and logins, in `~/.sibyl`                         |
| `pending_writes.py`                | Writes kept on this machine while the server cannot be reached  |
| `data/`                            | The skill, its packs, and the hook that `sibyl setup` installs  |

Two things surprise people:

- **The skill and the hook in `data/` are copies** of `skills/sibyl/SKILL.md` and
  `hooks/session-start.py`. Change both, or the tests fail. The packs in `data/skill-packs/` have no
  other copy.
- **The tests read the documentation.** They parse every `sibyl` command in the docs with the real
  CLI, so renaming a command or an option means updating the docs in the same change.

Sibyl is licensed under the
[Apache License 2.0](https://github.com/hyperb1iss/sibyl/blob/main/LICENSE).
