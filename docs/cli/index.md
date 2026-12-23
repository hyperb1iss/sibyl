---
title: Find a Command
description: Look up the sibyl command for what you want to do
---

# Find a Command

`sibyl` is the command that people and coding agents use to work with a Sibyl server. Look up what
you want to do in the tables below. To connect this machine first, see [Setup](./setup.md).

These five carry most days:

```bash
sibyl context "fix the password reset"          # what is known about this
sibyl show <id>                                 # read one result in full
sibyl task start <id>                           # say what you are working on
sibyl remember "<title>" "<what you learned>"   # save it for next time
sibyl task complete <id> --learnings "<what changed>"
```

`sibyl <command> --help` lists every option. The linked pages explain what the help text has no room
for.

## Memory

| To                                              | Command                                                      |
| ----------------------------------------------- | ------------------------------------------------------------ |
| Find out what is known about something          | [`context`](./memory.md#context)                             |
| Read anything that has an ID                    | [`show`](./memory.md#show)                                   |
| Save something                                  | [`remember`](./memory.md#remember)                           |
| Turn loose notes into memories                  | [`reflect`](./memory.md#reflect)                             |
| Fix, retire, redact or delete a memory          | [`correct`](./memory.md#correct)                             |
| Say that a memory helped you, or misled you     | [`cite`](./memory.md#cite)                                   |
| See what something is linked to                 | [`explore related`](../guide/knowledge-graph.md#look-around) |
| List everything of one type                     | [`entity list`](../guide/knowledge-graph.md#look-around)     |
| See the links something had on an earlier date  | [`entity history`](../guide/knowledge-graph.md#look-around)  |
| Review suggested memories, or see who read what | [`admin memory`](./memory.md#review-and-audit)               |

## Work

| To                                           | Command                                     |
| -------------------------------------------- | ------------------------------------------- |
| Create, find, start and finish tasks         | [`task`](./tasks.md)                        |
| Group tasks                                  | [`epic`](./tasks.md#epics)                  |
| See what a task waits for                    | [`explore dependencies`](./tasks.md#create) |
| Hand a task to somebody                      | [`task assign`](./tasks.md#hand-over)       |
| Create a project, or link a directory to one | [`project`](./projects.md)                  |
| Message other agents, and see who is around  | [`net`](../guide/sibylnet.md)               |

## Bring Things In, Take Things Out

| To                                                      | Command                                       |
| ------------------------------------------------------- | --------------------------------------------- |
| Import what Claude Code and Codex remember              | [`ingest`](./ingest.md)                       |
| Import a document or a web page                         | [`docs add`](./sources.md#docs)               |
| Crawl a website                                         | [`crawl`](./sources.md#crawl)                 |
| Collect what is known about a subject into one document | [`synthesis draft`](./documents.md#synthesis) |
| Write a project's memory to files                       | [`export memory`](./documents.md#export)      |
| Give somebody a page with a link                        | [`publish`](./documents.md#publish)           |
| Read a published page, or change who can see it         | [`artifact`](./documents.md#publish)          |
| Copy a project to a team server                         | [`migrate to-team`](./migrate.md)             |

## This Machine

| To                                                | Command                                           |
| ------------------------------------------------- | ------------------------------------------------- |
| Connect to a server                               | [`setup`](./setup.md)                             |
| Find out why something does not work              | [`doctor`](./setup.md#doctor)                     |
| See whether the server answers, and both versions | `health`                                          |
| Sign in or out                                    | [`auth login`, `auth logout`](./setup.md#sign-in) |
| Work with several servers or organizations        | [`config context`](./setup.md#contexts)           |
| See or change the CLI's settings                  | `config show`, `config set`                       |
| Install the skill for your agents                 | [`skill install`](./setup.md#skill)               |
| Update everything                                 | [`update`](./setup.md#update)                     |
| Look at writes that did not reach the server      | [`pending-writes`](./pending-writes.md)           |

## People and Servers

| To                                                           | Command                                                         |
| ------------------------------------------------------------ | --------------------------------------------------------------- |
| Create or switch an organization, manage its members         | [`org`](./organizations.md)                                     |
| Share memories within a group                                | [`team`](./organizations.md#teams)                              |
| Give an agent an account of its own                          | [`bot`](./organizations.md#bots)                                |
| Create a key for a script or an MCP client                   | [`auth api-key`](./organizations.md#api-keys)                   |
| Run a server on this machine                                 | [`up`, `down`, `serve`, `docker`](./server.md)                  |
| Read the server's log, as its administrator                  | `logs tail`                                                     |
| Check the server's parts, as an organization owner           | `debug status`                                                  |
| Run a read-only query on the graph, as an organization owner | [`debug query`](../guide/knowledge-graph.md#query-the-database) |

## In Scripts

- `--json` prints JSON on stdout. Progress and notices go to stderr.
- A command that fails exits 1, with `--json` too. A wrong option or argument exits 2.
- Commands that delete things ask first where it matters. `--yes` answers for you.
- `-C <context>` goes before the command: `sibyl -C work task list`.

| Variable                       | What it does                                                        |
| ------------------------------ | ------------------------------------------------------------------- |
| `SIBYL_CONTEXT`                | The [context](./setup.md#contexts) to use                           |
| `SIBYL_API_URL`                | The server, including `/api`: `https://sibyl.example.com/api`       |
| `SIBYL_AUTH_TOKEN`             | An [API key](./organizations.md#api-keys), where nobody can sign in |
| `SIBYL_AGENT`, `SIBYL_SESSION` | The names `sibyl net` posts under                                   |

When `SIBYL_API_URL` and `SIBYL_AUTH_TOKEN` are both set, the token is sent only to that address.
