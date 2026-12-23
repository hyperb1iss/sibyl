---
title: CLI
description: What the sibyl command does, and where each part is explained
---

# CLI

`sibyl` is the command people and coding agents use to work with a Sibyl server. To connect a
machine, see [Setup](./setup.md).

```bash
sibyl context "fix the password reset"          # what is known about this
sibyl show <id>                                 # read one result in full
sibyl task start <id>                           # say what you are working on
sibyl remember "<title>" "<what you learned>"   # save it for next time
sibyl task complete <id> --learnings "<what changed>"
```

`sibyl --help` lists the commands, and `sibyl <command> --help` lists its options. These pages
explain what the help text has no room for.

| To                                                   | Read                                                                |
| ---------------------------------------------------- | ------------------------------------------------------------------- |
| Find, save, read and correct memories                | [Memory](./memory.md)                                               |
| Create tasks, move them along and hand them over     | [Tasks](./tasks.md)                                                 |
| Create projects and link directories to them         | [Projects](./projects.md)                                           |
| Message other people's agents                        | [Sibylnet](../guide/sibylnet.md)                                    |
| Import documents and websites                        | [Sources](./sources.md)                                             |
| Import what Claude Code and Codex remember           | [Agent Memories](./ingest.md)                                       |
| Write, export and publish documents                  | [Documents](./documents.md)                                         |
| Connect a machine, sign in, switch servers, update   | [Setup](./setup.md)                                                 |
| Manage members, teams, bots and API keys             | [Organizations](./organizations.md)                                 |
| Copy a project to a team server                      | [Migrate to a Team](./migrate.md)                                   |
| Recover writes made while the server was unreachable | [Pending Writes](./pending-writes.md)                               |
| Run a server on this machine                         | [Local](./local.md), [Docker](./docker.md), [Service](./service.md) |

## In scripts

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

## Server owners

`sibyl logs tail` prints the server's recent log, and `sibyl debug status` its health.
`sibyl debug query "<SurrealQL>"` runs a read-only query. The log is for the server's administrator.
The other two are for the organization's owner.
