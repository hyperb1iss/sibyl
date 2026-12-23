# MCP Tool: logs

Returns recent log entries from the Sibyl server, so an agent can debug the server without a shell
on its host.

Only a **server administrator** can call it, because the entries are the whole server's. To read the
same entries as a person, run `sibyl logs tail`.

## Input Schema

```typescript
interface LogsInput {
  limit?: number; // 1 to 500 entries, default 50
  service?: string; // Part of Sibyl that wrote the entry, e.g. "api"
  level?: string; // debug, info, warning, or error
}
```

`level` matches exactly. Asking for `warning` does not include errors.

## Response Schema

A list of entries, newest last:

```typescript
interface LogEntry {
  timestamp: string; // The server's local time, without a time zone
  service: string;
  level: string;
  event: string; // What happened
  context: Record<string, any>; // Details
}
```

## What It Can See

The server keeps its last 1,000 entries in memory. A restart empties them, and older entries are
only in the server's own log output.

Each server process keeps its own entries, and you get those of the process that answers. By default
background jobs run inside the server, so their entries are included, with service `api`. If your
deployment runs a separate worker, read its logs on its host.

Debug entries exist only when the server runs with `SIBYL_LOG_LEVEL=DEBUG`.

## Examples

The last 50 entries:

```json
{
  "name": "logs",
  "arguments": {}
}
```

Recent errors:

```json
{
  "name": "logs",
  "arguments": { "level": "error", "limit": 100 }
}
```

## Over REST

`GET /api/logs` takes the same three parameters and returns the same list. `GET /api/logs/stats`
says how full the buffer is. Both need a server administrator too, which is a different role from
organization owner. See [Authorization](./auth-authorization.md).

The WebSocket at `/api/logs/stream` sends entries as they are written. It accepts an
`Authorization: Bearer` header or the `sibyl_access_token` cookie, never a credential in the URL.

## Errors

| Message                                        | What to do                                    |
| ---------------------------------------------- | --------------------------------------------- |
| `Server administrator required for log access` | Use the credentials of a server administrator |
| `Organization context required`                | Sign in to an organization first              |

## Related

- [Monitoring](../deployment/monitoring.md) - Health checks, metrics, and logs in production
- [auth-authorization.md](./auth-authorization.md) - Roles
