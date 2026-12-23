---
title: Knowledge Repository
description: Maintaining team patterns and feeding them to your knowledge graph
---

# Knowledge Repository

A knowledge repository is an ordinary Git repository where your team keeps its shared guidance:
conventions, tool choices, templates, and lessons learned. This page shows how to set one up and
bring its contents into Sibyl, so that agents working in any project can recall them.

You do not need one to use Sibyl. It helps when several projects follow the same rules, or when you
want guidance to go through code review.

## Setting Up the Repository

A small structure is enough to start:

```
knowledge/
├── README.md               # What this is and who maintains it
├── AGENTS.md               # Short instructions for AI agents
├── docs/
│   ├── tooling.md          # Which tools to use, and why
│   ├── architecture.md     # Patterns that work for you
│   ├── debugging.md        # Problems you have solved before
│   └── testing.md
├── templates/              # Starter configuration files
└── skills/                 # Agent skills to share between projects
```

Give each topic its own file. Sibyl searches short, focused documents better than one long one.

### Write an AGENTS.md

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

### Write Down the Reason

A rule with its reason still helps when the situation changes. Compare:

```markdown
Use uv for Python.
```

```markdown
Use uv for Python packages.

We had three ways to install dependencies, and builds differed between machines. uv gives us one
lockfile and one command. If a tool only supports pip, say so in the pull request.
```

## Bringing It Into Sibyl

There are three ways. Most teams start with the first.

| Method                       | Who can recall it                 | Good for                              |
| ---------------------------- | --------------------------------- | ------------------------------------- |
| Remember the important rules | Whoever the scope allows          | The few rules agents must not miss    |
| Import documents             | People with access to one project | Longer documents                      |
| Read a folder on the server  | Everyone in the organization      | A whole repository on your own server |

### Remember the Important Rules

```bash
sibyl remember "Use uv for Python packages" \
  "We had three ways to install dependencies, and builds differed between machines. uv gives us
   one lockfile and one command." \
  --kind rule \
  --scope project
```

To share a rule across all of a team's projects, use `--scope team` with the team's ID. See
[Sharing Memory](../users/sharing-memory.md).

### Import Documents

`sibyl docs add -` sends a file's text to any Sibyl server and stores it in a project:

```bash
sibyl docs add - --title "Architecture guidance" \
  --collection "Team Guidance" < docs/architecture.md
```

### Read a Folder on the Server

If you run the server yourself, it can read a checked-out copy of the repository:

1. Put the copy inside the server's import folder, which `SIBYL_SOURCE_IMPORT_DIR` sets.
2. In the web UI, open **sources**, click **add a source**, and choose **a folder**.
3. Enter the folder's path on the server, and click **read it**.

Sibyl stores each `.md` and `.template` file as a document, and creates a `guide` entity for it that
`sibyl context` can find.

::: warning Changed files are not picked up

Syncing the folder again adds new files and skips files it already has, even if they changed. To
replace one, delete the source and its `guide` entities, then add the folder again. Deleting the
source alone leaves the old guides in place.

:::

## Using the Guidance

Agents that follow the [memory loop](./memory-loop.md) recall it when they start work. You can check
what they would find:

```bash
sibyl context "set up a new Python service"
sibyl entity list --type guide
sibyl entity list --type rule
```

You can also point a project at the repository from its `CLAUDE.md` or `AGENTS.md`:

```markdown
## Guidance

This project follows our team guidance. Run `sibyl context "<what you are doing>"` before you start.
The source documents are in the `knowledge` repository.
```

### Share Skills

To install the repository's skills for Claude Code on your machine:

```bash
mkdir -p ~/.claude/skills
cp -R skills/* ~/.claude/skills/
```

## Keeping It Current

- **Update the repository and Sibyl together.** Sibyl does not watch the repository. When a rule
  changes, save the new one and mark the old one as replaced:

  ```bash
  sibyl remember "Use uv 0.9 or later" "Older versions ignore our lockfile settings." \
    --kind rule --related-to supersedes:rule_abc123
  ```

- **Move lessons in both directions.** When a memory turns out to matter to every project, add it to
  the repository too.
- **Review it.** List what is stored with `sibyl entity list --type rule`, and replace what is out
  of date.

## Next Steps

- [Capturing Knowledge](./capturing-knowledge.md): what makes a memory useful
- [The Memory Loop](./memory-loop.md): how agents recall it
- [External Sources](./sources.md): crawling and importing in detail
- [Skills & Hooks](./skills.md): what Sibyl adds to your agent
