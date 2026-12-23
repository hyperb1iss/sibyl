# Authentication: JWT Sessions

How people sign in to Sibyl, and how browsers, command-line tools, and MCP clients keep that sign-in
working. For scripts and CI, use an [API key](./auth-api-keys.md) instead.

## Overview

Signing in creates a **session** on the server and gives the client two tokens for it. Both are JSON
Web Tokens (JWTs), signed by the server:

- The **access token** goes with every request. It lasts 60 minutes by default.
- The **refresh token** gets a new access token when the old one expires. It lasts 30 days by
  default.

| Way to sign in        | Who it is for                                                                    |
| --------------------- | -------------------------------------------------------------------------------- |
| Email and password    | Development servers, and servers that turn it on with `SIBYL_LOCAL_AUTH_ENABLED` |
| GitHub                | Servers with a GitHub OAuth app configured                                       |
| Single sign-on (OIDC) | Organizations with their own identity provider                                   |
| Device login          | Command-line tools. `sibyl auth login` uses it                                   |
| MCP OAuth             | MCP clients that open a browser to sign in                                       |

`GET /api/auth/providers` needs no credential and says which of these a server offers:

```json
{
  "local_auth_enabled": false,
  "break_glass_enabled": false,
  "providers": [{ "name": "okta", "label": "Okta", "login_url": "/api/auth/oidc/okta/login" }]
}
```

## Sending the Access Token

**In a header**, for API clients and tools:

```
Authorization: Bearer eyJhbGciOiJIUzI1NiIs...
```

**In a cookie**, for browsers. Signing in sets `sibyl_access_token` and `sibyl_refresh_token` as
HTTP-only, `SameSite=Lax` cookies, and the browser sends them without any client code. The cookies
are marked `Secure` in production and whenever the server's address is `https`.

If a request carries both, the header wins.

## Token Types

### Access Token

```json
{
  "sub": "user_uuid",
  "org": "org_uuid",
  "sid": "session_uuid",
  "typ": "access",
  "iat": 1704067200,
  "exp": 1704070800
}
```

| Claim   | Meaning                                                                      |
| ------- | ---------------------------------------------------------------------------- |
| `sub`   | User ID                                                                      |
| `org`   | The organization this session works in                                       |
| `sid`   | Session ID                                                                   |
| `scope` | `mcp`, on tokens from device login and MCP OAuth                             |
| `amr`   | `["oidc"]`, on tokens from single sign-on, along with `idp` for the provider |

The token carries no role. The server looks up the caller's role on every request, so a role change
takes effect at once.

### Refresh Token

A refresh token has the same `sub`, `org`, and `sid` claims, `"typ": "refresh"`, and a unique `jti`.
Only `POST /api/auth/refresh` accepts it.

## Configuration

| Variable                            | Default                                                  | Notes                                                  |
| ----------------------------------- | -------------------------------------------------------- | ------------------------------------------------------ |
| `SIBYL_JWT_SECRET`                  | Generated and kept in `~/.sibyl/jwt.key` for development | Required in production, at least 32 bytes              |
| `SIBYL_JWT_ALGORITHM`               | `HS256`                                                  |                                                        |
| `SIBYL_ACCESS_TOKEN_EXPIRE_MINUTES` | 60                                                       | 5 to 1440                                              |
| `SIBYL_REFRESH_TOKEN_EXPIRE_DAYS`   | 30                                                       | 1 to 365                                               |
| `SIBYL_LOCAL_AUTH_ENABLED`          | On in development, off elsewhere                         | Allows email and password sign-in                      |
| `SIBYL_PUBLIC_SIGNUPS_ENABLED`      | Off                                                      | Lets anyone who can reach the server create an account |

Changing `SIBYL_JWT_SECRET` signs everyone out.

## Auth Endpoints

### Local Signup

```http
POST /api/auth/local/signup
```

| Field          | Required | Description                                                         |
| -------------- | -------- | ------------------------------------------------------------------- |
| `email`        | Yes      | Up to 255 characters                                                |
| `password`     | Yes      | 8 to 1024 characters                                                |
| `name`         | Yes      | Up to 255 characters                                                |
| `invite_token` | No       | Token from an organization invitation                               |
| `redirect`     | No       | Page to open afterwards. The response is then a 302 instead of JSON |

The body can be JSON or a submitted form. The new user gets a personal organization, and the first
user on a server becomes its administrator.

**Response:** `201 Created`, and both cookies are set.

```json
{
  "user": {
    "id": "user_uuid",
    "email": "user@example.com",
    "name": "User Name"
  },
  "organization": {
    "id": "org_uuid",
    "name": "My Org",
    "slug": "my-org"
  },
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
  "expires_in": 3600
}
```

