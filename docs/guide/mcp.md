---
title: Connect an MCP Client
description: Give Claude Code, Cursor, Claude Desktop or any other MCP client access to Sibyl
---

# Connect an MCP Client

This page connects an AI client to Sibyl over MCP, the Model Context Protocol, so that it can call
Sibyl's tools. The second half is for the person who runs the server, and covers
[sign-in, key scopes and proxies](#for-server-administrators).

::: tip Can your agent run shell commands?

Then use the `sibyl` command line tool instead: [`sibyl setup`](./quick-start.md) connects it, with
no configuration for each client. Claude Code, Codex and Cursor can all do that. MCP is for clients
without a shell, and for people who prefer tool calls.

:::

## Before you start

Your client needs two things:

1. **The address**, which is your server's address followed by `/mcp`. For a team server that is
   `https://sibyl.example.com/mcp`, and for one on your own computer `http://localhost:3334/mcp`.
2. **A way to sign in**, one of two:
   - **The browser.** Give the client only the address. It opens Sibyl in your browser, where you
     sign in and approve it.
   - **An [API key](#create-an-api-key)**, for a client that cannot open a browser.

## Claude Code

Add your server:

```bash
claude mcp add --transport http sibyl https://sibyl.example.com/mcp
```

Then type `/mcp` in Claude Code, choose `sibyl`, and follow the sign-in in your browser. With an API
key, send the key instead:

```bash
claude mcp add --transport http sibyl http://localhost:3334/mcp \
  --header "Authorization: Bearer sk_live_replace_me"
```

This applies to you, in the current directory. Add `--scope user` for all your projects. To share
the connection with everyone who works in a repository, put it in `.mcp.json` at the root:

```json
{
  "mcpServers": {
    "sibyl": {
      "type": "http",
      "url": "https://sibyl.example.com/mcp",
      "headers": { "Authorization": "Bearer ${SIBYL_API_KEY}" }
    }
  }
}
```

Claude Code fills in `SIBYL_API_KEY` from each person's environment. Leave out `headers` if everyone
signs in through the browser.

## Cursor

Put this in `~/.cursor/mcp.json` for all your projects, or in `.cursor/mcp.json` in one:

```json
{
  "mcpServers": {
    "sibyl": {
      "url": "http://localhost:3334/mcp",
      "headers": { "Authorization": "Bearer ${env:SIBYL_API_KEY}" }
    }
  }
}
```

Cursor reads the key from the environment variable `SIBYL_API_KEY`. Leave out `headers` to sign in
through the browser instead.

## Claude Desktop

Claude Desktop reaches Sibyl through a custom **connector**. Claude connects from Anthropic's
servers and not from your computer, so this works only for a server that the public internet can
reach over HTTPS. A server on `localhost` or a private network cannot be used.

1. Open the connectors page in Claude's settings, choose **Add**, then **Add custom connector**.
2. Enter the address, such as `https://sibyl.example.com/mcp`, and continue with OAuth as the
   sign-in method.
3. Sign in to Sibyl in your browser and approve Claude.

On Team and Enterprise plans, an owner adds the connector for the organization first, and members
then connect to it. See
[Claude's connector guide](https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp).

## Other clients

Any client that speaks MCP over streamable HTTP works, with the 2026-07-28 version of the protocol
or an earlier one. Give it the address, and, if it cannot open a browser, the header
`Authorization: Bearer <key>`. For Codex:

```bash
codex mcp add sibyl --url http://localhost:3334/mcp --bearer-token-env-var SIBYL_API_KEY
```

## Create an API key

Only an owner or admin of the organization can create a key. On a server of your own, that is you:

```bash
sibyl auth api-key create --name "cursor" --scopes mcp
```

The key is in the `api_key` field of the output, and is shown only this once. Keep it out of files
you commit. The web app creates the same kind of key, under Settings, Security, API Keys.

Such a key can read and write everything you can, over MCP only. To allow less:

| To let the client          | Use                               |
| -------------------------- | --------------------------------- |
| Only read                  | `--scopes mcp,api:read`           |
| Reach only some projects   | `--projects project_a1b2c3d4e5f6` |
| Connect for a limited time | `--expires-days 30`               |

A client limited to some projects still reads your private memories.
[Limit What an Agent Can Read](./sharing-memory.md#limit-what-an-agent-or-a-script-can-read) shows
how to keep them out.

If you are a member and your client cannot open a browser, create a [bot account](./bot-accounts.md)
and give the client the bot's key.

## Check that it works

The client should list the tools of `sibyl`, such as `context` and `remember`. Then ask it for
something you have saved:

```text
Use the Sibyl search tool, across all my projects, to find what we know about token refresh.
```

When a client connects, the server tells it how to work with Sibyl: find the project, ask before
starting, read a memory in full, and choose who can read what it saves. Not every client hands that
on to its model, and no client calls the tools by itself in every session. So add a few lines to the
[instruction file](./skills.md#the-instruction-block) it reads, or to its custom instructions:

```text
Before non-trivial work, call Sibyl's `context` tool with your goal and the project.
When something took effort to find out, save it with `remember`.
```

## The skill {#skill}

The server also offers one skill, `sibyl-tools`: a page of instructions that teaches the agent to
use the tools well. It covers finding the project, reading a memory in full, saving one so that it
is found again, correcting it, and taking a task from start to finish. The agent first sees only the
name and a short description. It loads the rest when a request fits, such as "what did we decide
about" or "remember this". The text is the same for everybody and contains none of your memories.

You install nothing, but the client has to support skills from MCP servers:

| Client                                | Loads the skill                                                                                       |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Claude Code                           | From version 2.1.332, or 2.1.347 if you added Sibyl as a connector on claude.ai                       |
| Claude on the web, desktop and mobile | In chats, through a [connector](#claude-desktop) on a paid plan. A new skill can take a day to appear |
| Any other client                      | If its documentation mentions the Skills extension for MCP. If not, the tools work as before          |

On Team and Enterprise plans, the organization may have to allow skills from MCP servers first.
Claude's documentation lists the
[plans, models and settings](https://code.claude.com/docs/en/mcp#requirements-for-skills-from-mcp-servers)
that support them.

To see that it works in Claude Code, type `/mcp`, choose `sibyl` and look for **View skills**. Then
type `/sibyl:sibyl-tools`, where the first part is the name you gave the server. In a Claude chat,
start a new conversation and ask Claude to use the `sibyl-tools` skill. Claude can ask for your
approval before it loads the skill, and again when an update of the server has changed it.

If the client does not load skills but lets you attach a resource, attach
`skill://sibyl-tools/SKILL.md`. It is the same text.

An agent that can run commands should use the [`sibyl` skill](./skills.md#the-skill) that
`sibyl setup` installs. It is a different one, and an agent can have both.

## The tools

| Tool                                                          | What it does                                                     | Project                          |
| ------------------------------------------------------------- | ---------------------------------------------------------------- | -------------------------------- |
| [`context`](../api/mcp-context.md)                            | Gathers what is known about a goal                               | Required, or `all_projects`      |
| [`search`](../api/mcp-search.md)                              | Finds memories and imported documents by meaning                 | Required, or `all_projects`      |
| [`remember`](../api/mcp-remember.md)                          | Saves one memory                                                 | Required                         |
| [`reflect`](../api/mcp-reflect.md)                            | Finds what is worth keeping in raw notes                         | Required to save, with `persist` |
| [`add`](../api/mcp-add.md)                                    | Creates a task, an epic or another kind of entry                 | Required, except to create one   |
| [`change_task`](../api/mcp-change-task.md)                    | Moves a task or an epic along, edits it, or hands it over        | Not needed; names it by ID       |
| [`analyze_tasks`](../api/mcp-change-task.md#analysis-actions) | Estimates, prioritizes, and finds tasks that wait for each other | Not needed; names an entry by ID |
| [`correct_memory`](../api/mcp-correct-memory.md)              | Revises, replaces, hides or restores a memory                    | Not needed; names it by ID       |
| [`cite`](../api/mcp-correct-memory.md#cite)                   | Says which memories helped, or misled                            | Not needed; names them by ID     |
| [`crawl_docs`](../api/mcp-crawl-docs.md)                      | Reads a documentation site                                       | Not needed                       |
| [`explore`](../api/mcp-explore.md)                            | Lists entries, or follows the links between them                 | Optional                         |
| [`expand_neighbors`](../api/mcp-traverse.md)                  | Fetches what is linked to entries you already have               | Optional                         |
| [`fetch_slice`](../api/mcp-traverse.md)                       | Reads part of one entry, with a citation to the whole            | Optional                         |
| [`synthesis_plan`](../api/mcp-synthesis.md)                   | Outlines a document from your memories, with sources             | Optional                         |
| [`synthesis_draft`](../api/mcp-synthesis.md)                  | The same, with the finished document                             | Optional                         |
| [`synthesis_verify`](../api/mcp-synthesis.md)                 | The same as the outline, with a check for missing sources        | Optional                         |
| [`read_messages`](../api/mcp-messages.md)                     | Reads what other people's agents wrote, or waits for an answer   | Not needed                       |
| [`send_message`](../api/mcp-messages.md)                      | Writes to another person's agents, or to a room                  | Optional                         |
| [`list_inboxes`](../api/mcp-messages.md)                      | Lists whom a message can be sent to                              | Not needed                       |
| [`logs`](../api/mcp-logs.md)                                  | Shows recent server logs, to server administrators only          | Not needed                       |

A project is named by its ID, which `explore(mode="list", types=["project"])` lists. To create one,
ask the agent, or use `sibyl project create` or the web app. What an agent saves over MCP is private
to you, unless the [project shares new memories](./sharing-memory.md).

### What a client knows about a tool {#hints}

Each tool has a title, and says whether it only reads, whether it may take something away, and
whether it reaches the internet. Some clients use that to decide when to ask you first.

| Tools                                                                                                                                                             | They say that they                                                                                                                                         |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `context`, `search`, `explore`, `expand_neighbors`, `fetch_slice`, `analyze_tasks`, `synthesis_plan`, `synthesis_verify`, `read_messages`, `list_inboxes`, `logs` | Only read                                                                                                                                                  |
| `send_message`                                                                                                                                                    | Write, and change nothing that is there                                                                                                                    |
| `synthesis_draft`                                                                                                                                                 | Can add a memory, with `remember`                                                                                                                          |
| `add`, `remember`, `reflect`                                                                                                                                      | Save, and can hide an older entry that the new one replaces                                                                                                |
| `cite`                                                                                                                                                            | Count what helped. The same rating again changes nothing                                                                                                   |
| `change_task`, `correct_memory`                                                                                                                                   | Can change or hide what is there                                                                                                                           |
| `crawl_docs`                                                                                                                                                      | Visits websites, and saves the pages that are new. A stored page stays as it is, even if it changed: [update a site](./sources.md#update-or-delete-a-site) |

`context` and `search` also count how often an entry is shown, which has a small effect on ranking.
The server doesn't enforce anything by these descriptions. What an agent may do depends on its
account and its key.

Two resources, `sibyl://health` and `sibyl://stats`, report the server's health and the size of the
graph. The third in the list is the text of [the skill](#skill).

## If the client reports an error

When a tool call is refused, the agent sees the reason after `Error executing tool`. If there is no
reason, the server itself failed, and its log says why.

| Message                                                          | What to do                                                                                         |
| ---------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| The client cannot connect                                        | Open `/api/health` on the same server in a browser. Check that the client's address ends in `/mcp` |
| 401, or "Authentication required"                                | Sign in again. For a key, check that it has the `mcp` scope and has not expired or been revoked    |
| "Method Not Allowed: this endpoint takes POST"                   | Choose streamable HTTP in the client, not SSE                                                      |
| "Memory retrieval reads one project."                            | Name a project, or ask the agent to use all projects                                               |
| "Project is required: pass `project=<id>`..."                    | Name a project when you save. You see this with any credential                                     |
| "API key is missing the scope required for this MCP write tool." | The key can only read. Create one with `--scopes mcp`                                              |
| "Project access denied: ..."                                     | The key is limited to other projects, or you have no access to this one                            |
| "... is locked by another writer; retry shortly"                 | Another agent is changing the same entry. Try again after a moment                                 |

## For server administrators

The server offers MCP at `/mcp`, on the same port as the REST API, with nothing extra to turn on.

### The public address and the proxy {#proxy}

Two things must be right before a client outside the server can sign in:

- **`SIBYL_PUBLIC_URL` is the address people use**, such as `https://sibyl.example.com`. Clients are
  sent there to sign in, and requests for any other host name are refused, which protects against
  DNS rebinding. If the API has an address of its own, set `SIBYL_SERVER_URL` to that one.
- **The proxy sends these paths to the API**, along with `/api`, and everything else to the web app:

| Path                                      | What it is for                                              |
| ----------------------------------------- | ----------------------------------------------------------- |
| `/mcp`                                    | The MCP endpoint. It accepts only POST                      |
| `/.well-known/oauth-protected-resource`   | Tells a client where to sign in. Include the paths below it |
| `/.well-known/oauth-authorization-server` | Describes the sign-in server                                |
| `/authorize`, `/token`, `/register`       | The OAuth sign-in itself                                    |
| `/_oauth`                                 | The sign-in, approval and organization pages                |

The [Ansible role](../deployment/ansible.md) does this for you. The Helm chart's default routes
leave out the `/.well-known`, `/authorize`, `/token` and `/register` paths, so add them as
[Kubernetes](../deployment/kubernetes.md) shows.

To check, ask for the first document a client reads. The addresses in the answer must be your public
one:

```console
$ curl https://sibyl.example.com/.well-known/oauth-protected-resource/mcp
{"resource":"https://sibyl.example.com/mcp","authorization_servers":["https://sibyl.example.com"],"scopes_supported":["mcp"],"bearer_methods_supported":["header"]}
```

### Browser sign-in

Sibyl is its own OAuth 2.0 authorization server, and clients register themselves. The user goes
through three steps:

1. Sign in the way the server allows, with a password or
   [single sign-on](../deployment/single-sign-on.md). A browser that is already signed in to Sibyl
   skips this step.
2. Approve the client by name.
3. Pick an organization, when they belong to several.

The client then gets an access token that lasts `SIBYL_ACCESS_TOKEN_EXPIRE_MINUTES`, 60 by default,
and can renew it without asking again.

A sign-in has to finish within 10 minutes, and the sign-in form accepts 10 attempts a minute. Bot
accounts cannot sign in this way; they use keys.

### Key scopes

| Scopes on the key | Over MCP         |
| ----------------- | ---------------- |
| `mcp`             | Read and write   |
| `mcp,api:read`    | Read only        |
| `mcp,api:write`   | Read and write   |
| Without `mcp`     | Refused with 401 |

A key's access is never wider than its owner's. [API Keys](../api/auth-api-keys.md) covers the REST
side, and limits to projects and memory spaces.

### Requiring sign-in

Leave `SIBYL_MCP_AUTH_MODE` on `auto`, its default. It asks every client to sign in as soon as
`SIBYL_JWT_SECRET` is set, and a development server creates that secret itself. `on` always asks.
With `off`, clients connect but every tool call fails, because Sibyl cannot tell whose memory to
read, and a production server refuses to start.

### More than one instance

Sibyl keeps no MCP session, so any instance can answer any request, and a load balancer needs no
session affinity. All instances need the same SurrealDB server, and Redis or Valkey for
[coordination](../deployment/environment.md#redis-valkey-coordination).

### Problems on the server side

| Message                                                                 | Cause                                                                                                              |
| ----------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| The sign-in page answers 404                                            | The proxy does not send every [path above](#proxy) to the API                                                      |
| "Organization context required. Authenticate with an org-scoped token." | The request had no credential, because `SIBYL_MCP_AUTH_MODE` is `off`                                              |
| "Password sign-in is disabled on this server. Use single sign-on."      | The server accepts only single sign-on                                                                             |
| "This server has no sign-in method for MCP clients."                    | Neither passwords nor single sign-on are set up. See [Authentication](../deployment/environment.md#authentication) |
| "Invalid or expired login request."                                     | The sign-in took longer than 10 minutes. Start it again from the client                                            |
| "Bot accounts cannot authorize MCP clients."                            | Give the client the bot's key                                                                                      |

For health checks and metrics, see [Monitoring](../deployment/monitoring.md).
