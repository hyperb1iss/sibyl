---
title: A Team Knowledge Repository
description: Keep your team's guidance in Git, and let every agent find it through Sibyl
---

# A Team Knowledge Repository

A knowledge repository is an ordinary Git repository with your team's shared guidance: conventions,
tool choices, templates and lessons learned. This page shows how to set one up and bring it into
Sibyl, so that an agent in any project finds the right part.

You do not need one to use Sibyl. It helps when several projects follow the same rules, or when
guidance should go through code review.

## 1. Set Up the Repository

A small structure is enough to start:

```
knowledge/
├── README.md               # What this is, and who maintains it
├── AGENTS.md               # Short instructions for AI agents
├── docs/
│   ├── tooling.md          # Which tools to use, and why
│   ├── architecture.md     # Patterns that work for you
│   ├── debugging.md        # Problems you have solved before
│   └── testing.md
├── templates/              # Starter configuration files
└── skills/                 # Agent skills to share between projects
```

Give each subject its own file. A short document about one thing is easier to find than a long one
about everything.

Coding agents read `AGENTS.md` first, so keep it to what they need every time:

```markdown
# Agent Instructions

This repository holds our team's guidance. Read the relevant file before you set up a project or
change its tooling.

| Need           | Look in                |
| -------------- | ---------------------- |
| Tool choices   | `docs/tooling.md`      |
| Architecture   | `docs/architecture.md` |
| Starter config | `templates/`           |

Adapt templates to the project. Do not copy them unchanged.
```

Write down the reason with every rule. "Use uv for Python" leaves an agent stuck when a tool only
supports pip. This does not:

```markdown
Use uv for Python packages.

We had three ways to install dependencies, and builds differed between machines. uv gives us one
lockfile and one command. If a tool only supports pip, say so in the pull request.
```

## 2. Bring It Into Sibyl

There are three ways. Most teams start with the first.

| Method                                                        | Who can read it              | Good for                              |
| ------------------------------------------------------------- | ---------------------------- | ------------------------------------- |
| [Remember the important rules](#remember-the-important-rules) | Whoever you save it for      | The few rules agents must not miss    |
| [Import documents](#import-documents)                         | Everyone in the organization | Longer documents, in one project      |
| [Read a folder on the server](#read-a-folder-on-the-server)   | Everyone in the organization | A whole repository on your own server |

### Remember the Important Rules

```bash
sibyl remember "Use uv for Python packages" \
  "We had three ways to install dependencies, and builds differed between machines. uv gives us
one lockfile and one command." \
  --kind rule --scope team --scope-key <key>
```

A rule saved for a team comes back in every project its members work in. `sibyl team list` shows the
key. For one project only, use `--scope project`. See [Who Can Read It](./sharing-memory.md).

### Import Documents

Send the text of a file to the project this directory is linked to:

```bash
sibyl docs add - --title "Architecture guidance" \
  --collection "Team Guidance" < docs/architecture.md
```

`sibyl context` finds it when somebody works in that project, or asks with `--all`.

### Read a Folder on the Server

If you run the server yourself, it can read a copy of the whole repository from its own disk. Put
the copy in the server's import folder and add it as a [local folder](./sources.md#local-folders).
Each `.md` and `.template` file becomes a `guide`.

::: warning Changed files are not picked up

Syncing the folder again adds new files and skips files it already has, even if they changed. To
replace one, delete the source **and** its `guide` entities, then add the folder again. Deleting the
source alone leaves the old guides in place.

:::

## 3. Check What Agents Find

```bash
sibyl context "set up a new Python service"
sibyl entity list --type rule
sibyl entity list --type guide
```

Agents that follow the [memory loop](./memory-loop.md) look this up when they start work. You can
also say so in a project's `CLAUDE.md` or `AGENTS.md`:

```markdown
## Guidance

This project follows our team guidance. Run `sibyl context "<what you are doing>"` before you start.
The source documents are in the `knowledge` repository.
```

To install the repository's own skills for Claude Code on your machine, copy them:

```bash
mkdir -p ~/.claude/skills
cp -R skills/* ~/.claude/skills/
```

## Keep It Current

- **Change both together.** Sibyl does not watch the repository. When a rule changes, save the new
  one and [mark the old one as replaced](./capturing-knowledge.md#replace-do-not-repeat).
- **Move lessons in both directions.** When a memory turns out to matter to every project, add it to
  the repository too.
- **Look through it now and then.** List the rules with `sibyl entity list --type rule`, and replace
  what is out of date.
