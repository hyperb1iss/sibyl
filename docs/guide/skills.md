---
title: Skill, Hook and Instructions
description: What teaches your agents to use Sibyl, and how to check it, change it and remove it
---

# Skill, Hook and Instructions

Three small pieces of text make a coding agent use Sibyl without being asked each time. This page
shows what each one does on your machine, how to check that it works, and how to change or remove
it.

| Piece                                       | What it does                                                | Works in                                                    | Who installs it       |
| ------------------------------------------- | ----------------------------------------------------------- | ----------------------------------------------------------- | --------------------- |
| [Skill](#the-skill)                         | Teaches the agent the `sibyl` commands when it needs them   | Claude Code, Codex, and agents that read `~/.agents/skills` | `sibyl setup`         |
| [SessionStart hook](#the-sessionstart-hook) | Shows the agent your current work when a session starts     | Claude Code                                                 | `sibyl setup`         |
| [Instruction block](#the-instruction-block) | Tells the agent, in every session, that it should use Sibyl | Any agent that reads `CLAUDE.md` or `AGENTS.md`             | You, with one command |

These are for agents that can run commands. An agent that only has the MCP tools gets
[a skill of its own](./mcp.md#skill) from the server.

To check all three:

```bash
sibyl doctor
```

The rows `skill-stub`, `session-hook` and `agent-prompt` belong to them, and a row that does not
pass says what to run. Then start a new agent session in a
[linked directory](../cli/projects.md#link-a-directory) and ask "what do we know about this
project?". The agent should run `sibyl context` before it answers.

## The skill

A skill is a file called `SKILL.md` that an agent loads when its description fits the work. In
Claude Code you can also load it yourself, by typing `/sibyl`.

Sibyl's skill is short. It sends the agent to guidance that is built into the `sibyl` command, so
the guidance always matches the version you have. The guidance comes in four packs:

| Pack        | What it covers                                                    |
| ----------- | ----------------------------------------------------------------- |
| `contract`  | Everything a normal session needs. The agent loads this one first |
| `core`      | Who sees a memory, corrections, tasks, and what failures mean     |
| `net`       | Messages, handoffs and waiting on other people's agents           |
| `migration` | Moving memories between Sibyl servers                             |

To read what your agent reads, print a pack:

```bash
sibyl skill get contract
```

`sibyl setup` writes the same skill to three places: `~/.claude/skills/sibyl`,
`~/.codex/skills/sibyl` and `~/.agents/skills/sibyl`. To install only the skill, without connecting
to a server, run `sibyl skill install`.

## The SessionStart hook

A hook is a program that Claude Code runs at a fixed moment. Sibyl's runs when a session starts or
resumes, and the agent sees what it prints:

```console
📬 3 new in @ada since yesterday · sibyl net read @me · https://sibyl.example.com/net?channel=%40ada
Project: Storefront
[doing] Fix token refresh (task_7b21e0c94d5a)
→ Refresh fails when the Redis key expires (error_pattern_3f2a91c48d07)
Remember: Continue Fix token refresh and capture anything non-obvious with `sibyl remember`.
Cite material memory with 'sibyl cite <ids>' or --cited on reflect/complete.
```

From top to bottom:

- new messages in your [sibylnet](./sibylnet.md) inbox, if there are any
- the project this directory is linked to
- up to three of its tasks that are in progress or blocked
- up to two memories related to those tasks
- what to save next, and how to say which memories helped

Tasks and memories need a linked project. To see where they come from, run `sibyl session bundle` in
the directory.

The hook needs `python3` on your `PATH` and takes at most a few seconds. If it cannot reach the
server, it tells the agent to work without Sibyl for that session. If you chose to keep your agents'
own memories in sync, it also starts [that import](../cli/ingest.md) in the background.

## The instruction block

Most agents read an instruction file at the start of every session: `CLAUDE.md` for Claude Code,
`AGENTS.md` for Codex, OpenCode and others. A skill is loaded only when it seems relevant, so a few
lines here make the habit reliable. Sibyl writes them for you:

```bash
sibyl doctor --append ~/.claude/CLAUDE.md    # Claude Code, in all your projects
sibyl doctor --append ~/.codex/AGENTS.md     # Codex, in all your projects
```

The block covers the [memory loop](./memory-loop.md), and which command fits when you say things
like "remember this" or "where did I leave off". What it calls "recall" is the step these pages call
context.

The block sits between two markers, `<!-- sibyl:agent-setup -->` and `<!-- /sibyl:agent-setup -->`.
Run the command again after an update: it replaces only what is between them.

### Instructions for a project

The instruction file at the root of a repository reaches everyone who works there. Use it for what
an agent cannot guess from the code: commands, conventions and traps. A few lines about Sibyl are
enough:

```markdown
## Sibyl

This project keeps its decisions and tasks in Sibyl, in the project "Storefront".

- Before you change code: `sibyl context "<goal>" --intent build`
- When you take a task: `sibyl task start <id>`
- When something took effort to find out: `sibyl remember "<title>" "<what, why, how>"`
- When you finish: `sibyl task complete <id> --learnings "..."`
```

Three habits keep such a file useful:

- **Write exact commands.** `sibyl task list --status todo,doing` works better than "check the open
  tasks".
- **Give the reason for a rule.** An agent applies "include the organization ID, or the query reads
  another customer's data" better than the rule alone.
- **Keep it short.** The agent reads all of it, every session. Put rules that always apply in the
  file, and details in Sibyl. When an agent gets the same thing wrong twice, add a line.

## Change or remove them

`sibyl update` keeps an installed skill and hook current, and replaces what you changed in them. Put
your own guidance in the instruction file, outside the markers. `sibyl setup --no-hooks` connects a
machine without the hook.

To remove them:

1. **Hook:** in `~/.claude/settings.json`, delete the two `SessionStart` entries that run
   `~/.claude/hooks/sibyl/session-start.py`. Then delete the folder `~/.claude/hooks/sibyl`.
2. **Skill:** delete the three `skills/sibyl` folders listed [above](#the-skill).
3. **Instruction block:** delete the two markers and everything between them.

A later `sibyl setup` installs the skill and the hook again.

## Write your own skill

Sibyl has no plugin system of its own. A skill you write for your agent can call the `sibyl`
command, though, which is a good way to turn a routine of your team into one word. For Claude Code,
save this as `.claude/skills/review-with-sibyl/SKILL.md` in a repository, or under
`~/.claude/skills/` for yourself:

```markdown
---
name: review-with-sibyl
description: Review a code change against past decisions and team rules stored in Sibyl
allowed-tools: Bash(sibyl:*)
---

1. Before you read the code, run `sibyl context "<what the change does>" --intent review` and
   `sibyl entity list --type rule`.
2. Compare the change with what you found. Quote the ID of each memory you rely on.
3. Save what the next reviewer should know: `sibyl remember "<finding>" "<what, why, how>"`.
```

Run `/reload-skills`, then type `/review-with-sibyl`. `allowed-tools` lets the agent run those
commands without asking you; it does not block others. The
[Claude Code documentation](https://code.claude.com/docs/en/skills) describes every field.

## If something is wrong

| What `sibyl doctor` prints                                   | What to do                                                                   |
| ------------------------------------------------------------ | ---------------------------------------------------------------------------- |
| "Sibyl skill stub is not installed in any assistant root."   | `sibyl skill install`                                                        |
| "Installed skill stub is out of date."                       | `sibyl skill install --force`. This also replaces a folder that is a symlink |
| "SessionStart hook is not registered in Claude settings."    | `sibyl setup`                                                                |
| "Legacy UserPromptSubmit hook still present."                | `sibyl setup`                                                                |
| "Found ... but it does not include the recommended bridges." | `sibyl doctor --append` with that file                                       |
| "No CLAUDE.md or AGENTS.md found in the standard locations." | The same, with the file your agent reads                                     |

If all rows pass and the agent still works without Sibyl, see
[When an Agent Ignores Sibyl](./working-with-agents.md#when-an-agent-ignores-sibyl).
