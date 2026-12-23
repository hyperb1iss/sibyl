---
title: Projects
description: Create projects and link directories to them
---

# Projects

A project holds tasks and memories. Link a directory to one, and commands you run there use it.

```bash
sibyl project create --name "Backend API"
cd ~/code/backend-api
sibyl project link
```

`sibyl project list` lists every project in the organization, because
[everyone in it can read them](../guide/multi-tenancy.md#which-one-to-use).
`sibyl show <project-id>` prints one with its task counts.

## Link a directory

`sibyl project link` finds the project whose name or repository matches the directory's name. When
none or several match, name one: `sibyl project link project_a1b2c3d4e5f6`. Linking again points the
directory at another project.

The link covers everything below the directory. It also remembers the server the project lives on,
so commands there reach that server whichever [context](./setup.md#contexts) is active.

**Git worktrees** share the repository's link. Linking inside a worktree stores the link for the
same folder in the main checkout, and every worktree uses it. `--this-worktree` limits a link to
one.

```bash
sibyl project links                    # every linked directory
sibyl project links --prune            # which links lead nowhere
sibyl project links --prune --apply
sibyl project unlink
```

A cleanup removes links whose directory is gone and links that repeat the repository's. When only
worktrees are linked, all to the same project, it moves the link to the repository. It keeps, and
reports, a worktree link that names something else.

Links are stored under `[paths]` in `~/.sibyl/config.toml`.

## Who sees new memories {#default-scope}

A memory saved without `--scope` is private to its writer. A project can share them by default
instead:

```bash
sibyl project update "Backend API" --default-scope project
```

Everyone in the organization can then read them. You need to be the project's owner or a maintainer,
or an organization owner or admin. `sibyl show <project-id>` prints the current default.
[Sharing by Default in a Project](../guide/sharing-memory.md#project-default-scope) lists the
exceptions.
