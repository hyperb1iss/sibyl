---
title: MCP Setup
description: Connecting Claude Code, Cursor, Claude Desktop and other MCP clients to Sibyl
---

# MCP Setup

MCP (the Model Context Protocol) is an open standard that lets an AI client call tools on a server.
Sibyl serves it at `/mcp`. Use this page for clients that only speak MCP. An agent that can run
shell commands does not need it: [`sibyl setup`](../cli/setup.md) signs the `sibyl` CLI in and
installs the skill that teaches the agent to use it.

A client can identify itself in two ways:

- **Browser sign-in (OAuth).** Give the client only the server's address. It opens the browser, you
  sign in to Sibyl and approve it. Use this when the client supports it.
- **An API key** in the request headers. Use this for clients without a browser and for automation.

## Create The Key

Skip this section if your client signs in through the browser.

```bash
sibyl auth api-key create --name "mcp-client" --scopes mcp
```

The key is shown once. The `mcp` scope lets the client read and write. For a client that should only
read, use `--scopes mcp,api:read`.

Limit the key when the client should reach only one project:

```bash
sibyl auth api-key create --name "project-agent" \
  --scopes mcp \
  --projects proj_abc123
```

## Shared HTTP Configuration

Many MCP clients read a JSON file in this shape. A local server is at `http://localhost:3334/mcp`;
for a remote server, use its own address, such as `https://sibyl.example.com/mcp`:

```json
{
  "mcpServers": {
    "sibyl": {
      "type": "http",
      "url": "http://localhost:3334/mcp",
      "headers": {
        "Authorization": "Bearer sk_live_replace_me"
      }
    }
  }
}
```

For browser sign-in, leave out `headers`. Keep a real key out of committed files: use your client's
secret store, an environment variable if the client expands them, or an ignored config file.

## Claude Code

Add the server from a terminal:

```bash
# Browser sign-in: afterwards run /mcp in Claude Code and choose sibyl
claude mcp add --transport http sibyl http://localhost:3334/mcp

# API key
claude mcp add --transport http sibyl http://localhost:3334/mcp \
  --header "Authorization: Bearer sk_live_replace_me"
```

To share the setup with a repository, put the JSON above in `.mcp.json` at its root and write the
header as `Bearer ${SIBYL_API_KEY}`. Claude Code fills in the variable from each person's
environment.

Claude Code can run shell commands, so the CLI and skill usually suit it better than MCP. If you do
use MCP, tell the agent when to use the tools:

```md
Search Sibyl before non-trivial work, capture durable gotchas after solving them, and keep task
state current when work spans multiple steps.
```

## Cursor

Add the shared configuration in Cursor's MCP settings, then restart the server from the same
settings.

## Claude Desktop

Claude Desktop reaches remote servers through **connectors**, not through its local config file.
Open Settings, Connectors, add a custom connector, and enter your server's `/mcp` address. Then sign
in to Sibyl in the browser when Claude asks.

Claude connects from Anthropic's servers and not from your computer, so the address must be
reachable from the public internet over HTTPS. A Sibyl server on `localhost` or a private network
cannot be used this way. See
[Claude's connector guide](https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp).

## Verify

A connected client lists 13 Sibyl tools and the `sibyl://health` and `sibyl://stats` resources. Ask
it to search Sibyl for something you know is there. If that fails:

- **The client cannot connect:** open `http://localhost:3334/api/health` (or the same path on your
  server) from the same machine.
- **The key is refused:** check that it starts with `sk_live_` or `sk_test_`, has the `mcp` scope,
  and is not revoked in Settings, Security, API Keys.
- **A tool reports that a project is required:** name one, or ask for every project. See
  [Name a Project](../guide/claude-code.md#name-a-project).

[MCP Configuration](../guide/mcp-configuration.md) covers the server side: sign-in modes, key
scopes, proxies and running several instances.
