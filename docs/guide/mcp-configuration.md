---
title: MCP Configuration
description: Sign-in modes, key scopes, proxies and scaling for Sibyl's MCP endpoint
---

# MCP Configuration

This page is for the person who runs a Sibyl server. It covers the server side of MCP: how clients
prove who they are, what an API key may do, and what a proxy or load balancer needs. To connect a
client, see [MCP Setup](../users/mcp-setup.md). For the tools, see [Agents & MCP](./claude-code.md).

## Server Architecture

One process serves the REST API, the MCP endpoint and live updates on the same port:

```mermaid
flowchart LR
    APP{{"sibyld · port 3334"}}
    API["REST API"]
    MCP["MCP endpoint"]
    WS["WebSocket · live updates"]
    APP -->|"/api/*"| API
    APP -->|"/mcp"| MCP
    APP -->|"/api/ws"| WS
```

MCP needs no separate setup. When the server runs, clients can reach MCP at `/mcp`, for example
`http://localhost:3334/mcp`. The endpoint uses streamable HTTP and accepts only POST; `GET` and
`DELETE` return 405.

::: warning Standard input is not a working transport

`sibyld serve -t stdio` starts an MCP server on standard input and output, but every tool call fails
with "Organization context required", because the tools read the caller's identity from the HTTP
request. Use the HTTP endpoint.

:::

## Authentication Modes

`SIBYL_MCP_AUTH_MODE` decides whether `/mcp` asks for a credential:

| Value              | Effect                                                                                               |
| ------------------ | ---------------------------------------------------------------------------------------------------- |
| `auto` _(default)_ | Required when `SIBYL_JWT_SECRET` is set. A development server generates one, so it applies there too |
| `on`               | Always required                                                                                      |
| `off`              | Not required. A production server refuses to start with this value                                   |

Leave this on `auto`. With `off`, clients connect, but every tool call fails with "Organization
context required", because Sibyl cannot tell which organization an anonymous caller belongs to.

## OAuth Flow

A client without an API key signs in through the browser. Sibyl is its own OAuth 2.0 authorization
server:

