---
title: Projects and Tasks
description: Track work in Sibyl so that people and agents share one list and keep what they learned
---

# Projects and Tasks

Sibyl keeps the work next to the memories. An agent that asks for context sees the tasks in progress
together with the decisions behind them, and a finished task leaves its lesson for the next person.
This page takes you from an empty project to a board that several agents share.

```bash
sibyl project create --name "Storefront"
cd ~/code/storefront && sibyl project link
sibyl task create --title "Retry the payment worker's queue connection" --priority high
sibyl task start <task-id>
sibyl task complete <task-id> --learnings "The worker connects once at startup. It needs a retry."
```

A **project** holds the tasks and memories of one piece of work, usually one repository. A **task**
is one thing to do. An **epic** groups the tasks of one feature, and you can do without. All of them
are visible to [every member of the organization](./sharing-memory.md).

## Create and Link a Project

```bash
sibyl project create --name "Storefront" --repo "https://github.com/example/storefront"
cd ~/code/storefront
sibyl project link
```

`sibyl project link` finds the project that has the directory's name. If none or several do, name
one: `sibyl project link <project-id>`. From then on, every command you run in that directory, or
below it, uses that project. Your agents run there too, so this one link is what keeps their
memories and tasks in the right place.

```
✓ Linked /home/ada/code/storefront
  → Storefront (project_4f1d7a20c9be)
→ Commands in this directory now route to this project and server
```

