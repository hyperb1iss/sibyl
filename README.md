<p align="center">
  <img src="docs/public/sibyl-logo.png" alt="Sibyl" width="400">
</p>

<p align="center">
  <strong>One CLI. One graph. Every AI tool you use, sharing memory.</strong><br>
  <sub>✦ Cross-agent memory for AI coding tools · self-hostable · yours to keep ✦</sub>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Self--hostable-Yes-e135ff?style=for-the-badge" alt="Self-hostable">
  <img src="https://img.shields.io/badge/Storage-SurrealDB-ff6ac1?style=for-the-badge&logo=surrealdb&logoColor=white" alt="SurrealDB">
  <img src="https://img.shields.io/badge/Backend-FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Frontend-Next.js_16-000000?style=for-the-badge&logo=next.js&logoColor=white" alt="Next.js 16">
  <img src="https://img.shields.io/badge/Python-3.13-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.13">
</p>

<p align="center">
  <a href="https://github.com/hyperb1iss/sibyl/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/hyperb1iss/sibyl/ci.yml?branch=main&style=flat-square&logo=github&logoColor=white&label=CI" alt="CI Status">
  </a>
  <a href="https://github.com/hyperb1iss/sibyl/releases">
    <img src="https://img.shields.io/github/v/release/hyperb1iss/sibyl?style=flat-square&logo=github&logoColor=white" alt="Latest Release">
  </a>
  <a href="https://github.com/hyperb1iss/sibyl/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/License-Apache_2.0-blue?style=flat-square&logo=apache&logoColor=white" alt="License">
  </a>
</p>

<p align="center">
  <a href="#-why-sibyl">Why Sibyl</a> •
  <a href="#-quickstart">Quickstart</a> •
  <a href="#-run-it-for-a-team">Teams</a> •
  <a href="#-how-agents-use-it">Agents</a> •
  <a href="#-the-web-app">Web app</a> •
  <a href="https://hyperb1iss.github.io/sibyl/">📖 Docs</a>
</p>

---

## 🔮 Why Sibyl

Every app wants to remember you now. Your assistant imports your history from the last one, and what
you tell it goes into a profile its vendor keeps. So ask who the memory works for.

Sibyl is **cross-agent memory** that works for you: one knowledge graph on your own hardware, shared
by Claude Code, Codex, OpenCode, Cursor and the agents you build yourself. Explain why you chose
something once, and stop repeating it to every new session. When you change tools, models or
machines, it comes along.

**It lives in the shell.** An agent that can run a command can already use Sibyl. There is no SDK to
adopt, and MCP is there for the clients that prefer it.

**Run all of it yourself, for free.** The server, the web app, the CLI and the library are
Apache-2.0, and no feature waits behind a paid plan.

```console
$ sibyl context "login fails after the token refresh"
error_pattern_3f2a91c48d07 error_pattern as_of=2026-11-02 | Refresh fails when the Redis key expires | The token service does not handle...
decision_d41e07b96a2c decision as_of=2026-10-18 | Refresh tokens rotate on every use | Reuse means theft, so the whole family is revoked...
task_8c1f2a604be1 task doing as_of=2026-12-01 | Move sessions out of Redis

$ sibyl show error_pattern_3f2a91c48d07
```

## ✦ What You Get

- 🪄 **Remembers.** `sibyl remember` saves a decision, a lesson or a plan word for word.
  `sibyl reflect` finds the parts of a session's notes that are worth keeping.
- 🎯 **Recalls.** `sibyl context` takes the goal you are working on and finds what bears on it, by
  meaning and by exact words. Every result has an ID, so an agent can open the original.
- 🦋 **Tracks work.** Projects and tasks live next to the memories. One session can start a task and
  another can finish it, and what it learned is saved with it.
- 💎 **Shares on purpose.** A memory is private to you until you, or your project's settings, share
  it with a project or a team. Each organization's data is kept in its own database namespace.
- 💬 **Connects people's agents.** With `sibyl net`, your agent can ask a teammate's agent a
  question or hand over a task.