1. The MCP client opens Sibyl's sign-in page in the browser.
2. The user signs in through the organization's identity provider, or with a password if the server
   [allows password sign-in](../users/login.md#local-sign-in-default). A browser that already has a
   Sibyl session skips this step.
3. The user approves or denies the client by name.
4. The user picks an organization if they belong to more than one.
5. The client receives an access token and uses it for MCP requests.

### OAuth Endpoints

| Endpoint                                  | Purpose                                      |
| ----------------------------------------- | -------------------------------------------- |
| `/.well-known/oauth-protected-resource/*` | Tells the client where to sign in            |
| `/.well-known/oauth-authorization-server` | Authorization server metadata                |
| `/authorize`, `/token`, `/register`       | Authorization, token exchange, client signup |
| `/_oauth/login`                           | Sign-in and approval pages                   |
| `/_oauth/org`                             | Organization selection                       |
| `/mcp`                                    | The MCP endpoint                             |

The API serves all of these at the site root. A reverse proxy in front of Sibyl must send every one
of them to the API, as well as `/api`.

## API Scopes

An API key carries one or more scopes:

| Scopes          | MCP tools      | REST API                    |
| --------------- | -------------- | --------------------------- |
| `mcp`           | Read and write | None                        |
| `mcp,api:read`  | Read only      | `GET`, `HEAD` and `OPTIONS` |
| `mcp,api:write` | Read and write | Read and write              |
| `api:read`      | None           | `GET`, `HEAD` and `OPTIONS` |
| `api:write`     | None           | Read and write              |

A key with only `mcp` can use every tool. As soon as a key also names a REST scope, it needs
`api:write` for the MCP tools that write.

```bash
# An agent that reads and writes over MCP
sibyl auth api-key create --name "agent" --scopes mcp

# An agent that may only read
sibyl auth api-key create --name "reader" --scopes mcp,api:read

# A key that expires
sibyl auth api-key create --name "temporary" --scopes mcp --expires-days 30
```

`--projects` and `--memory-spaces` limit a key further. See [API Keys](../api/auth-api-keys.md).

## Environment Variables

These settings affect the MCP endpoint. [Environment Variables](../deployment/environment.md) lists
the rest.

| Variable                            | Default                 | Description                                       |
| ----------------------------------- | ----------------------- | ------------------------------------------------- |
| `SIBYL_SERVER_HOST`                 | `localhost`             | Address to listen on                              |
| `SIBYL_SERVER_PORT`                 | `3334`                  | Port to listen on                                 |
| `SIBYL_PUBLIC_URL`                  | `http://localhost:3337` | Address people use for the web app                |
| `SIBYL_SERVER_URL`                  | derived                 | Public address of the API and MCP, behind a proxy |
| `SIBYL_SERVER_NAME`                 | `sibyl`                 | Server name shown to MCP clients                  |
| `SIBYL_JWT_SECRET`                  | -                       | Signs access tokens; required in production       |
| `SIBYL_ACCESS_TOKEN_EXPIRE_MINUTES` | `60`                    | Lifetime of an access token                       |
| `SIBYL_MCP_AUTH_MODE`               | `auto`                  | `auto`, `on` or `off`                             |

### Behind a Proxy

To block DNS rebinding attacks, Sibyl checks the `Host` and `Origin` headers of MCP requests. It
accepts loopback addresses, the address it listens on, `SIBYL_SERVER_URL`, and the web app's
address. When a proxy forwards requests with the public host name, set `SIBYL_SERVER_URL` to that
public address, for example `https://sibyl.example.com`.

## Load Balancing

Sibyl keeps no MCP session. Each request carries its own credential, the server issues no
`Mcp-Session-Id`, and any instance can answer any request. A plain round-robin load balancer works,
with no session affinity:

```nginx
upstream sibyl {
    server sibyl1:3334;
    server sibyl2:3334;
}
```

Point every instance at the same SurrealDB server, and use Redis or Valkey for
[coordination](../deployment/environment.md#redis-valkey-coordination).

Clients on the 2026-07-28 MCP protocol and clients on the earlier `initialize` handshake can both
connect.

## Monitoring

```bash
# Is the server up, and is it ready for traffic?
curl http://localhost:3334/api/health
curl http://localhost:3334/api/health/ready

# Prometheus metrics
curl -H "Authorization: Bearer $SIBYL_METRICS_SCRAPE_TOKEN" http://localhost:3334/metrics
```

`/metrics` needs the token set in `SIBYL_METRICS_SCRAPE_TOKEN`; without a match it returns 404. A
development server also answers requests from the same machine. See
[Monitoring](../deployment/monitoring.md).

MCP clients can read `sibyl://health` and `sibyl://stats`.

## Troubleshooting

| Symptom                                 | What to check                                                                                    |
| --------------------------------------- | ------------------------------------------------------------------------------------------------ |
| Connection refused                      | The server is running, and port 3334 is reachable from the client                                |
| 401 or 403 from `/mcp`                  | The key is valid, unexpired, and has the `mcp` scope                                             |
| "Organization context required"         | The request carried no credential; authentication is `off`, or the server runs on standard input |
| Host or origin refused behind a proxy   | `SIBYL_SERVER_URL` matches the public address                                                    |
| Sign-in page answers 404 behind a proxy | The proxy sends the [OAuth endpoints](#oauth-endpoints) to the API                               |
| "Local sign-in is disabled"             | [Password sign-in on a Docker install](../users/login.md#password-sign-in-on-a-docker-install)   |
| Slow responses                          | SurrealDB latency, and whether the embedding provider is reachable                               |

## Next Steps

- [MCP Setup](../users/mcp-setup.md): connect a client
- [Agents & MCP](./claude-code.md): what each tool does
- [Multi-Tenancy](./multi-tenancy.md): how organizations are kept apart
