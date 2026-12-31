---
title: Organizations and Teams
description: Decide what to separate, work in several organizations, and see how they are kept apart
---

# Organizations and Teams

One Sibyl server can hold several **organizations**. Each has its own people, projects and memories,
and nothing crosses from one to another. This page helps you decide what to separate with an
organization, a team or a project, and how to work in more than one.

## Which One to Use

| Use             | When                                                         | Who can read what is inside                                |
| --------------- | ------------------------------------------------------------ | ---------------------------------------------------------- |
| An organization | People must not see each other's work, such as two customers | Only its members                                           |
| A team          | A group shares lessons across several projects               | Its members, and the owners and admins of the organization |
| A project       | One body of work, usually one repository                     | **Everyone in the organization**                           |

::: warning A project does not hide anything

Every member of an organization can read every project in it, with its tasks and its project
memories. Access to a project decides who can **change** it. If some people must not read something,
keep it private, save it for a team, or use a separate organization.
[Who Can Read It](./sharing-memory.md) has the full rules.

:::

Every user also has a **personal organization**, created with the account.

## Work in an Organization

```bash
sibyl org list                             # the organizations you are in, and your role in each
sibyl org create --name "Storefront"       # create one, and switch to it
sibyl org switch storefront                # work in another one
```

Everything you run after a switch belongs to that organization. The web app has a switcher for the
same purpose.

To bring somebody in, see [Inviting Users](../admin/inviting-users.md). The commands for members,
teams and API keys are in [the command reference](../cli/organizations.md).

| Role     | Can                                                                               |
| -------- | --------------------------------------------------------------------------------- |
| `owner`  | Do everything, including managing other owners and deleting the organization      |
| `admin`  | Manage members, teams, settings and every project                                 |
| `member` | Read everything shared with them, save memories, and create projects of their own |
| `viewer` | Read                                                                              |

A member needs [write access](../admin/inviting-users.md#give-people-write-access-to-a-project) to
work on a project that somebody else created. [Authorization](../api/auth-authorization.md) lists
what each role can do in detail, and the roles within a project.

## Several Organizations or Servers

A **context** is a saved combination of a server, an organization and a project. With contexts you
can keep your own server and your team's server side by side:

```bash
sibyl config context create work --server https://sibyl.example.com --org storefront
sibyl --context work task list             # use it for one command
```

[Contexts](../cli/setup.md#contexts) shows how to give a directory its own.

An API key belongs to the organization it was created in, and `sibyl org switch` does not change
that. To use another organization, create a key there.

## How Data Is Separated

Sibyl keeps everything in one SurrealDB database, divided into namespaces:

| Namespace       | Holds                                            | How organizations are kept apart                                |
| --------------- | ------------------------------------------------ | --------------------------------------------------------------- |
| `org_<id>`      | The knowledge graph of one organization          | Each organization has a namespace of its own                    |
| `sibyl_content` | The original text of memories, and documentation | Every row names its organization, and every query filters on it |
| `sibyl_auth`    | Accounts, members, projects, teams and API keys  | The same                                                        |

A graph query runs inside one namespace. It cannot reach another organization's graph, even if a
filter were missing.

If a customer or a regulation asks for physically separate storage, run a second Sibyl server with a
database of its own.

## Delete an Organization

An owner can delete an organization through the REST API, with `DELETE /api/orgs/{slug}`. There is
no command for it.

::: danger There is no undo

This removes the organization's graph, memories, documentation sources, projects, teams, API keys
and backup records for good. Make a [backup](../admin/backup-restore.md) first if you may need
anything.

:::

A personal organization cannot be deleted.

## When Something Is Missing or Refused

**Your data is gone.** You are probably in another organization. Check with `sibyl org list`, then
switch. If you use an API key, the key decides instead.

**`Access denied`.** Check your role with `sibyl org list`. In a project, you need at least the
contributor role to change something. With an API key, check its scopes, and whether it is limited
to certain projects: `sibyl auth api-key list`.