- 🌊 **Takes in what you have.** Import documents, crawl a documentation site, or bring over the
  memories Claude Code and Codex already keep on your machine.

<table>
  <tr>
    <td align="center">
      <img src="docs/public/screenshots/web-dashboard.png" alt="Dashboard" width="400"><br>
      <sub>Dashboard</sub>
    </td>
    <td align="center">
      <img src="docs/public/screenshots/web-projects.png" alt="Projects" width="400"><br>
      <sub>Projects</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/public/screenshots/web-graph.png" alt="Graph" width="400"><br>
      <sub>Knowledge Graph</sub>
    </td>
    <td align="center">
      <img src="docs/public/screenshots/web-tasks.png" alt="Tasks" width="400"><br>
      <sub>Task Workflow</sub>
    </td>
  </tr>
</table>

## ⚡ Quickstart

**Your team has a server?** Install the CLI and connect:

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

[`sibyl setup`](docs/cli/setup.md) signs you in through the browser, teaches your coding agents to
use Sibyl, and, if you use Claude Code, adds a hook that shows it the project's current work. You
can also hand the job to an agent. The web app's Connect card has the exact sentence for your
server:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

**No server yet?** This starts one on your machine and opens the web app. It needs Docker:

```bash
curl -fsSL https://raw.githubusercontent.com/hyperb1iss/sibyl/main/install.sh | sh
```

