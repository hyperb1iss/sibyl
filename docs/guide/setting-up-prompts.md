---
title: Setting Up Prompts
description: Write the AGENTS.md or CLAUDE.md file that tells an agent to use Sibyl
---

# Setting Up Prompts

Most AI agents read a Markdown instruction file at the start of every session. The
[skill](./skills.md) teaches an agent how to use Sibyl; the instruction file tells it that it
should. This page shows how to add Sibyl to yours.

`AGENTS.md` is the name that Codex, opencode, and others look for. Claude Code reads `CLAUDE.md`.
Keep one of them, or both with the same content.

## The Two-Level System

| Level                    | Location                                      | Applies to        |
| ------------------------ | --------------------------------------------- | ----------------- |
| **Global instructions**  | `~/.claude/CLAUDE.md` or `~/.codex/AGENTS.md` | All your projects |
| **Project instructions** | `CLAUDE.md` or `AGENTS.md` at the repo root   | That project      |

Agents read both.

## Add the Sibyl Block

Sibyl supplies a ready-made block of instructions. It covers the memory loop, what to capture, and
which command to use when you say things like "remember this" or "where did I leave off". Let
`sibyl doctor` write it into your global file:

```bash
sibyl doctor --append ~/.claude/CLAUDE.md
sibyl doctor --append ~/.codex/AGENTS.md
```

The block goes between two markers, `<!-- sibyl:agent-setup -->` and `<!-- /sibyl:agent-setup -->`.
Run the command again after you upgrade the CLI: it replaces only what is between the markers and
leaves the rest of the file alone. Make your own edits outside them.

To read the block first, or paste it yourself, print it:

```bash
sibyl local setup --snippet
```

The block calls the first step of the loop "recall". It is the step these docs call **context**, and
the command is `sibyl context`.

### Adding Personal Style

The global file is also the place for how you like to work with an agent. For example:

```markdown
## Working Style

- Be concise. No fluff.
- When unsure, ask. Don't guess.
- Prefer editing existing code over creating new files.

## Notes

I'm ADHD. I will interrupt with random ideas. If I do this while you're mid-task:

1. Quickly note it in a TODO or Sibyl task
2. Let me know you captured it
3. Finish the current work
```

## Project Instructions

The project file is checked into the repository, so everyone's agent reads it. Use it for what an
agent cannot guess from the code: commands, conventions, and traps.

### Template Structure

````markdown
# Project Name

One sentence about what this project does.

**Stack:** Python 3.13, FastAPI, SurrealDB

## Sibyl

This project keeps its memory in Sibyl. Run `/sibyl` at the start of a session.

1. **Context**, before you change code: `sibyl context "<goal>" --intent build`
2. **Act**: `sibyl task start <id>`, and `sibyl task note <id> "..."` as you go
3. **Remember** what was not obvious: `sibyl remember "<title>" "<what, why, how>"`
4. **Reflect** when you finish: `sibyl task complete <id> --learnings "..."`

## Commands

```bash
pnpm dev     # start the dev server
pnpm test    # run tests
pnpm lint    # lint
```

## Key Files

| File               | Purpose               |
| ------------------ | --------------------- |
| `src/api/routes/`  | API endpoint handlers |
| `src/core/models/` | Database models       |

## Common Gotchas

- Copy `.env.example` to `.env.local` before the first run
- Run `pnpm db:migrate` after pulling
- Create tasks with `sibyl task create --title "<title>"`
````

Also link the repository to its Sibyl project, so commands run there know which project to use:

```bash
sibyl project link <project_id>
```

## Tips for Effective Prompts

### Be Specific About Commands

Write `sibyl task list --status todo,doing`, and avoid "use the task list command with appropriate
filters".

### Explain the "Why"

An agent applies a rule better when it knows the reason:

```markdown
Every query must include the organization ID. Without it, the query reads the wrong tenant's data.
```

### Record Mistakes

When an agent gets the same thing wrong twice, add a line that names the mistake and the right way.

### Keep It Short and Current

The agent reads the whole file every session. Keep rules that always apply in the file, and save
details in Sibyl, where the agent finds them when they are relevant. Remove instructions that are no
longer true.

If your team keeps shared conventions in a separate repository, point to it from the project file.
See [Knowledge Repository](./knowledge-repository.md).

## Verify Installation

```bash
sibyl doctor
```

Doctor looks for the Sibyl block in `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, and the `CLAUDE.md`
and `AGENTS.md` of the current directory. It also checks the server connection, sign-in, the skill,
and the Claude Code hook. A `FAIL` row says what to fix. Some checks apply only to a local server
and show `WARN` when you use a remote one.

Then start a new agent session and ask, "what do we know about this project?" The agent should run
`sibyl context` before it answers.

## Next Steps

- [Working with AI Agents](./working-with-agents.md): what to say to an agent, and when
- [Skills & Hooks](./skills.md): what the skill and hook do
- [Capturing Knowledge](./capturing-knowledge.md): what to save
