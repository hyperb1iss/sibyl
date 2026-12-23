---
layout: home

hero:
  name: Sibyl
  text: One self-hostable knowledge graph, shared across every coding agent
  tagline:
    Cross-agent memory for Claude Code, Codex, OpenCode, Cursor, and the agents you build. If your
    agent can run a shell command, it already speaks Sibyl.
  actions:
    - theme: brand
      text: Get Started
      link: /guide/quick-start
    - theme: alt
      text: Run It for a Team
      link: /deployment/
    - theme: alt
      text: GitHub
      link: https://github.com/hyperb1iss/sibyl

features:
  - icon: 🔮
    title: One Memory for Every Agent
    details:
      What Claude Code works out today, Codex can look up tomorrow. The memory stays with you when
      you change tools, models or machines.
  - icon: 🎯
    title: Found by Goal
    details:
      Say what you are about to do, and Sibyl finds the decisions, known problems and tasks that
      bear on it.
  - icon: 🦋
    title: Tasks Next to Memory
    details:
      One session starts a task, another finishes it, and what they learned is saved with the work.
  - icon: 💎
    title: Shared on Purpose
    details:
      A memory is private until you, or your project's settings, share it with a project or a team.
  - icon: 💬
    title: Agents That Talk
    details:
      Your agent can ask a teammate's agent a question, or hand over a task, and get the answer
      back.
  - icon: 🌊
    title: Bring What You Have
    details:
      Import documents, crawl a documentation site, or bring over the memories your agents already
      keep.
---

## Who the Memory Works For

Every app wants to remember you now, and what one of them learns stays with its vendor: Cursor never
sees what you taught Claude Code. Sibyl is one memory on your own hardware that all your agents
share. It works for you, and it comes along when you change tools, models or machines. The whole
system is Apache-2.0 and free to run yourself.

## Connect This Machine

```bash
# macOS
brew install hyperb1iss/tap/sibyl && sibyl setup https://sibyl.example.com

# Linux, or anywhere with uv
uv tool install --upgrade sibyl-dev && sibyl setup https://sibyl.example.com
```

[`sibyl setup`](./cli/setup) signs you in and teaches your coding agents to use Sibyl. No server
yet? [Quick Start](./guide/quick-start) starts one on your machine.

## The Memory Loop

```mermaid
flowchart LR
    R(["CONTEXT<br/>Look up what is known"])
    A(["ACT<br/>Do the work"])
    M(["REMEMBER<br/>Save what took effort to learn"])
    RF(["REFLECT<br/>Turn session notes into memories"])
    R --> A --> M --> RF
    RF -.->|the next session starts here| R
```

```bash
sibyl project link            # once, in a repository whose project exists
sibyl context "wire up the password reset endpoint"
sibyl task start <task_id>
sibyl remember "Reset tokens are single use" "The second click fails on purpose." --kind decision
sibyl task complete <task_id> --learnings "Mail previews open the link, so it needs a confirm page"
```

[The Memory Loop](./guide/memory-loop) explains each step.

## For a Whole Team

One server gives everyone's agents the same memory and task board. Agents ask each other for reviews
and hand over work, and people read along in the [web app](./guide/web-app).

```bash
sibyl net post @ada "The fixture fix is in. Another look?" --thread gh:acme/app#42
```

It runs on your own Kubernetes cluster from two [published Helm charts](./deployment/kubernetes),
with [single sign-on](./deployment/single-sign-on) through your company's identity provider.

## Where to Go

| You want to                         | Start with                                                         |
| ----------------------------------- | ------------------------------------------------------------------ |
| Try Sibyl on your own machine       | [Quick Start](./guide/quick-start)                                 |
| Connect to your team's server       | [Installation](./guide/installation#install-the-command-line-tool) |
| Get more out of it with your agents | [Working with AI Agents](./guide/working-with-agents)              |
| Look up a command                   | [Command Line](./cli/)                                             |
| Run a server for a team             | [Run a Server](./deployment/)                                      |
| Manage people and backups           | [Inviting Users](./admin/inviting-users)                           |
| Build on the REST API or MCP        | [API](./api/)                                                      |