| Status | Code                  | Cause                                                                                    |
| ------ | --------------------- | ---------------------------------------------------------------------------------------- |
| 403    | `local_auth_disabled` | Email and password sign-in is off                                                        |
| 403    | `signup_disabled`     | Public signup is off, the server is already set up, and there is no valid `invite_token` |
| 409    | `conflict`            | The email already has an account                                                         |

### Local Login

```http
POST /api/auth/local/login
```

```json
{
  "email": "user@example.com",
  "password": "secure-password"
}
```

**Response:** `200 OK` with the same body and cookies as signup. Wrong credentials return 401.

This endpoint accepts five requests a minute. On a server that uses password sign-in only as an
emergency route around single sign-on, the body also needs `break_glass_reason` (up to 512
characters). See [Break-Glass Access](../admin/break-glass.md).

### GitHub OAuth

```http
GET /api/auth/github
```

Redirects the browser to GitHub. It takes no parameters. GitHub sends the browser back to
`/api/auth/github/callback`, which creates or finds the account, sets both cookies, and redirects to
the web app. The sign-in must finish within 10 minutes.

A server without `SIBYL_GITHUB_CLIENT_ID` and `SIBYL_GITHUB_CLIENT_SECRET` returns 500 here.

### OIDC (Enterprise SSO)

OpenID Connect providers are configured in the `SIBYL_OIDC` setting. Each provider is bound to one
organization by `organization_slug`, and signing in through it always lands in that organization.

| Method | Path                                 | Purpose                                                                         |
| ------ | ------------------------------------ | ------------------------------------------------------------------------------- |
| GET    | `/api/auth/oidc/{provider}/login`    | Start signing in. `redirect` or `next` names the page to open afterwards        |
| GET    | `/api/auth/oidc/{provider}/callback` | Where the provider returns the browser                                          |
| GET    | `/api/auth/oidc/{provider}/refresh`  | Renew the session without showing the provider's page. 404 unless it is enabled |

What to expect from an SSO session:

- **Accounts are created on first sign-in.** An existing Sibyl account with the same email is not
  linked to the SSO identity.
- **The provider decides the role, every time.** The role claim (`roles` by default) must contain
  `Sibyl.Owner`, `Sibyl.Admin`, or `Sibyl.Member`, or the same names in lowercase without the
  prefix. The highest one wins. A lower role than last time demotes the user, even the
  organization's last owner.
- **There is no refresh token.** The access cookie lasts `session_minutes` (default 60, 5 to 1440),
  and then the user signs in again. With `silent_refresh_enabled`, a client can renew it by opening
  `/api/auth/oidc/{provider}/refresh`. The web app does not do this yet.

| Status | Code                            | Cause                                                        |
| ------ | ------------------------------- | ------------------------------------------------------------ |
| 403    | `oidc_missing_role`             | The provider sent no role Sibyl recognizes                   |
| 503    | `oidc_organization_unavailable` | `organization_slug` names no organization, or a personal one |
| 404    | `oidc_silent_refresh_disabled`  | The refresh endpoint was called while silent refresh is off  |

Most failures during a browser sign-in return the user to `/login?error=<code>` in the web app.

Setup and operation are in the admin guides:

- [Installing Sibyl](../admin/installing.md): provider setup and the `SIBYL_OIDC` reference
- [Inviting Users](../admin/inviting-users.md): roles from the identity provider
- [Break-Glass Access](../admin/break-glass.md): signing in when the provider is down

### Device Login

Device login signs in a tool that has no browser of its own. It follows the OAuth device flow.

1. The tool calls `POST /api/auth/device`. Every field is optional:

   | Field         | Default | Description                                   |
   | ------------- | ------- | --------------------------------------------- |
   | `client_name` | -       | Shown to the user on the approval page        |
   | `scope`       | `mcp`   |                                               |
   | `interval`    | 5       | Seconds between polls, 1 to 60                |
   | `expires_in`  | 600     | Seconds until the request expires, 60 to 3600 |

   The response has `device_code`, `user_code`, `verification_uri`, `verification_uri_complete`,
   `expires_in`, and `interval`.

2. The tool shows the user `verification_uri_complete`. The user opens it, signs in, and approves.

3. The tool sends `device_code` to `POST /api/auth/device/token` every `interval` seconds. Until the
   user approves, the answer is status 400 with an OAuth error such as
   `{"error": "authorization_pending"}`. After approval it returns an access and a refresh token.

### Logout

```http
POST /api/auth/logout
```

Ends the session and clears both cookies. **Response:** `204 No Content`.

### Current User

```http
GET /api/auth/me
```

