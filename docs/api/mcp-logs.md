# MCP Tool: logs

Returns recent log entries from the Sibyl server, so an agent can find out why something failed
without a shell on its host. Only an **administrator of the server** can call it.

```json
{
  "name": "logs",
  "arguments": { "level": "error", "limit": 100 }
}
```

## Arguments

```typescript
interface LogsInput {
  limit?: number; // 1 to 500 entries, default 50
  service?: string; // Part of Sibyl that wrote the entry, e.g. "api"
  level?: string; // debug, info, warning, or error
}
```

`level` matches exactly. Asking for `warning` does not include errors.

## Result

A list of entries, newest last. In `structuredContent` it is under `result`:

```typescript
interface LogEntry {
  timestamp: string; // The server's local time, without a time zone
  service: string;
  level: string;
  event: string; // What happened
  context: Record<string, any>; // Details
}
```

- The entries are the whole server's, not only your organization's. That is why the tool needs a
  server administrator.
- The server keeps its last 1,000 entries in memory. A restart empties them. For older entries, read
  [the server's own log output](../deployment/monitoring.md).
- Each server process keeps its own entries, and you get those of the process that answers. By
  default background jobs run inside the server, so their entries are included, with service `api`.
  If your deployment runs a separate worker, read its logs on its host.
- Debug entries exist only when the server runs with `SIBYL_LOG_LEVEL=DEBUG`.

## Over REST

`GET /api/logs` takes the same three parameters and returns the same list. `GET /api/logs/stats`
says how full the buffer is, and the WebSocket at `/api/logs/stream` sends entries as they are
written. It accepts an `Authorization: Bearer` header or the `sibyl_access_token` cookie, never a
credential in the URL. When the session ends, the stream closes with code 1008.

All three, and `sibyl logs tail`, which uses them, also need an administrator of the server. That is
[a different thing](./auth-authorization.md#organization-roles) from an organization owner: an owner
who is not one gets `403`.

## Errors

| [Reason](./index.md#errors-over-mcp)                                   | What to do                                                  |
| ---------------------------------------------------------------------- | ----------------------------------------------------------- |
| `Server administrator required for log access`                         | Use the credentials of a server administrator               |
| `Reading the server's log needs a session or an unrestricted API key.` | Use a key that is bound to no projects and no memory spaces |
| `Organization context required`                                        | Sign in to an organization first                            |
