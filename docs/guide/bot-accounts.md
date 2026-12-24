---
title: Bot Accounts
description: Give an agent an identity of its own, limited by the person who sponsors it
---

# Bot Accounts

A bot account is an identity for an agent that works on its own, such as an on-call bot or a CI job.
You create it and become its **sponsor**: you answer for it, and it can never do more than you can.

Use a bot instead of a key on your own account. An agent that runs on your key _is_ you: its writes
carry your name, it reads your private memories, and it stops when your account does. A bot writes
under its own name, holds its own keys, and has private memories of its own.

## Set One Up

You need to be an owner, admin or member of the organization, and a contributor on the project.

```bash
sibyl bot create oncall
sibyl bot grant oncall <project-id>
sibyl bot key create oncall --name pager
```

- **`grant`** lets the bot write to the project. Without it, a bot can read projects as any member
  can. `--role viewer` grants reading only.
- **`key create`** prints the key once, so store it at once where the agent reads its secrets.
  `--scopes`, `--projects`, `--memory-spaces` and `--expires-days` narrow it, the same way as for
  [other keys](../api/auth-api-keys.md).

Run the agent with the key, and let it save something:

```bash
export SIBYL_API_URL=https://sibyl.example.com/api
export SIBYL_AUTH_TOKEN=sk_live_...
sibyl remember "Disk pressure on the database host" "Rotating the logs freed 40 GB." \
  --project <project-id>
```

An MCP client uses the same key. See [Connect an MCP Client](./mcp.md).

::: tip Decide who reads what the bot saves

The bot's memories are private to the bot, unless the project
[shares new memories](./sharing-memory.md#project-default-scope) or the bot saves with
`--scope project`.

:::

To check the result, run `sibyl bot show oncall` with your own login. It prints the bot's sponsor,
its status, and the role it holds on each project:

```
oncall  5f0c2a14-7f63-4b1e-9d55-2f6a1c8e0b37
  sponsor: Ada
  status:  active
Projects
Project     Project ID            Role
Storefront  project_4f1d7a20c9be  project_contributor
```

## What a Bot Can Reach

On every request, a bot's role on a project is the lowest of three:

1. the role the bot was granted there, or the project's default role
2. its sponsor's role there, right now
3. contributor

So when your role drops, the bot's drops on its next request. The same holds for the organization. A
bot is never more than a member, and never more than you are. If you become a viewer, the bot can
only read, and you cannot grant it access or issue it keys until your role comes back.

A bot can never:

- sign in with a password or single sign-on; it has only API keys
- be an admin or owner of an organization, or a maintainer or owner of a project
- join a team or a memory space, or an organization other than its own
- create projects, organizations, API keys or other bots, or approve a device sign-in

## Who Can Manage a Bot

| Action                                 | Who                                                             |
| -------------------------------------- | --------------------------------------------------------------- |
| Create a bot                           | Any owner, admin or member, who becomes its sponsor             |
| Grant it a project                     | Its sponsor, up to their own role and never above contributor   |
| Grant it a project as a project member | A project owner or maintainer, with the same limits             |
| Issue a key                            | Its sponsor only                                                |
| Remove a grant, or revoke a key        | Its sponsor or an organization admin                            |
| List bots                              | An admin sees every bot. Anyone else sees the bots they sponsor |
| Transfer it to a new sponsor           | An organization admin                                           |
| Delete it                              | Its sponsor or an organization admin                            |

A key is the bot's whole identity, private memory included, so only the person who answers for the
bot can issue one. An admin who needs to do it transfers the bot to themselves first, and the audit
log records that. You cannot manage bots with a key that is limited to projects or memory spaces.

## See What a Bot Did

Everything a bot writes is credited to the bot. The **team** page in the web app lists it beside
people, as its sponsor's bot. The [audit log](../admin/audit-log.md) marks each event's actor as a
person or a bot, and records every change a person makes to a bot under that person.

## When a Sponsor Leaves

When its sponsor is deleted or leaves the organization, a bot is suspended. Its keys are refused
with `bot_suspended`, and nothing is lost. An organization admin gives it a new sponsor, and the
same keys work again, limited by the new sponsor's roles:

```bash
sibyl bot list
sibyl bot transfer oncall --to <user-id>
```

Removing a bot through the member list, instead of deleting it, also suspends it.

## Delete a Bot

`sibyl bot delete oncall` revokes all its keys at once and removes it from the organization and its
projects. As with any deleted account, its private memories leave the server after 30 days, and
[leave its backups](../admin/backup-restore.md#deleted-memories) when those expire. The project
memories it saved stay.