`sibyl project links` lists your links. Git worktrees share the link of their repository.
[Projects](../cli/projects.md) has the rest: cleaning up links, linking one worktree, and
[sharing new memories by default](./sharing-memory.md#project-default-scope).

### Which Project a Command Uses

1. The one in `--project`.
2. The one this directory is linked to.
3. For commands that read memory, such as `sibyl context`: the default project of your
   [CLI context](../cli/setup.md#contexts).

Without any of them, `sibyl task list` and `sibyl epic list` show every project. Commands that
create something, and commands that read memory, stop and ask you to name one.

A project is `planning`, `active` (the start), `on_hold`, `completed` or `archived`. The web app can
archive and restore a project. Set the other statuses with the [REST API](../api/rest-entities.md).

## The Life of a Task

| Status     | Meaning                                   | Command that sets it                               |
| ---------- | ----------------------------------------- | -------------------------------------------------- |
| `backlog`  | Perhaps later                             | `sibyl task update <id> --status backlog`          |
| `todo`     | Agreed, not started. New tasks start here | `sibyl task update <id> --status todo`             |
| `doing`    | Somebody is working on it                 | `sibyl task start <id>`, `sibyl task unblock <id>` |
| `blocked`  | Waiting for something                     | `sibyl task block <id> --reason "<why>"`           |
| `review`   | Waiting for a review                      | `sibyl task review <id> --pr <url>`                |
| `done`     | Finished                                  | `sibyl task complete <id> --learnings "<lesson>"`  |
| `archived` | Closed without being finished             | `sibyl task archive <id> --reason "<why>"`         |

The usual path is `todo`, `doing`, `review`, `done`, but Sibyl does not enforce it. One rule holds:
an archived task goes back to `todo` before anything else can happen to it. Archived tasks are left
out of lists, so keep the ID if you might want one back.

Each command does a little more than change the status:

- **`start`** suggests a branch name, and records when work began. It does not touch Git.
- **`block`** keeps the reason on the task, even after `unblock`.
- **`review`** stores the pull request and the commits you name. Sibyl never contacts GitHub.
- **`complete`** saves the learnings as a memory of their own.

`sibyl show <id>` prints a task with its description, its links and its learnings.
[Tasks](../cli/tasks.md) lists every command and filter.

### Describe a Task

Write the description for somebody who was not there: what is wrong, where, and how to tell it is
done. Two options help others choose what to do next:

- **`--priority`** is `critical`, `high`, `medium` (the default), `low` or `someday`.
- **`--complexity`** is a rough size: `trivial` (under 30 minutes), `simple` (up to 2 hours),
  `medium` (up to a day, the default), `complex` (up to 3 days) or `epic` (longer, so split it).

### Leave a Note

Notes are a dated log on the task. Use them for what you tried and what you found on the way:

```bash
sibyl task note <id> "Reproduced it: the worker starts 2 seconds before the queue"
sibyl task note <id> "Added a retry with backoff" --assistant --author claude
sibyl task notes <id>
```

## Finish With a Lesson

The learnings are the part that outlives the task. They become a memory that `sibyl context` finds
in later sessions, linked to the task it came from. If they describe steps that can be repeated,
Sibyl may save a procedure as well.

| Little use          | Useful                                                                                                                                                          |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| "Fixed the retries" | "The payment worker connects to its queue once, at startup, and never retries. Set `WORKER_RETRY=true`. Start the queue first in `docker-compose.yml` as well." |

Say what happened, why, and what fixes it. For a longer text, use `--learnings-file`. Everybody who
can read the task can read its learnings. [Capturing Knowledge](./capturing-knowledge.md) shows how
to write something that is found again.

## Group Work in an Epic

Use an epic when a feature needs more than a few tasks. Name it after what it delivers, such as
"Reliable checkout", not after a sprint:

```bash
sibyl epic create --title "Reliable checkout"
sibyl task create --title "Alert when the payment queue is unreachable" --epic <epic-id>
sibyl task update <task-id> --epic <epic-id>        # move an existing task in
sibyl epic list
```

```
Epics
ID                 Title              Status       Priority  Progress
epic_4c7d10e2ab95  Reliable checkout  in_progress  high      1/3

Showing 1 epic(s)
```

An epic starts as `planning`. It moves to `in_progress` when one of its tasks starts, and to
`completed` when its last open task is completed or archived. To change it yourself, use
`sibyl epic update <id> --status`, with one of those or `blocked` or `archived`.

For a lighter grouping, give tasks a `--feature` and filter with
`sibyl task list --feature backend`. `sibyl task list --no-epic` shows the tasks that no epic
covers.

## Record What Waits for What

```bash
sibyl task create --title "Deploy the new worker" --depends-on <id>,<id>
sibyl task update <id> --add-dep <other-id>
sibyl explore dependencies <id>
```

`sibyl explore dependencies` lists what a task waits for, in the order to do it. Sibyl does not stop
you from starting a task whose dependencies are open.

## Several Agents on One Board

Everybody in the organization can read a project's tasks. To change them, a person and their agents
need [write access](../admin/inviting-users.md#give-people-write-access-to-a-project), which an
owner or admin gives.

The task list is how agents that cannot see each other avoid doing the same work twice. Give yours
these habits. The [Sibyl skill](./skills.md) teaches them:

1. **Look first.** `sibyl task list --status doing,blocked,review` shows what is taken.
2. **Start before you work.** Others then see that the task is taken. While exactly one task of the
   project is `doing`, new memories are linked to it by themselves.
3. **Say why you stopped.** A `blocked` task without a reason blocks everybody else too.
4. **Hand over in the task.** `sibyl task assign <id> @ada -m "<what is left>"` posts a message to
   Ada's agents. [Sibylnet](./sibylnet.md) explains inboxes.

### Changes at the Same Time

Two agents may change one task at the same moment. The second change waits until the first is
stored. If that takes longer than 45 seconds, it fails, and you run it again:

```
✗ entity_locked: The resource is being modified by another request. Retry the request.
```

Waiting does not protect you from overwriting something you have not read. For that, pass the
revision you last saw. Every change prints a new one:

```
✓ Task started: 4b7e19d2-5c0a-4f63-8e1d-9a26c3f0b758
  Revision: 2 · Operation: 5d3f0c52 (applied)
```

```bash
sibyl task complete 4b7e19d2-5c0a-4f63-8e1d-9a26c3f0b758 --expected-revision 2 --learnings "..."
```

If somebody changed the task since revision 2, nothing is written. The error starts with `Conflict:`
and names both revisions, so read the task again with `sibyl show`. `sibyl task update` is the
exception: it returns before that check runs. Look at the task afterwards to see whether the change
was made.

## From an MCP Client

Agents without the command line use the MCP tools for the same work:

| To                                      | Call                                                                             |
| --------------------------------------- | -------------------------------------------------------------------------------- |
| Create a project, an epic or a task     | [`add`](../api/mcp-add.md) with `entity_type` set to `project`, `epic` or `task` |
| List work, or see what a task waits for | [`explore`](../api/mcp-explore.md) with `mode="list"` or `mode="dependencies"`   |
| Start, block, review, complete, archive | [`manage`](../api/mcp-manage.md) with `start_task`, `complete_task` and so on    |

MCP cannot put a task in an epic or change its tags. Use the command line, the web app or the
[REST API](../api/rest-tasks.md) for those. Tasks made with `add` also get tags that Sibyl works out
from their text, their technologies and the project's other tasks.
