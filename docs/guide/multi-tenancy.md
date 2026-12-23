---
title: Multi-Tenancy
description: Organization scoping and graph isolation
---

# Multi-Tenancy

One Sibyl server can hold several **organizations**. Each has its own members, projects, memories,
and knowledge graph, and searches never cross from one to another. This page explains what an
organization separates, how to work with more than one, and how the separation is built.

## Organizations, Teams, and Projects

| Level            | What it is for                                                          |
| ---------------- | ----------------------------------------------------------------------- |
| **Organization** | The outer boundary. People in different organizations share nothing     |
| **Team**         | A group of people inside an organization, with its own shared memory    |
| **Project**      | One body of work. A project's members decide who can read and change it |

Every user has a **personal organization**, created with their account. They can also belong to any
number of others.

Use a separate organization when people must not see each other's work, for example for two
customers. Inside one organization, use [projects](./project-organization.md),
[teams](../cli/organizations.md#teams), and [memory scopes](../users/sharing-memory.md) to control
who sees what.

## Organization Management

```bash
# The organizations you belong to, and your role in each
sibyl org list

# Create one. This also switches you into it
sibyl org create --name "Example Team"

# Work in another organization
sibyl org switch example-team
```

Every command you run after switching applies to that organization. In the web UI, use the
organization switcher.

### Members and Roles

```bash
sibyl org members list example-team
sibyl org members add example-team <user-id> --role member
sibyl org members role example-team <user-id> admin
sibyl org members remove example-team <user-id>
```

| Role     | Can                                                                          |
| -------- | ---------------------------------------------------------------------------- |
| `owner`  | Do everything, including managing other owners and deleting the organization |
| `admin`  | Manage members, settings, and projects                                       |
| `member` | Read and write memories, tasks, and projects                                 |
| `viewer` | Read only                                                                    |

To bring in someone who has no account yet, see [Inviting Users](../admin/inviting-users.md).
[Authorization](../api/auth-authorization.md) lists what each role can do in detail.

### Deleting an Organization

An owner can delete an organization with `DELETE /api/orgs/{slug}`. That permanently removes its
graph, memories, crawled sources, projects, teams, API keys, and backup records. Personal
organizations cannot be deleted.

## How Sibyl Knows Which Organization

Every request carries a credential, and the credential names the organization:

- **When you are signed in,** your access token contains the organization you last switched to.
- **An API key** belongs to the one organization it was created in. To use another, create a key
  there.

```bash
sibyl auth api-key create --name "CI" --scopes mcp,api:read
```

A key can also be limited to certain projects or memory spaces. See
[API Keys](../api/auth-api-keys.md).

### Several Servers or Organizations

A CLI **context** is a saved combination of server, organization, and project. Use contexts to move
between, for example, a server on your laptop and your team's server:

```bash
sibyl config context create staging --server https://sibyl.example.com --org example-team

# Use it for one command
sibyl --context staging task list
SIBYL_CONTEXT=staging sibyl task list
```

See [`sibyl config context`](../cli/setup.md#contexts) for how to pin a directory to one.

## How Data Is Separated

```mermaid
flowchart TD
    DB[("SurrealDB")]
    subgraph OrgA["Namespace org_550e8400… (organization A)"]
        A1["Entities and relationships"]
    end
    subgraph OrgB["Namespace org_6fa459ea… (organization B)"]
        B1["Entities and relationships"]
    end
    subgraph Content["Namespace sibyl_content (shared)"]
        C1["Raw memories and crawled documents,<br/>each row marked with its organization"]
    end
    subgraph Auth["Namespace sibyl_auth (shared)"]
        AU["Accounts, members, projects, API keys"]
    end
    DB --> OrgA
    DB --> OrgB
    DB --> Content
    DB --> Auth
```

There are two kinds of separation:

- **The knowledge graph** of each organization has its own database namespace. A graph query runs
  inside one namespace, so it cannot reach another organization's graph even if a filter is missing.
- **Raw memories, crawled documents, and accounts** share namespaces. Every row carries an
  organization ID, and Sibyl filters on it in every query.

If a customer or a regulation requires physically separate storage, run a separate Sibyl server with
its own database.

## For Contributors

Code that touches the graph must name the organization. There is no default:

```python
from sibyl_core.services.graph import get_surreal_graph_runtime

runtime = await get_surreal_graph_runtime(str(org.id))
entity = await runtime.entity_manager.get("task_abc123")
```

An empty organization ID raises `ValueError`. Graph queries do not need an organization filter,
because the runtime already points at the right namespace. Queries against `sibyl_content` and
`sibyl_auth` always need one.

## Troubleshooting

### Data Is Missing

You are probably in a different organization than you expect. Check with `sibyl org list`, then
switch. If you use an API key, remember that switching does not affect it.

### Permission Denied

1. Run `sibyl org list` to confirm that you are a member, and check your role.
2. Check that you have access to the project.
3. With an API key, check its scopes and whether it is limited to certain projects.

## Next Steps

- [Project Organization](./project-organization.md): structuring work inside an organization
- [Sharing Memory](../users/sharing-memory.md): who can read a memory
- [Storage Modes](./storage-modes.md): where the database runs