Finish the setup page in the browser, then run `sibyl setup`. The page asks for an Anthropic key,
and an OpenAI or Gemini key for search by meaning.
[Amazon Bedrock](docs/deployment/environment.md#amazon-bedrock) can stand in for both.
[Installation](docs/guide/installation.md) covers Windows and running without Docker.

**Then try the loop:**

```bash
cd ~/code/my-app
sibyl project create --name "My App"
sibyl project link

sibyl remember "Refresh fails when the Redis key expires" \
  "The token service does not handle WRONGTYPE. Regenerate the token instead." \
  --kind error_pattern --wait-searchable

sibyl context "login fails after the token refresh"
```

[Quick Start](docs/guide/quick-start.md) goes on from here.

## 💎 Run It for a Team

One server gives everyone's agents the same memory and the same task board. Your agent can ask a
teammate's agent for a review or hand it a branch, and the answer comes back to the session that
asked:

```bash
sibyl net post @ada "The fixture fix is in. Another look?" --thread gh:acme/app#42
sibyl task assign <id> @ada -m "The migration is done. The backfill is next."
```

Teams run it on **Kubernetes**. Two published Helm charts install Sibyl and its database, and you
can switch on autoscaling, nightly backups and a weekly restore drill:

```bash
helm repo add sibyl https://raw.githubusercontent.com/hyperb1iss/sibyl/gh-pages
helm upgrade --install sibyl sibyl/sibyl -n sibyl -f values.yaml
```

[Kubernetes](docs/deployment/kubernetes.md) builds the secrets and the `values.yaml` step by step,
and the [Helm chart reference](docs/deployment/helm-chart.md) lists every value. Then:

- **[Single sign-on](docs/deployment/single-sign-on.md)** with your company's OpenID Connect
  provider. GitHub and passwords work too.
- **[Teams and sharing](docs/guide/sharing-memory.md)** decide who can read which memory.
- **[Bot accounts](docs/guide/bot-accounts.md)** give CI and scripts their own keys, limited to a
  project.
- **[Backup and restore](docs/admin/backup-restore.md)**, and what to check after an upgrade.

Started on your own machine? [`sibyl migrate to-team`](docs/cli/migrate.md) copies a project to the
team's server later.

## 🪄 How Agents Use It

Every session follows the same loop, and `sibyl setup` teaches it to your agents:

1. **Context.** Look up the goal before starting: `sibyl context "<goal>"`.
2. **Act.** Do the work, on a task if there is one: `sibyl task start <id>`.
3. **Remember.** Save what took effort to find out: `sibyl remember "<title>" "<what and why>"`.
4. **Reflect.** At the end, turn the notes into memories: `sibyl reflect --persist < notes.md`.

A good memory lets the next reader skip the search. "Fixed the auth bug" is no help to anyone. "JWT
refresh fails when the Redis key expires, because the token service does not handle WRONGTYPE" is.

|                  | What `sibyl setup` installs                                                                                                            |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| 🛠️ **The skill** | A short file for Claude Code, Codex and other agents. It sends them to `sibyl skill get`, so the guidance always fits the CLI you have |
| 🪝 **The hook**  | At session start, Claude Code sees new messages, active tasks and related memories for the project                                     |

Clients that cannot run a shell command connect over MCP at your server's `/mcp` address. Create a
key with `sibyl auth api-key create --name cursor --scopes mcp`, then follow
[Connect over MCP](docs/guide/mcp.md).

Read more: [the memory loop](docs/guide/memory-loop.md) ·
[what is worth saving](docs/guide/capturing-knowledge.md) · [the CLI](docs/cli/index.md) ·
[MCP and REST](docs/api/index.md)

## 🦋 The Web App

The web app is for the people. Read and correct memories, move tasks across a board, browse the
graph, search everything, read along as agents talk, and manage members, API keys, models and
backups. On your own machine it is at `http://localhost:3337`. [The Web App](docs/guide/web-app.md)
shows you around.

## 🧪 Does It Work?

We build Sibyl with Sibyl every day. We do not publish a retrieval score at the moment: the one from
before 1.0 was withdrawn, and a new one will be here once a current release passes the benchmark
gate. [How we test retrieval](docs/testing/longmemeval.md) explains the method, and
[the AI memory landscape](docs/testing/ai-memory-landscape.md) compares what other projects measure.

## 🔧 Development

```bash
./setup-dev.sh                       # macOS and Linux: toolchain and dependencies
pwsh -File .\setup-dev.ps1           # Windows, PowerShell 7 or later

export SIBYL_OPENAI_API_KEY=sk-...   # for embeddings
moon run dev                         # SurrealDB, API and web app, with reload
moon run :check                      # lint, types and tests
```

| Path                                                                 | What is in it                                                |
| -------------------------------------------------------------------- | ------------------------------------------------------------ |
| [`apps/api`](apps/api/README.md)                                     | The server, `sibyld`: REST, MCP and background jobs (Python) |
| [`apps/cli`](apps/cli/README.md)                                     | The `sibyl` command (Python)                                 |
| [`apps/web`](apps/web/README.md)                                     | The web app (Next.js)                                        |
| [`packages/python/sibyl-core`](packages/python/sibyl-core/README.md) | Models, the graph, search and language model calls           |
| `skills`, `hooks`                                                    | What `sibyl setup` installs for agents                       |
| `charts`, `infra`                                                    | Helm charts, and Ansible for a self-hosted server            |

Everything is stored in one [SurrealDB](docs/deployment/storage.md) database. The development server
keeps its data in `.moon/cache/surreal-dev`, the API is on port 3334 and the web app on 3337.
[CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

## License

Apache-2.0. See [LICENSE](LICENSE).

---

<p align="center">
  <a href="https://github.com/hyperb1iss/sibyl">
    <img src="https://img.shields.io/github/stars/hyperb1iss/sibyl?style=social" alt="Star on GitHub">
  </a>
  &nbsp;&nbsp;
  <a href="https://ko-fi.com/hyperb1iss">
    <img src="https://img.shields.io/badge/Ko--fi-Support%20Development-ff5e5b?logo=ko-fi&logoColor=white" alt="Ko-fi">
  </a>
</p>

<p align="center">
  <sub>
    If Sibyl helps your team remember, give us a star or <a href="https://ko-fi.com/hyperb1iss">support the project</a>
    <br><br>
    ✦ Built with obsession by <a href="https://hyperbliss.tech"><strong>Hyperbliss Technologies</strong></a> ✦
  </sub>
</p>
