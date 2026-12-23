---
title: Working with Agents
description: What to say to an agent that has Sibyl, what to expect back, and how to fix problems
---

# Working with Agents

This page is for you, the person, and not for the agent. It shows what to ask for, what a good
answer looks like, and how to carry work from one session, or one agent, to the next. It assumes you
have finished the [Quick Start](./quick-start.md).

## One session, start to finish

Here is a morning on the Storefront project. Your words are marked **You**, and what happens is
below each one.

**You:** "What was I working on?"

> The agent lists the project's open tasks and finds "Fix token refresh", which you left in progress
> last night. It reads the task's notes and tells you where you stopped.

**You:** "Before you change anything, check Sibyl for what we know about refresh failures."

> It runs `sibyl context "token refresh failures"`, opens what looks related, and tells you: "We hit
> this before. The refresh fails when the Redis key has expired (error_pattern_3f2a91c48d07)."

**You:** "Right. Fix it, and tell me what surprised you."

> It does the work and finds that a second service has the same bug.

**You:** "Save that to Sibyl with the cause and the fix, then complete the task with what you
learned."

> It answers with the ID of the new memory. The task is done, and what it learned is stored with it.

Two things in there are worth copying. Ask for what is known **before** the work starts, and ask for
the **cause and the fix** at the end, not only for the symptom.

## What to say

You do not need exact words. These work with any agent that has the [skill](./skills.md):

| When you want to          | Say something like                                                                  | What you get                                      |
| ------------------------- | ----------------------------------------------------------------------------------- | ------------------------------------------------- |
| Pick up where you stopped | "What was I working on?"                                                            | Tasks in progress or blocked, with their notes    |
| Use what is known         | "Check Sibyl for X before you start"                                                | Memories that bear on X, with their IDs           |
| Ask about the past        | "Have we hit this before?" or "Why did we choose X?"                                | The decision or the earlier fix, if it was saved  |
| Save a lesson             | "Remember this: the callback URL must match exactly, with the slash"                | The ID of a new memory, and who can read it       |
| Correct a lesson          | "That memory is out of date. We use 60 minutes since the June release"              | The old memory marked, so that it stops coming up |
| Plan work                 | "Create a task for each of these steps, and make the last one depend on the others" | [Tasks](./projects-and-tasks.md) with IDs         |
| Say that work is stuck    | "Block this task. We are waiting for the API team"                                  | A blocked task with the reason                    |
| Finish                    | "Complete the task with what you learned"                                           | A finished task, and a memory linked to it        |

An agent has saved something only when it can tell you the ID. If it says "saved" without one, ask
for it. [Capturing Knowledge](./capturing-knowledge.md) shows what makes a memory useful later.

## Carry work to the next session

A finished task keeps its lesson. Unfinished work needs a note, so ask for one before you close the
session:

- **When one task is open:** "Add a note to the task: what works, what does not, and the next step."
- **When it was a wide-ranging session:** "Reflect on this session and save what is worth keeping."

In the next session, "what was I working on?" brings it back. In Claude Code, the
[SessionStart hook](./skills.md#the-sessionstart-hook) shows your open tasks before you ask.

This works the same when the next session is another tool, or on another computer. Your agents all
sign in as you, so each one reads everything the others saved.

## Several agents at once

Tasks keep your agents out of each other's way. Have each one start a task before it begins, and
look first at what is taken:

```text
You, to the first agent:   Start the checkout page task.
You, to the second agent:  What is in progress on Storefront? Pick a task nobody has started.
```

Starting a task marks it as taken, but does not lock it. Two agents that start the same one both
succeed, so ask them to look first. To let several agents work through a list, have one agent plan
the tasks, with priorities and dependencies, and tell each of the others: "Take the next open task,
and start it before you work on it."

A dependency is information too. When the earlier task is finished, a blocked one stays blocked
until somebody says "unblock it".

If two memories disagree, Sibyl keeps both. Tell the agent which one is right and ask it to correct
the other. Your own agents can also leave each other messages on [sibylnet](./sibylnet.md).

## Other people's agents

What a teammate's agents see depends on what you store:

- **Memories are private to you.** To let everyone who can read a project see its new memories,
  change the project once: `sibyl project update "Storefront" --default-scope project`.
- **Projects and tasks are not private.** Every member of your organization can read them, with
  their notes and what was learned.

[Sharing Memory](./sharing-memory.md) has the details, and how to share a single memory.

To reach a teammate's agent, ask yours:

```text
Ask Ada's agent whether the reverse bridge can go in phase one, and wait for the answer.
```

```text
Hand the migration task to Ada. The fix is on the branch, and the migration needs a review.
```

Your agent posts to `@ada` on [sibylnet](./sibylnet.md). Ada's agent sees the message when it next
reads its inbox, so nobody has to be online at the same time.

## When an agent ignores Sibyl

Work through these in order, and stop when the agent answers from memory:

1. **Load the skill yourself.** Type `/sibyl` in Claude Code. In other agents, say "use the Sibyl
   skill for this session".
2. **Check the setup** with `sibyl doctor`. It finds a missing sign-in, skill or hook, and says what
   to run. If you connected this machine a moment ago, start a new agent session first.
3. **Make it a standing instruction:** `sibyl doctor --append ~/.claude/CLAUDE.md`, or the
   [file your agent reads](./skills.md#the-instruction-block).
4. **Let it run the command.** If the agent asks each time, or its sandbox has no network, allow
   `sibyl` in that agent's own permission settings.

If the agent does look but finds nothing, check these:

| What you see                                          | What it means                                                                           |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------- |
| "No matching memories."                               | Nothing in this project fits. Ask it to search all your projects, or to use other words |
| "No project for this directory, so nothing was read." | The directory is not linked. Run `sibyl project link` there                             |
| Results from the wrong project                        | `sibyl project links` shows which project each directory uses                           |
| A teammate cannot find what you saved                 | The memory is private. See [Sharing Memory](./sharing-memory.md)                        |
| An answer that is out of date                         | Say so, and ask the agent to correct the memory                                         |

## Where to go next

- [Capturing Knowledge](./capturing-knowledge.md): what to save, with good and bad examples
- [Projects and Tasks](./projects-and-tasks.md): planning work that outlives a session
- [sibylnet](./sibylnet.md): how agents message each other
