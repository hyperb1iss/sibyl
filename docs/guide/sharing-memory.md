---
title: Sharing Memory
description: Who can read each memory, and how to share one with a project or a team
---

# Sharing Memory

This page tells you who can read each thing you store in Sibyl, and how to share a memory with a
project or a team. Read the first two sections before you save anything you would not say to the
whole organization.

**A new memory is private to the account that saved it**, unless its project shares new memories or
you choose a scope yourself. Sibyl prints the scope every time you save one.

## Who Can Read What

| What you store                                                                                   | Who can read it                                                             |
| ------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------- |
| A `private` memory                                                                               | Only the account that saved it                                              |
| A `project` memory                                                                               | Everyone who can read the project: **every member of the organization**     |
| A `team` memory                                                                                  | The team's members, and every owner and admin of the organization           |
| Projects, epics, tasks, task notes, and a task's learnings                                       | Every member of the organization, unless created over REST with a scope     |
| A document added with [`sibyl docs`](../cli/sources.md#docs)                                     | Everyone who can read its project                                           |
| [Crawled pages](./sources.md), and files read from a [server folder](./sources.md#local-folders) | Every member of the organization                                            |
| Messages on [sibylnet](./sibylnet.md)                                                            | Every member of the organization                                            |
| A page made with [`sibyl publish`](../cli/documents.md#publish)                                  | Only you, or every member with `--visibility org`                           |

Nothing here is readable from [another organization](./multi-tenancy.md).

::: warning A project is not a wall

Every project can be read by every member of its organization, viewers included, and no setting
hides one. Project scope means "everyone here may read this". If some people must not see some work,
put it in a separate organization.

:::

::: danger Never save a password, a token or a key, not even privately

Private keeps a memory out of other people's searches, packs and agents. It does not hide it from
the people who run the server. An organization owner can read every stored record with
`sibyl debug query`, and so can anyone who holds the database or a backup.

:::

A bot is an account of its own. Its private memories are the bot's, and
[its sponsor](./bot-accounts.md) does not see them in a search.

## Choose a Scope When You Save

| You learned something about                         | Use                              |
| --------------------------------------------------- | -------------------------------- |
| Your own habits, your machine, unfinished ideas     | `--scope private`                |
| One project: a decision, a cause, a command, a rule | `--scope project`                |
| Something a team needs in all its projects          | `--scope team --scope-key <key>` |

```bash
sibyl remember "Storefront sessions last 30 days" \
  "Raised from 14 after support asked. Set in config/session.yml." \
  --kind decision --scope project
```

Project scope uses the project your directory is [linked to](../cli/projects.md#link-a-directory).
From anywhere else, add `--project <id>`. You need to be a contributor to the project.

For a team, `sibyl team list` prints the key in its Scope column. You need to be a member of the
team, or an owner or admin of the organization:

```bash
sibyl remember "On-call escalation" \
  "Page the platform rotation first. Escalate after fifteen minutes." \
  --scope team --scope-key 0f8b6c52-4d2e-4a7a-9c1d-6e5b2a9f3d10
```

There is no scope for the whole organization. `--scope org` answers
`organization scope isn't enabled yet; use project or team instead`, and the server refuses `shared`
and `public` with `scope_not_enabled`. The last scope, `delegated`, is for memory spaces that an
admin grants to people and agents through the [REST API](../api/rest-memory.md).

## Share Everything New in a Project {#project-default-scope}

Each project has a default scope for memories saved without `--scope`. It starts as `private`. To
let the project's readers see new memories, change it once:

```bash
sibyl project update <project-id> --default-scope project
```

```
✓ Default write scope: project (captures are shared with the project's readers)
```

You need to own the project, hold the maintainer role on it yourself, or be an owner or admin of the
organization. The web app has the same switch on the project page, under **Memory sharing**.

The setting covers new memories only. What was private stays private, and what was shared stays
shared if you turn it off again. An explicit `--scope` always wins.

::: tip Your agents follow this setting

The MCP tools `remember`, `reflect` and `add` take no scope, so the project's default decides who
can read what an agent saves with them.

:::

## Check Where a Memory Went

`sibyl remember` and `sibyl reflect --persist` print the scope they used:

```
→ Queued decision: Storefront sessions last 30 days
  ID: decision_7be2140c55d8
  Scope: project (the project shares new memories)
```

The words in brackets say why:

| The receipt says                         | What it means                                                                               |
| ---------------------------------------- | ------------------------------------------------------------------------------------------- |
| `the project shares new memories`        | The project's default is `project`                                                          |
| `the project keeps new memories private` | The project's default is `private`                                                          |
| `sharing here needs contributor access`  | The project shares, but you only have the viewer role, so the memory stayed private         |
| `this key is not granted project memory` | The project shares, but your API key may not write project memory, so it stayed private     |
| `this key can only write project memory` | Your API key has no access to private memory, so the memory was **shared** with the project |
| Nothing in brackets                      | You named the scope yourself, or the memory has no project                                  |

`sibyl show <id>` prints the scope of any stored memory, and `sibyl show <project-id>` prints the
project's default as `New memories`.

### If You Shared Too Much

A scope cannot be narrowed afterwards. Take the memory out of everyone's reach, then save it again
with the right scope:

```bash
sibyl correct <id> --action delete --reason "Saved with the wrong scope"
sibyl remember "<title>" "<body>" --scope private
```

If the text held a secret, change the secret. [`sibyl correct`](../cli/memory.md#correct) explains
what stays on the server.

## Limit What an Agent or a Script Can Read

An API key acts as you, so an agent that uses yours reads your private memories too. Limiting the
key with `--projects` does not change that. You have two ways to keep it out:

- **Give the agent a [bot account](./bot-accounts.md).** It gets private memories of its own and
  never sees yours. This is the better choice for an agent that works on its own.
- **Limit the key to memory spaces** with `--memory-spaces`. An organization admin
  [creates them](../api/rest-memory.md#memory-space-administration) first. The key then reads and
  writes only the memories in those spaces.

## Move a Private Memory to a Project or a Team

To share a memory you already saved, share it as it is or promote it. Read it first as a stranger
would: does it say what was learned, why it matters, and what to do?

```bash
sibyl admin memory share <id> --scope project --scope-key <project-id>            # preview
sibyl admin memory share <id> --scope project --scope-key <project-id> --apply
```

You need to be allowed to write where it goes: contributor on the project, or a member of the team.

To suggest a memory for a team and let a teammate decide, keep it private and name the team:

```bash
sibyl remember "Review ritual" "A second person verifies every migration." --kind rule \
  --scope private --propose-scope team --propose-scope-key <team-uuid>
```

Nothing is shared yet. Automatic review never publishes to a team. It lists the suggestion as an
exception, and a member of the team publishes it:

```bash
sibyl admin memory promote <id> --scope team            # preview
sibyl admin memory promote <id> --scope team --apply
```

Naming a team you do not belong to is refused with `unverified_membership`. Owners and admins can
see who shared, promoted and read what with `sibyl admin memory audit`.

## Time-Boxed Team Notices

An outage or a deploy freeze matters to everyone, but only for a while. Give it an expiry:

```bash
sibyl remember "Checkout outage" \
  "Checkout returns 502. Hold all deploys until the on-call agent clears it." \
  --scope team --scope-key <team-uuid> --expires 2h
```

`--expires` takes `30m`, `2h`, `1d` or `1h30m`, from one minute to 30 days. Until then the notice
appears in the team's context packs, in any project, when it fits what somebody is working on. So
write it in the words an agent would search for. It carries an `expires=` marker there. After the
deadline it leaves recall within a minute or so.

- **End it early** with `sibyl correct <id> --action stale --reason resolved`.
- **Bring an expired one back** with `sibyl correct <id> --action restore --reason "<why>"`. It does
  not expire a second time. One that you ended before its deadline keeps the deadline.
- **Write the lesson** as a normal memory when the incident is over. Never put an expiry on
  something worth keeping.

## Which Memories `sibyl context` Shows

Being allowed to read a memory does not mean it shows up everywhere. In a directory linked to a
project, `sibyl context` returns your private memories, that project's shared memories, and your
teams' memories. Other projects appear only when you ask, with `--project <id>` or `--all`.

## Old Captures in the `shared` Scope

This matters only to operators of a server first installed before version 1.4.3. Captures in the
retired `shared` scope are still stored, but nobody can read them. A migration moves each one to the
team its key names, if its author still belongs to that team or is an admin. The rest stay hidden,
with their text and history kept. Run it once per organization. It previews until you add `--apply`:

```bash
sibyld migrate retire-shared --org-id <org-uuid>
sibyld migrate retire-shared --org-id <org-uuid> --apply
```

It prints a JSON receipt with a decision for each capture, and exits non-zero after an error or a
conflicting write. Run it again to handle the ones that are left.
