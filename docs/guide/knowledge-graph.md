---
title: The Knowledge Graph
description: What Sibyl stores, how the pieces are connected, and how to look around
---

# The Knowledge Graph

Everything in Sibyl is an **entity**: a memory, a task, a project. Entities are joined by named
**relationships**, so you can ask what replaced a decision, or what a task is waiting for. Use this
page to look up a type or a relationship, and to follow the connections yourself.

```bash
sibyl explore related error_pattern_9c2f61d0a7e4
```

```
Related Entities
ID                     Name                                         Type      Relationship  Direction
decision_c03e8f5a71d6  Payment worker retries for 60 seconds        decision  DECIDES       incoming
task_6f1d2c3b8e04      Retry the payment worker's queue connection  task      RELATED_TO    outgoing
```

Most IDs start with the type, so `decision_c03e8f5a71d6` is a decision. A task that was created with
the CLI, the REST API or the web app has a plain UUID instead. `sibyl show <id>` prints any of them
in full.

## Entity Types

Every entity has one of these 34 types. The type decides where a memory appears in a context pack,
what a type filter returns, and which commands apply. In daily use you meet about a dozen, and
[Pick a Kind](./capturing-knowledge.md#pick-a-kind) helps you choose.

"You" means you or your agent, with `sibyl remember --kind <type>` or another command as shown.
`--kind` accepts every type in this table, even the ones that its help does not list.

| Type               | What it is for                                             | Who creates it                                                                                   |
| ------------------ | ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `artifact`         | A finished piece of work, such as a report                 | You; `sibyl synthesis draft --save`                                                              |
| `claim`            | A statement of fact that can be checked                    | You; the server, from what you save                                                              |
| `community`        | A cluster of connected entities                            | Nobody. The web app works clusters out when you open the **graph** page, and does not store them |
| `config_file`      | A configuration file worth remembering                     | Only you                                                                                         |
| `decision`         | A choice and its reasons                                   | You                                                                                              |
| `document`         | A page or file of documentation                            | The server, from imported documents and from [linked pages](./sources.md#graph-linking)          |
| `domain`           | A broad subject, such as billing                           | You                                                                                              |
| `epic`             | A group of tasks in one project                            | You, with `sibyl epic create`                                                                    |
| `episode`          | Something that happened or that you learned. The default   | You; the server, from the learnings of a finished task                                           |
| `error_pattern`    | An error that can come back, and its fix                   | You; graph linking with `--create-new`                                                           |
| `event`            | Something that happened on a date                          | You; the server, from what you save                                                              |
| `guide`            | Longer guidance                                            | You; the server, one for each file in a [server folder](./sources.md#local-folders)              |
| `idea`             | A possibility nobody has acted on                          | You                                                                                              |
| `knowledge_source` | The place a memory came from                               | Only you                                                                                         |
| `language`         | A programming language                                     | You; graph linking with `--create-new`                                                           |
| `milestone`        | A release or a deadline                                    | You                                                                                              |
| `note`             | A short remark, on a task or on its own                    | You, also with `sibyl task note` and `sibyl ingest memories`                                     |
| `passage`          | One part of a long text, so that search can find that part | The server, for texts over 2,000 characters                                                      |
| `pattern`          | An approach you reuse                                      | You; graph linking with `--create-new`                                                           |
| `person`           | A person                                                   | You; graph linking with `--create-new`                                                           |
| `place`            | A location                                                 | You                                                                                              |
| `plan`             | An intended course of work                                 | You                                                                                              |
| `preference`       | What somebody likes or avoids                              | You; the server, from what you save                                                              |
| `procedure`        | Steps to repeat, in order                                  | You; the server, from task learnings that describe steps                                         |
| `project`          | The container for tasks and memories                       | You, with `sibyl project create`; graph linking with `--create-new`                              |
| `rule`             | Something that must always, or never, happen               | You, also with `sibyl ingest memories`                                                           |
| `session`          | The notes of one working session                           | You, also with `sibyl reflect --persist` and `sibyl ingest memories`                             |
| `slash_command`    | A command definition for an agent                          | Only you                                                                                         |
| `source`           | A note about a place that documentation comes from         | Only you. It does not crawl anything; use [`sibyl crawl`](./sources.md)                          |
| `task`             | A piece of work with a status                              | You, with `sibyl task create`                                                                    |
| `team`             | A group of people. It grants no access                     | You. Teams that share memory are made with [`sibyl team`](../cli/organizations.md#teams)         |
| `template`         | Code or configuration to start from                        | You                                                                                              |
| `tool`             | A program, library or service                              | You; graph linking with `--create-new`                                                           |
| `topic`            | A subject that other memories are about                    | You; the server, from what you save and from linked pages                                        |

"From what you save" means this: when you store an episode, a document or a session, the server
looks for short statements of fact in it, and stores each one as an entity linked to the original.

The text you saved is kept word for word as a **raw memory**, outside the graph, and entities point
back to it. A title can have up to 200 characters, and a text up to 50,000.

## Relationships

A relationship has a direction: it goes from A to B. Use these names, in capitals, when you filter.

| Type             | Meaning                                                 | Who creates it                                               |
| ---------------- | ------------------------------------------------------- | ------------------------------------------------------------ |
| `RELATED_TO`     | A and B are connected                                   | You, with `--related-to <id>`; the server, for close matches |
| `SUPERSEDES`     | A replaces B, and B leaves recall                       | You, with `--related-to supersedes:<id>`                     |
| `CONTRADICTS`    | A says that B is wrong, and B leaves recall             | You, with `--related-to contradicts:<id>`                    |
| `REQUIRES`       | A needs B                                               | You, with `--related-to requires:<id>`                       |
| `SUPPORTS`       | A is evidence for B                                     | You, with `--related-to supports:<id>`                       |
| `DECIDES`        | A settles B                                             | You, with `--related-to decides:<id>`                        |
| `BELONGS_TO`     | A task is in an epic or a project, an epic in a project | You, when you create or move them                            |
| `DEPENDS_ON`     | Task A has to wait for task B                           | You, with `--depends-on` or `--add-dep`                      |
| `REFERENCES`     | Task A uses a pattern, rule or template                 | The server                                                   |
| `USES_PROCEDURE` | Procedure B came from task A                            | The server                                                   |
| `PART_OF`        | Passage A was cut from B                                | The server                                                   |
| `DERIVED_FROM`   | A was made from B                                       | The server                                                   |
| `MENTIONS`       | A mentions B                                            | The server, when it takes facts from a text                  |
| `DOCUMENTED_IN`  | A is covered by documentation page B                    | [Graph linking](./sources.md#graph-linking)                  |

Sibyl defines more for rare cases. `--related-to` belongs to
[`sibyl remember`](./capturing-knowledge.md#replace-do-not-repeat).

## Look Around

```bash
sibyl entity list --type decision                                        # everything of one type
sibyl explore related <id>                                               # what it is linked to
sibyl explore related <id> --rel SUPERSEDES,CONTRADICTS                  # only some links
sibyl explore dependencies <task-id>                                     # what a task waits for
sibyl entity history <id> --as-of 2026-03-01                             # its links on that day
```

The **graph** page of the [web app](./web-app.md) draws the same graph. MCP clients use
[`explore`](../api/mcp-explore.md).

You need the graph less often than you might think, because search uses it for you. From the best
matches, `sibyl context --full` follows relationships to memories that did not match by themselves.
A `DECIDES` or `DEPENDS_ON` link counts for more than a `MENTIONS` link.

## Query the Database

An organization owner can run read-only SurrealQL against the organization's own graph:

```bash
sibyl debug query "SELECT entity_type, count() AS count FROM entity GROUP BY entity_type;"
sibyl debug query "SELECT uuid, name FROM entity WHERE entity_type = 'task' AND status = 'doing';"
```

Entities are in the table `entity`, relationships in `relates_to`. An entity's ID is its `uuid`
field, and fields without a column of their own are in `attributes`.

Each organization's graph has a
[database namespace of its own](./multi-tenancy.md#how-data-is-separated).
[Retrieval System Architecture](../architecture/retrieval-system.md) describes the storage and the
ranking.

## When Something Is Missing or Damaged

If a memory does not come back, follow [Nothing Comes Back](./semantic-search.md#troubleshooting).

If the graph itself looks wrong, do not delete the organization's namespace. That deletes every
entity and relationship in it. Check the server with `sibyl doctor` and `sibyl logs tail -l error`,
then see [Back Up and Restore](../admin/backup-restore.md).
