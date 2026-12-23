# Authentication: API Keys

An API key lets a script, a CI job, or an agent use Sibyl without signing in.

## Overview

- A key acts as the person or [bot](#bot-accounts) it belongs to, inside one organization. It can
  never do more than they can.
- **Scopes** decide which interfaces the key may use and whether it may write.
- **Bindings** can narrow a key further, to named projects or memory spaces.
- A key can expire, and you can revoke it at any time.

**Key format:** `sk_live_<random>` or `sk_test_<random>`. The two behave the same. The prefix is a
label for you.

## Key Scopes

| Scope       | Allows                                                                   |
| ----------- | ------------------------------------------------------------------------ |
| `mcp`       | Calling `/mcp`                                                           |
| `api:read`  | `GET`, `HEAD`, and `OPTIONS` requests under `/api`                       |
| `api:write` | Every request under `/api`, and writes over MCP when combined with `mcp` |

A new key gets `["mcp"]` if you name no scopes.

### REST API Scopes

The HTTP method decides which scope a request needs:

| HTTP Method              | Required Scope            |
| ------------------------ | ------------------------- |
| GET, HEAD, OPTIONS       | `api:read` or `api:write` |
| POST, PUT, PATCH, DELETE | `api:write`               |

::: tip Some reads are POST requests

Search, explore, raw memory recall, and context packs send their query in a request body, so they
are `POST` requests and need `api:write`. A key with only `api:read` can list and fetch entities but
cannot search over REST.

:::

### MCP Scope

| Scopes on the key   | Over MCP                                      |
| ------------------- | --------------------------------------------- |
| `mcp` alone         | Read and write                                |
| `mcp` + `api:read`  | Read only, including search and context packs |
| `mcp` + `api:write` | Read and write                                |
| No `mcp`            | Refused with 401                              |

A key that has only `mcp` can write because keys were issued that way before read-only keys existed.
For an agent that should only read, use `["mcp", "api:read"]`.

## Project and Memory Space Bindings

A key can be bound to projects, to memory spaces, or to both:

- **Bound to projects:** the key reaches only those projects.
- **Bound to memory spaces:** the key reads and writes only the memory in those spaces. A
  [memory space](./rest-memory.md#memory-space-administration) is one audience for memory, such as a
  person's private memory, a project's, or a team's.
- **No bindings:** the key has all the access its owner has in the organization.

Bindings limit administration as well:

| To do this with a bound key                                                 | The key needs                                                                                                               |
| --------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| Read a project's settings, or list its members                              | That project                                                                                                                |
| Change a project's settings or members, or link it to a team                | That project, and its memory space if the key is bound to memory spaces                                                     |
| Add or remove a team member, or delete a team                               | Every project linked to the team. If the key is bound to memory spaces, also each project's memory space and the team's own |
| Manage organization members, roles, invitations, or the organization itself | Not possible with a bound key                                                                                               |
| Create or revoke API keys, manage bots, or change account details           | Not possible with a bound key                                                                                               |
| Run backups, restores, and organization-wide repairs                        | Not possible with a bound key                                                                                               |

These rules hold even when the key's owner is an organization admin or owns the project. The last
three rows need a session or a key with no bindings.

Deleting a bound project or memory space removes it from the key, and the key stays restricted. A
key whose last bound project was deleted reaches no projects at all.

::: warning Keys from older servers

Before the server recorded which keys were created with bindings, deleting a project could erase the
only trace of a key's restriction. The upgrade restores the restriction wherever the audit log still
shows it. If you know a key lost its last bound project on an older server, revoke it and create a
new one.

:::

## Creating API Keys

Only organization owners and admins can create keys, signed in or using a key with no bindings.

### Via CLI

```bash
sibyl auth api-key create --name "CI/CD Pipeline" --scopes mcp,api:read
```

### Via REST API

```http
POST /api/auth/api-keys
```

```json
{
  "name": "CI/CD Pipeline",
  "scopes": ["mcp", "api:read"],
  "project_ids": ["project_abc123"],
  "expires_days": 90
}
```

| Field              | Default   | Description                                |
| ------------------ | --------- | ------------------------------------------ |
| `name`             | Required  | 1 to 255 characters                        |
| `scopes`           | `["mcp"]` | Any of `mcp`, `api:read`, `api:write`      |
| `project_ids`      | None      | Bind the key to these projects             |
| `memory_space_ids` | None      | Bind the key to these memory spaces        |
| `expires_days`     | Never     | 1 to 365                                   |
| `live`             | `true`    | `false` gives the key an `sk_test_` prefix |

**Response:**

```json
{
  "id": "key_uuid",
  "name": "CI/CD Pipeline",
  "prefix": "sk_live_abc123de",
  "scopes": ["mcp", "api:read"],
  "project_ids": ["project_abc123"],
  "memory_space_ids": [],
  "expires_at": "2027-03-30T10:00:00Z",
  "api_key": "sk_live_abc123def456ghi789..."
}
```

::: warning Store the key now

`api_key` appears only in this response. The server keeps a hash and cannot show the key again.

:::

A project or memory space you cannot use returns 400, with `invalid_api_key_project_scope` or
`invalid_api_key_memory_space_scope`.

## Using API Keys

Send the key in the `Authorization` header, for REST and MCP alike:

```bash
curl "http://localhost:3334/api/entities" \
  -H "Authorization: Bearer $SIBYL_API_KEY"
```

The `sibyl` command line reads a key from `SIBYL_AUTH_TOKEN`. In GitHub Actions:

```yaml
- name: List Sibyl projects
  env:
    SIBYL_API_KEY: ${{ secrets.SIBYL_API_KEY }}
  run: |
    curl "https://sibyl.example.com/api/entities?entity_type=project" \
      -H "Authorization: Bearer $SIBYL_API_KEY"
```

## Key Management

### List Keys

```http
GET /api/auth/api-keys
```

Lists your own keys.

```json
{
  "keys": [
    {
      "id": "key_uuid",
      "name": "CI/CD Pipeline",
      "prefix": "sk_live_abc123de",
      "scopes": ["mcp", "api:read"],
      "project_ids": ["project_abc123"],
      "memory_space_ids": [],
      "created_at": "2026-12-30T10:00:00Z",
      "expires_at": "2027-03-30T10:00:00Z",
      "last_used_at": "2026-12-30T15:30:00Z",
      "revoked_at": null
    }
  ]
}
```

`last_used_at` is updated at most once a minute.

### Revoke Key

```http
POST /api/auth/api-keys/{api_key_id}/revoke
```

You can revoke your own keys. Organization owners and admins can revoke any key in the organization.
Any other ID returns 404.

```json
{
  "success": true,
  "id": "key_uuid"
}
```

### Replace a Key

1. Create a new key with the same scopes and bindings.
2. Move your integration to it, and check that it works.
3. Revoke the old key.

## Bot Accounts

A key you create for an agent makes that agent you: its writes carry your name, and it can read your
private memory. A **bot** is a separate identity for an agent, with its own keys, sponsored by a
member of the organization. On every project it holds the lowest of its own role, its sponsor's
role, and `project_contributor`. [Bot Accounts](../users/bot-accounts.md) explains the rules and the
CLI commands.

| Method | Path                                          | Purpose                                       | Who can call it             |
| ------ | --------------------------------------------- | --------------------------------------------- | --------------------------- |
| GET    | `/api/bots`                                   | List bots you sponsor. Admins see all of them | Any member                  |
| POST   | `/api/bots`                                   | Create a bot that you sponsor                 | Owner, admin, or member     |
| GET    | `/api/bots/{bot_id}`                          | Read one bot                                  | Its sponsor or an org admin |
| DELETE | `/api/bots/{bot_id}`                          | Delete it and revoke its keys                 | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/projects`                 | Grant it a role on a project                  | Its sponsor                 |
| DELETE | `/api/bots/{bot_id}/projects/{project_id}`    | Remove that role                              | Its sponsor or an org admin |
| GET    | `/api/bots/{bot_id}/keys`                     | List its keys                                 | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/keys`                     | Issue a key                                   | Its sponsor                 |
| POST   | `/api/bots/{bot_id}/keys/{api_key_id}/revoke` | Revoke a key                                  | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/transfer`                 | Give it a new sponsor                         | Org admin                   |

These routes need a person who is signed in or using a key with no bindings. A bot cannot call them.
If a bot's sponsor leaves the organization, its keys return 403 `bot_suspended` until an admin
transfers it.

## Key Storage

The server stores the first 16 characters of each key, to find it, and an Argon2id hash of the whole
key, to check it.

## Error Responses

| Status | `error`                   | Cause                                                                                     |
| ------ | ------------------------- | ----------------------------------------------------------------------------------------- |
| 401    | `authentication_required` | The key is unknown, expired, or revoked, or it was sent to `/mcp` without the `mcp` scope |
| 403    | `insufficient_api_scope`  | The key lacks the REST scope this request needs                                           |
| 403    | `api_key_scope_denied`    | The key has project or memory-space bindings, and this action does not accept a bound key |
| 403    | `forbidden`               | `message` is `project_scope_denied`: the project is outside the key's binding             |
| 403    | `forbidden`               | `message` is `api_key_memory_space_denied`: the memory is outside the key's binding       |
| 403    | `bot_forbidden`           | A bot tried something only a person may do                                                |
| 403    | `bot_suspended`           | The bot has no active sponsor                                                             |

An insufficient scope names both sides:

```json
{
  "error": "insufficient_api_scope",
  "message": "Request is missing required REST scope.",
  "request_id": "req_a1b2c3d4e5f6",
  "remediation": "Use a REST scope that matches this request.",
  "details": {
    "expected": "api:write",
    "actual": "api:read"
  }
}
```

A project outside the key's binding gets the same 403 whether or not it exists.

## Choosing Scopes

| Use                                        | Scopes                 |
| ------------------------------------------ | ---------------------- |
| An agent that reads and writes over MCP    | `["mcp"]`              |
| An agent that only reads                   | `["mcp", "api:read"]`  |
| A script that lists and fetches records    | `["api:read"]`         |
| The `sibyl` CLI, or a script that searches | `["api:write"]`        |
| Everything                                 | `["mcp", "api:write"]` |

Give each integration its own key, name it after the integration, and set `expires_days` when the
need is temporary.

## Related

- [auth-jwt.md](./auth-jwt.md) - Sessions and sign-in
- [auth-authorization.md](./auth-authorization.md) - Roles and access
- [index.md](./index.md) - API overview
