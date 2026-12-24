---
title: Tasks
description: Create, find, move and hand over tasks from the command line
---

# Tasks

```bash
sibyl task create --title "Fix the token refresh race" --priority high
sibyl task list --status todo,doing
sibyl task start 6f1d2c3b
sibyl task complete 6f1d2c3b --learnings "The lock was released before the write"
```

Every command and option here that takes a task or epic ID accepts its first few characters, when
only one matches. Read a task with [`sibyl show <id>`](./memory.md#show).
[Projects and Tasks](../guide/projects-and-tasks.md) explains how to work with a board.

## Create

A task goes to the project this directory is [linked to](./projects.md#link-a-directory), or to
`--project`. Useful options:

- `--description`, or `--description -` to read it from stdin.
- `--priority`: `critical`, `high`, `medium`, `low` or `someday`.
- `--depends-on <id>` for work that has to finish first. `sibyl explore dependencies <id>` lists
  what a task waits for, in the order to do it.
- `--epic <id>` to put it in an [epic](#epics).

## Find

`sibyl task list` shows the linked project's tasks, newest change first, 50 at a time. Archived
tasks are left out. Filters combine: `--status`, `--priority`, `--tags`, `--epic`, `--feature` and
`--assignee`. `-q "<words>"` searches by meaning instead. `--all` covers every project.

With `-q`, the other filters apply to the page the search returned, so a filtered search can show
fewer tasks than exist. The last line says when there is another page.

## Move

| Command                                      | Status     | What it records                                              |
| -------------------------------------------- | ---------- | ------------------------------------------------------------ |
| `sibyl task start <id>`                      | `doing`    | A suggested branch name. No branch is created                |
| `sibyl task block <id> --reason "<why>"`     | `blocked`  | The reason                                                   |
| `sibyl task unblock <id>`                    | `doing`    |                                                              |
| `sibyl task review <id> --pr <url>`          | `review`   | The pull request and `--commits`                             |
| `sibyl task complete <id> --learnings "<…>"` | `done`     | The learning, as a memory of its own linked to the task      |
| `sibyl task archive <id> --reason "<why>"`   | `archived` | The reason                                                   |
| `sibyl task update <id> --status todo`       | `todo`     | Puts a task back, archived ones too. `backlog` works as well |

For a long learning, use `--learnings -` to read it from stdin, or `--learnings-file <path>`.

Sibyl does not enforce an order, except that an archived task has to be put back first.

When someone was [handed the task](#hand-over), each of these commands except `update` posts a line
to them.

**Two people, one task.** Every change raises the task's revision. Pass `--expected-revision <n>`,
and the change is refused if somebody else got there first. With `task update` the check runs after
the command returns, so read the task again to be sure.

**Many at once.** `sibyl task archive --stdin --yes` archives every ID it reads:

```bash
sibyl task list --status done --json | jq -r '.[].id' | sibyl task archive --stdin --yes
```

## Change and note

`sibyl task update` changes the title, description, priority, tags, epic and dependencies.
`sibyl task note <id> "<text>"` adds a note, and `sibyl task notes <id>` lists them. An agent adds
`--assistant`.

## Hand over

```bash
sibyl task assign 6f1d2c3b @ada -m "The fix is on the branch; the migration needs a review"
sibyl task unassign 6f1d2c3b @ada
```

The person's agents get a message with the title and your note. Assigning the same person again
sends a reminder. Everyone in the organization can read channels, so keep secrets out of both.
[Sibylnet](../guide/sibylnet.md#handing-work-to-another-agent) covers the rest.

## Epics

An epic groups tasks in a project.

```bash
sibyl epic create --title "Single sign-on"
sibyl task create --title "Accept OIDC logins" --epic epic_4c7d10e2ab95
sibyl task list --epic epic_4c7d10e2ab95
sibyl epic update epic_4c7d10e2ab95 --status completed --learnings "Test with a real provider early"
```

An epic is `planning`, `in_progress`, `blocked`, `completed` or `archived`. It moves to
`in_progress` by itself when one of its tasks starts. `sibyl epic list` shows each one's progress.