```json
{
  "user": {
    "id": "user_uuid",
    "kind": "user",
    "github_id": 12345,
    "email": "user@example.com",
    "name": "User Name",
    "avatar_url": "https://avatars.githubusercontent.com/u/12345",
    "is_admin": false,
    "sponsor_user_id": null
  },
  "organization": {
    "id": "org_uuid",
    "name": "My Org",
    "slug": "my-org"
  },
  "org_role": "owner",
  "handle": "user",
  "inbox": "@user"
}
```

`handle` and `inbox` are the user's address on [sibylnet](../guide/sibylnet.md). `PATCH` on the same
path updates the profile.

### Token Refresh

```http
POST /api/auth/refresh
```

```json
{
  "refresh_token": "eyJhbGciOiJIUzI1NiIs..."
}
```

A browser can send an empty request and let the `sibyl_refresh_token` cookie do the work.

**Response:**

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "Bearer",
  "expires_in": 3600
}
```

Every refresh replaces both tokens, and the old refresh token stops working. Store the new pair
before you make another request. A refused refresh returns 401 with `{"detail": "..."}`.

### Sessions

| Method | Path                                  | Purpose                           |
| ------ | ------------------------------------- | --------------------------------- |
| GET    | `/api/users/me/sessions`              | List where you are signed in      |
| DELETE | `/api/users/me/sessions/{session_id}` | End one session                   |
| DELETE | `/api/users/me/sessions`              | End every session except this one |

## Password Reset

### Request Reset

```http
POST /api/users/password/reset
```

```json
{
  "email": "user@example.com"
}
```

**Response:** `202 Accepted`

```json
{
  "message": "If an account exists, a reset email has been sent."
}
```

The answer is the same whether or not the account exists. The server sends at most one email per
account every two minutes, and the token in it works for 60 minutes. The server needs SMTP
configured to send it.

### Confirm Reset

```http
POST /api/users/password/reset/confirm
```

```json
{
  "token": "reset-token-from-email",
  "new_password": "new-secure-password"
}
```

**Response:** `204 No Content`. The new password must be 8 to 128 characters. A token that is
invalid, used, or expired returns 400.

### Change Password (Authenticated)

```http
POST /api/users/me/password
```

```json
{
  "current_password": "old-secure-password",
  "new_password": "new-secure-password"
}
```

**Response:** `204 No Content`

::: warning Changing a password does not sign anyone out

Neither a password change nor a reset ends existing sessions. If an account may be compromised, also
call `DELETE /api/users/me/sessions`, or press the equivalent button in the web app.

:::

## Organization Context

Every session works in one organization at a time, named by the token's `org` claim. Requests read
and write only that organization's data.

To work in another organization, switch the session:

```http
POST /api/orgs/{slug}/switch
```

The response holds the `organization` and a new `access_token` and `refresh_token` for it, and both
cookies are replaced. The caller must be a member of that organization. API keys cannot switch: each
one belongs to a single organization.

## MCP Authentication

`POST /mcp` accepts any of these in the `Authorization` header:

- an access token from a session, device login, or MCP OAuth
- an API key with the `mcp` scope

`SIBYL_MCP_AUTH_MODE` controls whether the server checks:

- `auto` (default): checks whenever a signing secret exists. A development server creates one for
  itself, so in practice `auto` always checks.
- `on`: always checks.
- `off`: accepts anyone. Production servers refuse to start with this setting.

### Signing In From an MCP Client

Sibyl is also an OAuth authorization server, so an MCP client that supports OAuth needs only the
server's URL. It finds the endpoints at `/.well-known/oauth-authorization-server`, registers itself,
and opens the browser. The user signs in, chooses an organization, and approves the client. The
client then holds an access token and a refresh token, both limited to the `mcp` scope.

## Error Responses

```json
{
  "error": "authentication_required",
  "message": "Not authenticated",
  "request_id": "req_a1b2c3d4e5f6",
  "remediation": "Run 'sibyl auth login' or set SIBYL_AUTH_TOKEN."
}
```

| Status | Error code                | Cause                                                              |
| ------ | ------------------------- | ------------------------------------------------------------------ |
| 401    | `authentication_required` | The token is missing, malformed, expired, or its session has ended |
| 401    | `authentication_required` | The account no longer exists                                       |
| 403    | `forbidden`               | The token names no organization, or the user is not a member of it |
| 404    | `not_found`               | The organization no longer exists                                  |

The server gives the same answer for every kind of bad token. On a 401, refresh once, and if that
fails ask the user to sign in again.

## Keeping Tokens Safe

- In a web app, leave the tokens in the HTTP-only cookies. Script on the page can read anything in
  `localStorage`.
- In a native app, use the system's secure storage, such as Keychain or Keystore.

## Related

- [auth-api-keys.md](./auth-api-keys.md) - API key authentication
- [auth-authorization.md](./auth-authorization.md) - Roles and access
- [index.md](./index.md) - API overview
