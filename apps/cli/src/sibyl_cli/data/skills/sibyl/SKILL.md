---
name: sibyl
description: >-
  Shared memory, tasks and messages for this project. Use it for past work, project state, tasks in
  progress, earlier decisions, known problems, saving something you learned, reading your agent
  inbox, messaging another person's agents, or handing off a task.
allowed-tools: Bash(sibyl:*)
---

# Sibyl

The instructions ship with the installed CLI, so they match its commands. Load the contract once per
session, unless the host already gave it to you:

```bash
sibyl skill get contract
```

Then run what you came for. `--help` on any command lists its flags.

| When someone says                                       | Run                                                                |
| ------------------------------------------------------- | ------------------------------------------------------------------ |
| "what am I working on"                                  | `sibyl task list --status doing,blocked`                           |
| "where did I leave off", "have we hit this before"      | `sibyl context "<topic>"`, then `sibyl show <id>`                  |
| "remember this", "write this up"                        | `sibyl remember "<title>" "<body>" --kind <kind>`                  |
| "that memory is wrong" or "out of date"                 | `sibyl correct <id>`, then add `--action` and `--reason`           |
| "anything waiting for me", "check my inbox"             | `sibyl net read @me`                                               |
| "ask Ada's agent", "hand this to Ada", "did they reply" | Load `sibyl skill get net` first                                   |
| "what still needs attention"                            | `sibyl net fleet`                                                  |
| "tell the team production is down"                      | `sibyl remember` with `--scope team --scope-key <id> --expires 2h` |

Load `sibyl skill get core` for sharing, corrections, failures and the less common commands.
