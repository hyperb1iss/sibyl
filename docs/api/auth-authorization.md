# Authorization: Roles & Permissions

Who can read and change what in Sibyl, and the REST endpoints that manage it.

## Overview

Three questions decide every request:

1. **Which organization?** A credential works in one organization at a time and reaches nothing
   outside it.
2. **What role?** Everyone has one organization role, and an effective role on each project.
3. **What scope?** Each memory is private, or shared with a project or a team. Sharing a project
   does not share the private memories inside it. See
   [memory scopes](./rest-memory.md#memory-scopes).

An [API key](./auth-api-keys.md) can narrow the answers further. It never widens them.

## Role Hierarchy

### Organization Roles

| Role     | Can do                                                                                                          |
| -------- | --------------------------------------------------------------------------------------------------------------- |
| `owner`  | Everything an admin can. Only owners delete the organization, manage other owners, or read server logs over MCP |
| `admin`  | Manage members, teams, invitations, and settings. Full access to every project                                  |
| `member` | Read and write in the projects they have access to, and create projects                                         |
| `viewer` | Read only                                                                                                       |

### Project Roles

Each role includes everything below it:

| Role                  | Can do                                                  |
| --------------------- | ------------------------------------------------------- |
| `project_owner`       | Everything on the project                               |
| `project_maintainer`  | Delete entities and the project, and manage its members |
| `project_contributor` | Create and update entities, tasks, and project memory   |
| `project_viewer`      | Read                                                    |

An organization viewer stays read-only, even with a higher role on a project.

## Access Control

### Effective Role Calculation

A person's role on a project is the highest of:

1. `project_owner`, for organization owners and admins, and for the project's own owner
2. the role given to them directly on the project
3. the highest role any of their teams has on the project
4. the project's default role, which every organization member gets

New projects have `project_viewer` as the default role, so **every member of the organization can
read a new project**. Memories saved in it are still private to their author unless the project's
[default memory scope](#project-settings) says otherwise.

A [bot](./auth-api-keys.md#bot-accounts) is also capped by its sponsor's role, and never goes above
`project_contributor`.

### Permission Dependencies

| Action                                      | Minimum role                                                                  |
| ------------------------------------------- | ----------------------------------------------------------------------------- |
| Read a project, its entities, and its tasks | `project_viewer`                                                              |
| Create or update entities and tasks         | `project_contributor`                                                         |
| Write project-scoped memory                 | `project_contributor`                                                         |
| Correct your own project memory             | `project_contributor`                                                         |
| Correct someone else's project memory       | `project_maintainer`                                                          |
| Complete or archive an epic                 | `project_maintainer`                                                          |
| Delete an entity or the project             | `project_maintainer`                                                          |
| Change project settings                     | Organization admin, or a direct `project_maintainer` or `project_owner` role  |
| Manage project members                      | The project's owner, or a direct `project_maintainer` or `project_owner` role |

"Direct" means the role was given to that person on that project. A role that comes from a team does
not count for these two actions. Organization admins need a direct role before they can manage a
project's members through this API.

### Error Response (403 Forbidden)

A project role that is too low names the role you have and the one you need:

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

| Status | Code                    | Cause                                                                                    |
| ------ | ----------------------- | ---------------------------------------------------------------------------------------- |
| 403    | `project_access_denied` | The caller's project role is too low                                                     |
| 403    | `forbidden`             | The organization role is too low, or an API key's binding excludes the project or memory |
| 404    | `not_found`             | The project does not exist, or the caller may not know that it does                      |

## Organization Isolation

### Namespace-Per-Org

Each organization's knowledge graph lives in its own SurrealDB namespace, named `org_<uuid_hex>`. A
graph query runs inside one namespace and cannot see another.

### Shared Runtime Namespaces

Raw memories, imported documents, accounts, and credentials live in tables shared by every
organization on the server: `sibyl_content/content` and `sibyl_auth/auth`. Each record carries its
organization, and the server filters every query by it. This separation depends on the server's own
checks, so it is weaker than the graph's.

If you need full physical separation between two groups, run two servers.

## Project Members API

`{project_id}` is the project's ID as the API returns it. A key bound to projects or memory spaces
has [extra limits](./auth-api-keys.md#project-and-memory-space-bindings) here.

### List Members

```http
GET /api/projects/{project_id}/members
```

Any member of the organization can list them.

```json
{
  "members": [
    {
      "user": { "id": "user_uuid", "name": "Alice", "email": "alice@example.com" },
      "role": "project_contributor",
      "is_owner": false,
      "created_at": "2026-05-16T12:00:00Z"
    }
  ],
  "can_manage": true
}
```

`can_manage` says whether the caller may change the list.

### Add Member

```http
POST /api/projects/{project_id}/members
```

```json
{
  "user_id": "user_uuid",
  "role": "project_contributor"
}
```

`role` defaults to `project_contributor`. The response holds `user_id` and `role`.

| Status | Cause                               |
| ------ | ----------------------------------- |
| 400    | The user is not in the organization |
| 404    | No such user or project             |
| 409    | The user is already a member        |

### Update Member Role

```http
PATCH /api/projects/{project_id}/members/{user_id}
```

```json
{
  "role": "project_maintainer"
}
```

### Remove Member

```http
DELETE /api/projects/{project_id}/members/{user_id}
```

Members can remove themselves. The project owner's role cannot be changed or removed, and the
attempt returns 400.

## Project Settings

```http
GET /api/projects/{project_id}/settings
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

Changing it affects later writes only. `GET` also returns `can_manage`. See
[Sharing Memory](../users/sharing-memory.md).

## Teams

A team is a group of people in an organization. Linking a team to a project gives every member of
the team a role there. Someone in several teams gets the highest role any of them has:

```
Alice -> Team Alpha (project_contributor) -> Project X
      -> Team Beta  (project_maintainer)  -> Project X

Alice is project_maintainer on Project X
```

A team also has its own memory space, which its members share.

### Teams API

Every endpoint needs the organization `owner` or `admin` role. Bound API keys have
[extra limits](./auth-api-keys.md#project-and-memory-space-bindings).

| Method | Path                                         | Purpose                             |
| ------ | -------------------------------------------- | ----------------------------------- |
| GET    | `/api/teams`                                 | List teams                          |
| POST   | `/api/teams`                                 | Create a team and its memory space  |
| GET    | `/api/teams/{team_id}`                       | Read a team, its members, and links |
| PATCH  | `/api/teams/{team_id}`                       | Update a team's name or description |
| DELETE | `/api/teams/{team_id}`                       | Delete a team                       |
| POST   | `/api/teams/{team_id}/members`               | Add a member, or change their role  |
| DELETE | `/api/teams/{team_id}/members/{user_id}`     | Remove a member                     |
| POST   | `/api/teams/{team_id}/projects`              | Give the team a role on a project   |
| DELETE | `/api/teams/{team_id}/projects/{project_id}` | Remove that role                    |

A member's role in a team uses the organization role names. A project link's role defaults to
`project_contributor`.

## Organizations, Members, and Invitations

These endpoints need a signed-in session, or an API key with no bindings.

| Method | Path                                           | Purpose                                      | Who can call it                                 |
| ------ | ---------------------------------------------- | -------------------------------------------- | ----------------------------------------------- |
| GET    | `/api/orgs`                                    | List your organizations                      | Anyone signed in                                |
| POST   | `/api/orgs`                                    | Create an organization                       | Anyone signed in                                |
| GET    | `/api/orgs/{slug}`                             | Read one                                     | Its members                                     |
| PATCH  | `/api/orgs/{slug}`                             | Change its name or slug                      | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}`                             | Delete it                                    | Owner. Personal organizations cannot be deleted |
| POST   | `/api/orgs/{slug}/switch`                      | Work in it                                   | Its members                                     |
| GET    | `/api/orgs/{slug}/members`                     | List members                                 | Its members                                     |
| POST   | `/api/orgs/{slug}/members`                     | Add a member                                 | Owner or admin                                  |
| PATCH  | `/api/orgs/{slug}/members/{user_id}`           | Change a role                                | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}/members/{user_id}`           | Remove a member                              | Owner or admin                                  |
| GET    | `/api/orgs/{slug}/invitations`                 | List invitations                             | Owner or admin                                  |
| POST   | `/api/orgs/{slug}/invitations`                 | Invite someone, for 1 to 30 days (default 7) | Owner or admin                                  |
| DELETE | `/api/orgs/{slug}/invitations/{invitation_id}` | Withdraw an invitation                       | Owner or admin                                  |

Only an owner can grant or remove the `owner` role, and the API refuses to demote or remove the last
owner.

## OIDC and Enterprise SSO

When people sign in through a corporate identity provider, the provider's role claim sets their
organization role at every sign-in, including a demotion of the last owner. See
[OIDC sign-in](./auth-jwt.md#oidc-enterprise-sso) and [Inviting Users](../admin/inviting-users.md).

## Audit Logging

Every change to members, roles, projects, settings, and keys is recorded with the person who made
it. The project events are `project.create`, `project.update`, `project.delete`,
`project.settings.update`, `project.member.add`, `project.member.update_role`, and
`project.member.remove`. Owners and admins can [read and export the log](../admin/audit-log.md).

## Related

- [auth-jwt.md](./auth-jwt.md) - Sessions and sign-in
- [auth-api-keys.md](./auth-api-keys.md) - API keys and bots
- [index.md](./index.md) - API overview
