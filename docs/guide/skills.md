---
title: Skills & Hooks
description:
  The skill that teaches agents to use Sibyl, and the hook that loads context at session start
---

# Skills & Hooks

Sibyl adds two things to an AI agent. The **skill** teaches it how to use the `sibyl` CLI. The
**hook** shows it the project's current work when a session starts. [`sibyl setup`](../cli/setup.md)
installs both.

|              | Skill                                                             | Hook                                              |
| ------------ | ----------------------------------------------------------------- | ------------------------------------------------- |
| **Runs**     | When you type `/sibyl`, or when the agent decides it is relevant  | When a session starts or resumes                  |
| **Provides** | Instructions for using Sibyl                                      | The linked project, active tasks, recent memories |
| **Works in** | Claude Code, Codex, and other agents that read `~/.agents/skills` | Claude Code                                       |

## The Sibyl Skill

A skill is a Markdown file, `SKILL.md`, that an agent loads when it needs the instructions inside.
In a client that supports skills, load Sibyl's with:

```
/sibyl
```

### Skill packs live in the CLI

The installed `SKILL.md` is short. It tells the agent to ask the CLI for the full guidance, which is
split into **packs** built into the `sibyl` command:

| Pack        | What it covers                                                     |
| ----------- | ------------------------------------------------------------------ |
| `contract`  | The rules and commands an agent loads at the start of a session    |
| `core`      | Every command an agent needs, with corrections and troubleshooting |
| `net`       | Messages, reviews and tasks between people's agents                |
| `migration` | Moving a project's memory to a team server, or merging two servers |

```bash
sibyl skill list           # the packs this CLI version has
sibyl skill get contract   # print one of them
```

Because the packs ship inside the CLI, upgrading the CLI also upgrades the guidance.

### Installing the skill

`sibyl setup <url>` installs the skill while it connects a machine. To install only the skill:

```bash
sibyl skill install
```

It writes the same file to each place an agent looks for skills:

```
~/.claude/skills/sibyl/SKILL.md     # Claude Code
~/.codex/skills/sibyl/SKILL.md      # Codex
~/.agents/skills/sibyl/SKILL.md     # other agents
```

If one of those `sibyl` folders is a symlink, the command leaves it alone, unless you pass
`--force`. An ordinary folder is replaced, with any files you added to it.

## The SessionStart Hook

A hook is a command that Claude Code runs at a fixed moment. Sibyl's runs when a session starts or
resumes, and adds a few lines to what the agent sees:

- new messages in your [sibylnet](./sibylnet.md) inbox, if there are any
- the project linked to the current directory
- up to three of that project's tasks that are `doing` or `blocked`
- up to two related memories, with their IDs
- a reminder to save what the session learns

With no linked project, and no default project in your context, it lists no tasks or memories. Link
one with `sibyl project link <project_id>`. To see what the hook reads, run `sibyl session bundle`.

If the server cannot be reached, the hook prints one line that tells the agent to work without Sibyl
for this session. If you chose to keep agent memories in sync during `sibyl setup`, the hook also
starts that import in the background.

The hook runs only at session start. During the session, the agent asks for context itself with
`sibyl context`.

### Installing Hooks

`sibyl setup` registers the hook when Claude Code is on the machine; `--no-hooks` skips it. It
replaces only Sibyl's own hooks and keeps every other one. If `~/.claude/settings.json` already has
hooks, setup saves a timestamped backup of the file first.

From a Sibyl checkout, `moon run hooks:install` installs the repository's version instead.

### Uninstalling Hooks

1. Remove the `SessionStart` entries that run `~/.claude/hooks/sibyl/session-start.py` from
   `~/.claude/settings.json`.
2. Delete the `~/.claude/hooks/sibyl` directory.

From a checkout, `moon run hooks:uninstall` does only the second step.

## Creating Custom Skills

You can write a skill of your own for a workflow your team repeats. Create a directory named after
the skill, with a `SKILL.md` inside. For Claude Code, put it in `~/.claude/skills/` for yourself or
in a repository's `.claude/skills/` for everyone who works there.

### Skill File Format

This example reviews code against what Sibyl already knows:

````markdown
---
name: review-with-sibyl
description: Review a code change against past decisions and team rules stored in Sibyl
allowed-tools: Bash(sibyl:*)
---

# Review With Sibyl

## Before reading the code

```bash
sibyl context "<what the change does>" --intent review
sibyl entity list --type rule
```

## While reviewing

Compare the change with the rules and past decisions you found. Quote the ID of any memory you rely
on.

## Afterwards

Save anything the next reviewer should know:

```bash
sibyl remember "<finding>" "<what, why, and how to avoid it>"
```
````

| Field           | Description                                                                               |
| --------------- | ----------------------------------------------------------------------------------------- |
| `name`          | The name you type after `/`                                                               |
| `description`   | What the skill does and when to use it. The agent reads this to decide whether to load it |
| `allowed-tools` | Tools the agent may use without asking you while the skill is active                      |

`allowed-tools` grants permission in advance. It does not block other tools. To block a tool, use a
deny rule in Claude Code's permission settings. See the
[Claude Code skills documentation](https://code.claude.com/docs/en/skills) for every field.

### Skill Content Guidelines

- **Give exact commands.** `sibyl task list --status todo,doing` works better than "list the tasks".
- **Show a real example** of a command and what its output means.
- **List common mistakes** next to the right version.
- **Say what to do when a step fails.**

## Debugging Skills

### Skill Not Found

1. Check that the file is at `<skills directory>/<skill name>/SKILL.md`
2. Check that the front matter is valid YAML between two `---` lines
3. In Claude Code, run `/reload-skills`; in other clients, start a new session

For Sibyl's own skill, `sibyl doctor` reports whether it is installed and current.

### Agent Ignoring Skill Guidance

1. Load it yourself with `/skill-name` to rule out the agent never choosing it
2. Rewrite the description so it names the situations where the skill applies
3. Turn general advice into numbered steps with exact commands

## Next Steps

- [Setting Up Prompts](./setting-up-prompts.md): the instruction file agents read every session
- [The Memory Loop](./memory-loop.md): the cycle the skill teaches
- [Agents & MCP](./claude-code.md): for clients without a shell
