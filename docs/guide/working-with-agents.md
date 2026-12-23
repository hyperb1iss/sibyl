---
title: Working with AI Agents
description: The human guide to collaborating with AI agents through Sibyl
---

# Working with AI Agents

This guide is for **you**, the person working with an AI agent. It shows what to set up once, what
to say during a session, and how to carry work from one session to the next.

Agents forget each session when it ends. With Sibyl, an agent can look up what earlier sessions
learned and decided, and save what this one finds. Your part is to ask for both.

## Setting Up Your Environment

1. **Connect the machine.** [`sibyl setup`](../cli/setup.md) signs in, installs the
   [skill](./skills.md) that teaches agents the CLI, and adds the Claude Code hook that shows a
   project's active tasks at session start:

   ```bash
   sibyl setup https://sibyl.example.com
   ```

   You can also give your agent the sentence under **connect an agent** on the web app's home page,
   and it does this step.

2. **Tell your agents to use Sibyl.** Add Sibyl's block to your global instruction file:

   ```bash
   sibyl doctor --append ~/.claude/CLAUDE.md
   ```

   [Setting Up Prompts](./setting-up-prompts.md) covers other agents and a template for project
   files.

3. **Link each repository to a project.** Commands and hooks then know which project you mean:

   ```bash
   sibyl project link <project_id>
   ```

If your client cannot run shell commands, connect it over MCP instead. See
[MCP Setup](../users/mcp-setup.md).

## The Memory Loop

Every session follows the same cycle: **context, act, remember, reflect.** Load what is known, do
the work, save what you learned, and turn the session's notes into memories. See
[The Memory Loop](./memory-loop.md) for each step.

## Talking to Your Agent

### Starting a Session

```
/sibyl
```

This loads the skill. In a client without skills, say "use Sibyl for this session".

### Prompting for Research

Before you build something, ask what is already known:

```
"Search sibyl for authentication patterns before we implement"

"Check if we've dealt with Redis connection issues before"
```

### Prompting for Task Work

```
"Create a task for implementing user authentication"

"Start the OAuth task"

"Update the task with notes about the redirect issue we found"

"Complete the task with learnings about state parameter security"
```

### Prompting for Knowledge Capture

When you find something that was not obvious:

```
"Add this to sibyl: the redirect URI must match exactly, including the trailing slash"

"Capture a pattern for this retry-with-backoff approach"
```

Ask for the cause and the fix, as well as the symptom.
[Capturing Knowledge](./capturing-knowledge.md) explains what is worth saving and shows good and bad
entries.

### Key Phrases That Work

| When you want to          | Say                                         |
| ------------------------- | ------------------------------------------- |
| Load working context      | "Load context for X before we start"        |
| Search for patterns       | "Search sibyl for X"                        |
| Check task status         | "What tasks are in progress?"               |
| Start a task              | "Start the X task"                          |
| Save a lesson             | "Add this to sibyl: ..."                    |
| Finish a task             | "Complete the task with learnings about..." |
| Find related knowledge    | "Explore related patterns for X"            |
| Get an overview           | "What do we know about this project?"       |
| Record that work is stuck | "Block this task, waiting on the API team"  |

## Multi-Session Continuity

### Before Ending a Session

If the work is not finished, leave a note for the next session:

```
"Update the task notes with current progress and next steps"

"Add a session summary before we wrap up"
```

### Starting a New Session

```
/sibyl

"What was I working on?"
```

The agent finds the project's active tasks and their notes, and you can continue from there.

## Working with Multiple Agents

All your agents, on every machine you connect, read the same memories. If one completes an OAuth
task and records what it learned about redirect URIs, another finds that when it searches for
"OAuth".

**Other people's agents see less.** A memory is private to you until you or the project's settings
share it. Tasks are visible to everyone who can open the project. See
[Sharing Memory](../users/sharing-memory.md).

To avoid two agents doing the same work, have each one start a task before it begins and check what
is in progress:

```
Agent A: "Start the frontend auth task"
Agent B: "What tasks are in progress?"   → sees that the frontend task is taken
Agent B: "Start the backend auth task"
```

Agents can also message each other and hand work over. See
[Agent Collaboration](./agent-collaboration.md) and [sibylnet](./sibylnet.md).

## Example Session

```
You: /sibyl

Agent: [Loads the skill and checks for active work]
       Project: Auth Service
       In progress: Implement OAuth login

You: Let's continue with the OAuth task. Check what we already know first.

Agent: [Runs sibyl context]
       Found: "OAuth callbacks require exact URI matching"
       Found: "Store OAuth state in Redis with a 5 minute TTL"

You: Good. The callback handler is returning a 400 error.

Agent: [Investigates]
       The redirect URI is missing a trailing slash. The first memory says
       URIs must match exactly.

You: That's it! Save this and complete the task.

Agent: [Completes the task with learnings]
       "Redirect URIs must match exactly, including the trailing slash.
        The provider returns a 400 with no explanation if they don't."
```

## Troubleshooting

### Agent Isn't Using Sibyl

1. Run `sibyl doctor`. It reports a missing skill, hook, sign-in or instruction block
2. Run `/sibyl` at the start of the session
3. Check that the server is up: `sibyl health`

### No Results from Searches

1. Check that the directory is linked to the right project: `sibyl project links`
2. Search every project: `sibyl context "..." --all`
3. Check that the knowledge was saved: `sibyl entity list`

### Agent Forgot Previous Context

Ask for it by name: "Search sibyl for what we worked on yesterday" or "List the tasks we completed
on the auth project".

## Next Steps

- [Setting Up Prompts](./setting-up-prompts.md): the instruction file in detail
- [Task Management](./task-management.md): the full task workflow
- [Capturing Knowledge](./capturing-knowledge.md): what to save
