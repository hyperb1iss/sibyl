---
title: Setup
description: Connect a machine to a Sibyl server, sign in, and keep it up to date
---

# Setup

```bash
brew install hyperb1iss/tap/sibyl         # macOS
uv tool install --upgrade sibyl-dev       # anywhere with uv

sibyl setup https://sibyl.example.com
cd ~/code/my-app && sibyl project link    # once per repository
sibyl context "what's in flight"
```

`sibyl setup` connects this machine to a server. It checks each step first, so running it again does
only what is missing:

1. Checks that the server answers and that this CLI is new enough for it.
2. Saves the server as a [context](#contexts).
3. Signs you in through the browser.
4. Installs the Sibyl skill for Claude Code, Codex and other agents.
5. If you use Claude Code, adds a hook that loads your active tasks and recent memory when a session
   starts. If your settings already have hooks, it saves a backup of the file first.
6. Offers to [import the memories](./ingest.md) Claude Code and Codex already keep, and to keep them
   in sync.

Without a URL it uses the server the CLI already knows, or `http://localhost:3334`. Without a
terminal, or with `--yes`, it does not ask, and it only reports the memories it found. Add
`--import-memories` to import them.

Plain `http://` is accepted only for this machine, because signing in sends a password or a token.
Use the server's https address, or pass `--insecure` on a network you trust.

## Hand it to an agent {#hand-it-to-an-agent}

The server publishes the same steps as a page a coding agent can follow. Copy the sentence from
**connect an agent** on the web app's home page and paste it into Claude Code, Codex or another
agent:

```text
Set up Sibyl on this machine by following https://sibyl.example.com/agent
```

The agent installs the CLI, runs `sibyl setup <url> --yes`, passes the sign-in on to you, and checks
the result. When the web app and the API have different addresses, the page is at
`<api-url>/api/setup/agent.md`, and the web app shows that one.

## Check it: `sibyl doctor` {#doctor}

`sibyl doctor` checks the config, the server, your sign-in, a test write and the agent setup, and
says how to fix what fails. It exits 1 when a check fails, and 0 when there are only warnings.
`--append <file>` adds a short block about Sibyl to a `CLAUDE.md` or `AGENTS.md`.

The health and port checks use the active context, even when `-C` selects another one.

## Sign in {#sign-in}

```bash
sibyl auth login                          # the server in use here
sibyl auth login https://sibyl.example.com --context work
sibyl auth status
sibyl auth logout
```

The browser opens an approval page, and the command waits up to 10 minutes. On a machine without a
browser, add `--no-browser` and open the printed address on any other device.

`auth status` exits 1 when there is no valid login, so a script can use it as a check. `auth logout`
removes the login from this machine only; end the session itself in the web app.

- **With a password:** pass `--email` and `--password`. `sibyl auth local-signup` creates the first
  account on a new server. Later ones need an invitation, unless an administrator opened signups.
- **For automation:** set `SIBYL_AUTH_TOKEN` to an [API key](./organizations.md#api-keys), together
  with `SIBYL_API_URL`.
- **When single sign-on is down:** a server may allow password login in an emergency. Give the
  reason with `--break-glass-reason`; the server records it.

Logins are kept in `~/.sibyl/auth.json`.

## Contexts {#contexts}

A context is a name for a server, an organization and a default project. You need one only when you
use several servers or organizations.

```bash
sibyl config context create work --server https://sibyl.example.com --org acme
sibyl config context use work             # every command, in every terminal
sibyl -C work task list                   # one command
sibyl config context link work            # everything below this directory
sibyl config context                      # which one is in use here
```

The CLI takes the first of these that is set:

1. `--context` or `-C`
2. `SIBYL_CONTEXT`
3. `SIBYL_API_URL` together with `SIBYL_AUTH_TOKEN`
4. The context or [project](./projects.md#link-a-directory) this directory is linked to
5. The active context
6. `SIBYL_API_URL` alone, then `url` under `[server]` in the config file
7. `http://localhost:3334`

`sibyl auth login`, `status` and `logout` look at 4 and 5 before 3. A name that does not exist stops
the command, so a typo cannot send a write to the wrong server. Only the commands that repair this,
`setup`, `doctor` and `config`, warn and go on.

`sibyl config context update` changes one value, and `sibyl config context delete` removes a context
without asking. Contexts live in `~/.sibyl/config.toml`, which you can also edit.

## Skill {#skill}

The Sibyl skill teaches a coding agent to look things up before it works and to save what it learns.
[Skills and Hooks](../guide/skills.md) explains what it and the hook do. `sibyl setup` installs it.
The installed file is short and sends the agent to `sibyl skill get`, which comes with the CLI, so
upgrading the CLI also upgrades the guidance.

```bash
sibyl skill install                       # ~/.claude, ~/.codex and ~/.agents
sibyl skill list
sibyl skill get core
```

A skill folder that is a symlink is skipped unless you pass `--force`.

## Update {#update}

```bash
sibyl update --check
sibyl update
```

`sibyl update` brings the CLI, the server that [`sibyl up`](./server.md#up) started on this machine,
and the skill and hook up to date. It shows the changes and asks first. With a Homebrew install, run
`brew upgrade hyperb1iss/tap/sibyl` for the CLI, then `sibyl update` for the rest.

- Only a running server that is older than the CLI is upgraded. A stopped one is left alone, and so
  is a server on another machine.
- The new images are downloaded before anything restarts. If they do not start, nothing is rolled
  back, so look at the server's logs.
- A new major version of the SurrealDB database is never installed for you, because it cannot be
  undone. `sibyl update` prints [the command to run](./server.md#move-from-surrealdb-3-to-4).
- In a source checkout, run `git pull` and `moon run install-dev` instead.
