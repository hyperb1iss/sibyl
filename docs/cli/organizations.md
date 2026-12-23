---
title: Organizations
description: Manage members, teams, bots and API keys
---

# Organizations

An organization has its own members, projects and memories. Nothing in one can be read from another.
[Organizations and Teams](../guide/multi-tenancy.md) helps you decide what to separate.

```bash
sibyl org list
sibyl org switch acme
sibyl org create --name "Acme"          # also switches to it
```

`org switch` saves a login for that organization and points your current
[context](./setup.md#contexts) at it. If `SIBYL_AUTH_TOKEN` is set, the token still decides, and the
command warns you.

## Members {#members}

```bash
sibyl org members list acme --json      # shows user IDs
sibyl org members add acme <user-id> --role member
sibyl org members role acme <user-id> admin
sibyl org members remove acme <user-id>
```

The roles are `owner`, `admin`, `member` and `viewer`. Owners and admins manage people, and only an
owner can add, change or remove an owner. The last owner cannot leave. The person needs an account
on the server first.

## Teams {#teams}

A team shares memories, and access to projects, among some of the organization's people. These
commands need an organization owner or admin.

```bash
sibyl team create "Platform"
sibyl team add-member platform <user-id>
sibyl team link-project platform <project-id> --role project_contributor
sibyl team list
```

`team list` shows each team's scope key. To save a memory for the team, pass it to
`sibyl remember --scope team --scope-key <key>`. The project roles are `project_owner`,
`project_maintainer`, `project_contributor` and `project_viewer`. Somebody who leaves the team loses
the access they had through it.

## Bots {#bots}

A bot is an account for an agent. It signs in only with API keys, and it never has more access to a
project than the person who created it, its sponsor.

```bash
sibyl bot create oncall
sibyl bot grant oncall <project-id>
sibyl bot key create oncall --name pager
```

- The bot's access follows its sponsor's. It is `suspended` when the sponsor leaves the
  organization. An organization admin can give it a new sponsor with `sibyl bot transfer`.
- `sibyl bot delete` stops its keys at once, and deletes its private memories for good after 30
  days.
- Name a bot by its ID or its full name.

[Bot Accounts](../guide/bot-accounts.md) has the full rules.

## API keys {#api-keys}

An API key lets an MCP client or a script connect as you. Creating one takes an organization owner
or admin. A member can create a [bot](#bots) instead, and make keys for it.

```bash
sibyl auth api-key create --name "ci" --scopes api:read,api:write --expires-days 90
sibyl auth api-key list
sibyl auth api-key revoke <key-id>
```

The key is printed once, so save it then. `--projects` and `--memory-spaces` limit what it can
reach, and can change [who reads what it saves](../guide/sharing-memory.md#project-default-scope).

| Scopes               | What the key can do                          |
| -------------------- | -------------------------------------------- |
| `mcp` (the default)  | Read and write over MCP                      |
| `mcp,api:read`       | Read over MCP, and REST `GET` requests only  |
| `api:read`           | REST `GET` requests only                     |
| `api:read,api:write` | Read and write with the CLI and the REST API |

The CLI needs `api:write` even to read, because `sibyl context` and `sibyl task list` send their
questions as `POST` requests.
