# API Keys

An API key lets a script, a CI job, or an agent use Sibyl without signing in. The key acts as you,
or as a [bot](#bot-accounts), inside one organization, and can never do more than its owner.

Create one with the CLI. You need to be an owner or admin of the organization:

```bash
sibyl auth api-key create --name "nightly report" --scopes api:write
```

The answer has the key in `api_key`. **It is shown only this once**, because the server keeps only a
hash, so store it right away. Then send it as a bearer token, over REST and MCP alike:

```bash
SERVER=http://localhost:3334
TOKEN=sk_live_replace_me

curl -s "$SERVER/api/entities?entity_type=project" -H "Authorization: Bearer $TOKEN"
```

The `sibyl` command reads a key from `SIBYL_AUTH_TOKEN`. In GitHub Actions, keep it in a secret:

```yaml
- name: List Sibyl projects
  env:
    TOKEN: ${{ secrets.SIBYL_API_KEY }}
  run: |
    curl -s "https://sibyl.example.com/api/entities?entity_type=project" \
      -H "Authorization: Bearer $TOKEN"
```

## Scopes

A key's scopes say which interface it opens and whether it may write:

| The key is for                          | Scopes          | REST           | MCP            |
| --------------------------------------- | --------------- | -------------- | -------------- |
| An agent that reads and writes          | `mcp` (default) | Refused        | Read and write |
| An agent that only reads                | `mcp,api:read`  | `GET` requests | Read only      |
| The `sibyl` command, or a script        | `api:write`     | Every request  | Refused        |
| A script that lists and fetches entries | `api:read`      | `GET` requests | Refused        |
| Everything                              | `mcp,api:write` | Every request  | Read and write |

::: warning Searching over REST needs `api:write`

Search, explore, recall, and context packs send their query in a request body. They are `POST`
requests, so a key with only `api:read` cannot use them, although they change nothing.

:::

## Projects and Memory Spaces

You can bind a key to projects, to memory spaces, or to both:

- **Bound to projects:** of the organization's projects, the key reaches only those. It still reads
  and writes the owner's private memories. To keep those out, bind it to memory spaces, or use a
  [bot account](../guide/bot-accounts.md).
- **Bound to memory spaces:** the key reads and writes only the memory in those spaces. A
  [memory space](./rest-memory.md#memory-space-administration) is one audience for memory: a
  person's private memory, a project's, or a team's. Tasks, notes, and entries without a
  `memory_scope` are in no memory space. The key still reads them wherever its owner can, and over
  REST it changes them too. To limit those as well, bind the key to projects too.
- **Not bound:** the key has all the access its owner has in the organization.

Binding also limits administration, even when the key's owner is an admin or owns the project:

| To do this with a bound key                                                               | The key needs                                                                                                                                                              |
| ----------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Read a project's settings, or list its members                                            | That project                                                                                                                                                               |
| Change a project's settings or members, or link it to a team                              | That project, and its memory space if the key is bound to memory spaces                                                                                                    |
| Add or remove a team member, or delete a team                                             | Every project linked to the team. If the key is bound to memory spaces, also each project's memory space and the team's own                                                |
| Manage organization members, roles, invitations, or the organization itself               | Not possible                                                                                                                                                               |
| Create or revoke API keys, manage bots, call `PATCH /api/auth/me`, or delete your account | Not possible. Under `/api/users/me` the key can still change your profile and display preferences, end your sessions, and change your password if it sends the current one |
| Change or delete work that belongs to no project                                          | Your private memory space. Not possible if the key is bound to projects                                                                                                    |
| Manage memory spaces, or preview what they show a person                                  | Not possible                                                                                                                                                               |
| Add, change, read again, or delete documentation sources and their documents              | Not possible                                                                                                                                                               |
| Read the audit log                                                                        | Not possible                                                                                                                                                               |
| Run backups, restores, organization-wide repairs, jobs, or debug queries                  | Not possible                                                                                                                                                               |
| Change server settings, or read server logs and telemetry                                 | Not possible                                                                                                                                                               |

Deleting a bound project or memory space removes it from the key, and the key stays restricted. A
key whose last bound project was deleted reaches no projects at all.

::: warning Keys from older servers

Before the server recorded which keys were created with bindings, deleting a project could erase the
only trace of a key's restriction. The upgrade restores the restriction wherever the audit log still
shows it. If you know that a key lost its last bound project on an older server, revoke it and
create a new one.

:::

## Create a Key

```http
POST /api/auth/api-keys
```

Organization owners and admins can call it, signed in or with a key that has no bindings.

```json
{
  "name": "nightly report",
  "scopes": ["api:write"],
  "project_ids": ["project_ff36e7926972"],
  "expires_days": 90
}
```

| Field              | Default   | Description                                                          |
| ------------------ | --------- | -------------------------------------------------------------------- |
| `name`             | Required  | 1 to 255 characters                                                  |
| `scopes`           | `["mcp"]` | Any of `mcp`, `api:read`, `api:write`                                |
| `project_ids`      | None      | Bind the key to these projects                                       |
| `memory_space_ids` | None      | Bind the key to these memory spaces                                  |
| `expires_days`     | Never     | 1 to 365                                                             |
| `live`             | `true`    | `false` starts the key with `sk_test_`, a label with no other effect |

**Response** (`200`):

```json
{
  "id": "caef7563-5f5e-44c6-9fb9-104f4ed8e8d3",
  "name": "nightly report",
  "prefix": "sk_live_Cfe5iuXR",
  "scopes": ["api:write"],
  "project_ids": ["project_ff36e7926972"],
  "memory_space_ids": [],
  "expires_at": "2027-03-23T07:17:45.654515Z",
  "api_key": "sk_live_Cfe5iuXR..."
}
```

A project or memory space you cannot use gets `400`, with `invalid_api_key_project_scope` or
`invalid_api_key_memory_space_scope`.

## List Your Keys

```http
GET /api/auth/api-keys
```

Returns your own keys. Anyone signed in can call it.

**Response** (`200`):

```json
{
  "keys": [
    {
      "id": "caef7563-5f5e-44c6-9fb9-104f4ed8e8d3",
      "name": "nightly report",
      "prefix": "sk_live_Cfe5iuXR",
      "scopes": ["api:write"],
      "project_ids": ["project_ff36e7926972"],
      "memory_space_ids": [],
      "expires_at": "2027-03-23T07:17:45.654515Z",
      "revoked_at": null,
      "last_used_at": "2026-12-23T09:02:11.180326Z",
      "created_at": "2026-12-23T07:17:45.683212Z"
    }
  ]
}
```

`last_used_at` is updated at most once a minute.

## Replace or Revoke a Key

A key cannot be changed. To rotate it, or to change its scopes or bindings:

1. Create a new key.
2. Move your integration to it, and check that it works.
3. Revoke the old one. It stops working at once.

```http
POST /api/auth/api-keys/{api_key_id}/revoke
```

You can revoke your own keys. Owners and admins can revoke any key in the organization. Any other ID
gets `404`.

**Response** (`200`):

```json
{
  "success": true,
  "id": "caef7563-5f5e-44c6-9fb9-104f4ed8e8d3"
}
```

## Bot Accounts

A key you create for an agent makes that agent you: its writes carry your name, and it can read your
private memory. A **bot** is an identity of its own, sponsored by a member of the organization.
[Bot Accounts](../guide/bot-accounts.md) explains what a bot can reach, and sets one up with the
CLI. These are the endpoints:

| Method | Path                                          | Purpose                                       | Who can call it             |
| ------ | --------------------------------------------- | --------------------------------------------- | --------------------------- |
| GET    | `/api/bots`                                   | List bots you sponsor. Admins see all of them | Any member                  |
| POST   | `/api/bots`                                   | Create a bot that you sponsor. Send `name`    | Owner, admin, or member     |
| GET    | `/api/bots/{bot_id}`                          | Read one bot                                  | Its sponsor or an org admin |
| DELETE | `/api/bots/{bot_id}`                          | Delete it and revoke its keys                 | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/projects`                 | Grant it a role on a project                  | Its sponsor                 |
| DELETE | `/api/bots/{bot_id}/projects/{project_id}`    | Remove that role                              | Its sponsor or an org admin |
| GET    | `/api/bots/{bot_id}/keys`                     | List its keys                                 | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/keys`                     | Issue a key, with the same fields as above    | Its sponsor                 |
| POST   | `/api/bots/{bot_id}/keys/{api_key_id}/revoke` | Revoke a key                                  | Its sponsor or an org admin |
| POST   | `/api/bots/{bot_id}/transfer`                 | Give it a new sponsor                         | Org admin                   |

They need a person who is signed in or uses a key with no bindings. A bot cannot call them.

## Errors

| Status | `error`                   | Cause                                                                                                                                                            |
| ------ | ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 401    | `authentication_required` | The key is unknown, expired, or revoked                                                                                                                          |
| 401    | `invalid_token`           | From `/mcp`: the same, or the key has no `mcp` scope                                                                                                             |
| 403    | `insufficient_api_scope`  | The key lacks the scope. `details` names the one you need and the ones it has                                                                                    |
| 403    | `api_key_scope_denied`    | The key has bindings, and this action does not accept a bound key                                                                                                |
| 403    | `forbidden`               | `message` is `project_scope_denied`: the project is outside the key's bindings, or does not exist                                                                |
| 403    | `forbidden`               | `message` starts with `api_key_memory_space_denied`: the memory is outside the key's bindings. When you write, it goes on with the scopes that the key writes to |
| 403    | `bot_forbidden`           | A bot tried something only a person may do                                                                                                                       |
| 403    | `bot_suspended`           | The bot has no active sponsor. An admin can transfer it                                                                                                          |

The server finds a key by its first 16 characters and checks it against an Argon2id hash. It never
stores the key itself.
