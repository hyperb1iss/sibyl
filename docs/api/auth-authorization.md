# Roles and Permissions

What someone may read and change in Sibyl depends on three things: the organization their credential
works in, their role there and on each project, and the scope of each memory. This page explains the
roles, and lists the endpoints that manage members, teams, and organizations.

To see your own organization role, call [`GET /api/auth/me`](./auth-jwt.md#who-is-signed-in). An
[API key](./auth-api-keys.md) can narrow what follows, and never widens it.

## Organization Roles

| Role     | Can do                                                                              |
| -------- | ----------------------------------------------------------------------------------- |
| `owner`  | Everything an admin can. Only owners delete the organization or manage other owners |
| `admin`  | Manage members, teams, invitations, and settings. Full access to every project      |
| `member` | Read and write in the projects they have access to, and create projects             |
| `viewer` | Read only, even with a higher role on a project                                     |

`is_admin` in the answer of `/api/auth/me` is something else: it marks an administrator of the whole
server, who alone can read its logs.

## Project Roles

Each role includes everything below it:

| Role                  | Can do                                                  |
| --------------------- | ------------------------------------------------------- |
| `project_owner`       | Everything on the project                               |
| `project_maintainer`  | Delete entities and the project, and manage its members |
| `project_contributor` | Create and update entities, tasks, and project memory   |
| `project_viewer`      | Read                                                    |

A person's role on a project is the highest of:

1. `project_owner`, for organization owners and admins, and for the project's own owner
2. the role given to them directly on the project
3. the highest role any of their teams has there
4. the project's default role, which every organization member gets

::: warning Every member can read a new project

New projects have `project_viewer` as their default role. Memories saved in the project are still
private to their author, unless the project [shares new memories](#project-settings).

:::

A [bot](../guide/bot-accounts.md#what-a-bot-can-reach) is also limited by its sponsor's role, and
never goes above `project_contributor`.

### What Each Action Needs

| Action                                      | Minimum role                                                                  |
| ------------------------------------------- | ----------------------------------------------------------------------------- |
| Read a project, its entities, and its tasks | `project_viewer`                                                              |
| Create or update entities and tasks         | `project_contributor`                                                         |
| Save or correct your own project memory     | `project_contributor`                                                         |
| Correct someone else's project memory       | `project_maintainer`                                                          |
| Complete or archive an epic                 | `project_maintainer`                                                          |
| Delete an entity or the project             | `project_maintainer`                                                          |
| Change project settings                     | Organization admin, or a direct `project_maintainer` or `project_owner` role  |
| Manage project members                      | The project's owner, or a direct `project_maintainer` or `project_owner` role |

"Direct" means that the role was given to that person on that project. A role that comes from a team
does not count for the last two. Organization admins need a direct role before they can manage a
project's members through this API.

Who can read a single memory depends on its [scope](./rest-memory.md#memory-scopes) as well. Access
to a project does not show you the private memories inside it.

What only you can read is also yours to change and delete: your private entries, and your entries
that belong to no project and name no scope. You need no more than `project_viewer` if the entry is
in a project. For everyone else, organization admins included, it does not exist. The organization
role `viewer` still changes nothing. An API key bound to projects can add an entry outside them, but
not change or delete one there. Saving an entry again under its title is a change, too, and it never
changes who can read the entry.

## Project Members

A key with bindings has [extra limits](./auth-api-keys.md#projects-and-memory-spaces) here.

### List Members

```http
GET /api/projects/{project_id}/members
```

Anyone who can open the project can call it. For everybody else the project does not exist: they get
`404`.

**Response** (`200`):

```json
{
  "members": [
    {
      "user": {
        "id": "4f4b1383-db51-4548-a2e7-b5d69a78d196",
        "email": "ada@example.com",
        "name": "Ada",
        "avatar_url": null,
        "kind": "user",
        "sponsor_user_id": null
      },
      "role": "project_owner",
      "is_owner": true,
      "created_at": "2026-12-23T07:17:45.212605Z"
    }
  ],
  "can_manage": true
}
```

`can_manage` says whether you may change the list.

### Add a Member

```http
POST /api/projects/{project_id}/members
```

```json
{
  "user_id": "9b0c5f0e-6d4e-4d0c-8f5b-1f8f1f0f3a11",
  "role": "project_contributor"
}
```

`role` defaults to `project_contributor`. The person must already belong to the organization, or you
get `400`. If they are on the project already, you get `409`.

### Change or Remove a Member

| Method | Path                                           | Purpose                                                |
| ------ | ---------------------------------------------- | ------------------------------------------------------ |
| PATCH  | `/api/projects/{project_id}/members/{user_id}` | Change the role. Send `{"role": "project_maintainer"}` |
| DELETE | `/api/projects/{project_id}/members/{user_id}` | Remove the person. Members can also remove themselves  |

The project owner cannot be changed or removed. Trying to gets `400`.

## Project Settings

```http
PATCH /api/projects/{project_id}/settings
```

```json
{
  "default_memory_scope": "project"
}
```

`default_memory_scope` decides who can read a memory saved in this project when its writer names no
scope:

- `private` (default for new projects): only the writer.
- `project`: everyone with access to the project.

Changing it affects only later writes. [Sharing Memory](../guide/sharing-memory.md) helps you
choose. `GET` on the same path, open to everyone who can read the project, returns the same.

**Response** (`200`):

```json
{
  "project_id": "project_ff36e7926972",
  "default_memory_scope": "project",
  "can_manage": true
}
```

## Teams

A team is a group of people in an organization. Link it to a project, and every member of the team
gets a role there. Someone in several teams gets the highest role any of them has. A team also has a
memory space of its own, which its members share.

Every endpoint needs the organization role `owner` or `admin`, and a key with bindings has
[extra limits](./auth-api-keys.md#projects-and-memory-spaces):

| Method | Path                                         | Purpose                                                                               |
| ------ | -------------------------------------------- | ------------------------------------------------------------------------------------- |
| GET    | `/api/teams`                                 | List teams                                                                            |
| POST   | `/api/teams`                                 | Create a team and its memory space. Send `name`, and optionally `slug`, `description` |
| GET    | `/api/teams/{team_id}`                       | Read a team, its members, and its projects                                            |
| PATCH  | `/api/teams/{team_id}`                       | Change its name or description                                                        |
| DELETE | `/api/teams/{team_id}`                       | Delete it                                                                             |
| POST   | `/api/teams/{team_id}/members`               | Add a member, or change their role. Send `user_id`, and `role` (default `member`)     |
| DELETE | `/api/teams/{team_id}/members/{user_id}`     | Remove a member                                                                       |
| POST   | `/api/teams/{team_id}/projects`              | Link a project. Send `project_id`, and `role` (default `project_contributor`)         |
| DELETE | `/api/teams/{team_id}/projects/{project_id}` | Remove the link                                                                       |

A role inside a team uses the organization role names.

## Organizations and Invitations

These need a signed-in session, or an API key with no bindings:

| Method | Path                                           | Purpose                                                                    | Who can call it                                 |
| ------ | ---------------------------------------------- | -------------------------------------------------------------------------- | ----------------------------------------------- |
| GET    | `/api/orgs`                                    | List your organizations                                                    | Anyone signed in                                |
| POST   | `/api/orgs`                                    | Create an organization                                                     | Anyone signed in                                |
| GET    | `/api/orgs/{slug}`                             | Read one                                                                   | Its members                                     |
| PATCH  | `/api/orgs/{slug}`                             | Change its name or slug                                                    | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}`                             | Delete it                                                                  | Owner. Personal organizations cannot be deleted |
| POST   | `/api/orgs/{slug}/switch`                      | [Work in it](./auth-jwt.md#switch-organizations)                           | Its members                                     |
| GET    | `/api/orgs/{slug}/members`                     | List members                                                               | Its members                                     |
| POST   | `/api/orgs/{slug}/members`                     | Add someone who has an account                                             | Owner or admin                                  |
| PATCH  | `/api/orgs/{slug}/members/{user_id}`           | Change a role                                                              | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}/members/{user_id}`           | Remove a member                                                            | Owner or admin                                  |
| GET    | `/api/orgs/{slug}/invitations`                 | List invitations                                                           | Owner or admin                                  |
| POST   | `/api/orgs/{slug}/invitations`                 | [Invite someone](../admin/inviting-users.md), for 1 to 30 days (default 7) | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}/invitations/{invitation_id}` | Withdraw an open invitation. `404` once it was accepted or withdrawn       | Owner or admin                                  |
| POST   | `/api/invitations/{token}/accept`              | Join, with the token from the invitation's link                            | The person who was invited                      |

::: warning Do not send people the `accept_url`

The answer to a new invitation has an `accept_url`, which is the address of the accept endpoint and
does not open in a browser. Send `https://sibyl.example.com/login?invite=<token>` instead, with the
token from that address. The token is shown only this once.

:::

Only an owner can grant or remove the `owner` role, and the API refuses to demote or remove the last
owner. With [single sign-on](../deployment/single-sign-on.md#role-claims), the company's provider
sets the role at every sign-in, and it can demote even the last owner.

Every change to members, roles, projects, settings, and keys is recorded, and owners and admins can
[read the audit log](../admin/audit-log.md).

## How Organizations Are Kept Apart

Each organization's knowledge graph has a SurrealDB namespace of its own, `org_<uuid_hex>`, and a
graph query cannot see another one.

Raw memories, imported documents, accounts, and credentials are in tables that all organizations on
the server share: `sibyl_content/content` and `sibyl_auth/auth`. Each record names its organization,
and the server filters every query by it. That separation depends on the server's own checks, so it
is weaker than the graph's. If two groups must be separated completely, run two servers.

## Errors

A project role that is too low names the one you have and the one you need:

```json
{
  "error": "project_access_denied",
  "message": "Requires project_contributor access to project",
  "request_id": "req_a1b2c3d4e5f6",
  "remediation": "Check your project permissions or switch context.",
  "details": {
    "expected": "project_contributor",
    "actual": "project_viewer"
  }
}
```

| Status | Code                    | Cause                                                                                      |
| ------ | ----------------------- | ------------------------------------------------------------------------------------------ |
| 403    | `project_access_denied` | Your project role is too low                                                               |
| 403    | `forbidden`             | Your organization role is too low, or a key's bindings leave out the project or the memory |
| 404    | `not_found`             | The project does not exist, or you may not know that it does                               |
