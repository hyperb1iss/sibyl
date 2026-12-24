# Sessions

A session is how a person stays signed in: in a browser, on the command line, or in an app you
build. Signing in returns two tokens, and this page shows how to get them, use them, and renew them.
For scripts and agents, use an [API key](./auth-api-keys.md) instead.

- The **access token** goes with every request. It lasts 60 minutes by default.
- The **refresh token** gets a new pair when the access token expires. It lasts 30 days by default.

## Sign In With a Password

```bash
SERVER=http://localhost:3334

curl -s "$SERVER/api/auth/local/login" \
  -H "Content-Type: application/json" \
  -d '{"email": "ada@example.com", "password": "a long password"}'
```

```http
POST /api/auth/local/login
```

Anyone with a local account can call it, five times a minute, when the server
[allows passwords](../deployment/environment.md#authentication).

```json
{
  "email": "ada@example.com",
  "password": "a long password"
}
```

**Response** (`200`), and both [cookies](#in-a-browser) are set:

```json
{
  "user": {
    "id": "4f4b1383-db51-4548-a2e7-b5d69a78d196",
    "email": "ada@example.com",
    "name": "Ada"
  },
  "organization": {
    "id": "158de1d8-fcde-4bdd-9803-14a12e7e5fd7",
    "slug": "storefront",
    "name": "Storefront"
  },
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
  "expires_in": 3600
}
```

Wrong credentials get `401` with the message `Invalid credentials`. On a server that keeps passwords
only for emergencies, the body also needs `break_glass_reason`, up to 512 characters. See
[Break-Glass Access](../admin/break-glass.md).

`GET /api/auth/providers` says which ways to sign in the server offers, and needs no credential. Its
answer names each single sign-on provider and the address that starts it:

```json
{
  "local_auth_enabled": false,
  "break_glass_enabled": false,
  "providers": [{ "name": "okta", "label": "Okta", "login_url": "/api/auth/oidc/okta/login" }]
}
```

## Use and Renew the Tokens

Send the access token in the header, `Authorization: Bearer <access_token>`. When it has expired,
trade the refresh token for a new pair:

```http
POST /api/auth/refresh
```

```json
{
  "refresh_token": "eyJhbGciOiJIUzI1NiIs..."
}
```

**Response** (`200`):

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "Bearer",
  "expires_in": 3600
}
```

**The old refresh token stops working**, so store the new pair before you make another request. A
refused refresh gets `401` with `{"detail": "..."}`, and the person has to sign in again. So on a
`401` from any other endpoint, refresh once, and if that fails, ask for a new sign-in. The server
gives the same answer for every kind of bad token.

### In a Browser

Signing in also sets `sibyl_access_token` and `sibyl_refresh_token` as HTTP-only, `SameSite=Lax`
cookies, which the browser sends by itself. They are marked `Secure` in production and whenever the
server's address is `https`. To refresh, send `POST /api/auth/refresh` with an empty body. If a
request has both a header and a cookie, the header wins.

Leave the tokens in those cookies. Any script on the page can read what you put in `localStorage`.
In a native app, use the system's secure storage, such as Keychain or Keystore.

## Other Ways to Sign In

### Create an Account

```http
POST /api/auth/local/signup
```

Creates a local account and signs in. The first account on a server becomes its administrator, and
every account gets a personal organization. After the first, the caller needs an
[invitation](../admin/inviting-users.md), unless the server allows public signup.

```json
{
  "email": "ada@example.com",
  "password": "a long password",
  "name": "Ada",
  "invite_token": "token-from-the-invitation-link"
}
```

`password` takes 8 to 1024 characters. The body can also be a submitted form, and `redirect` names a
page to open afterwards, which makes the answer a `302`. Otherwise the response is `201` with the
same body and cookies as signing in.

| Status | Code                  | Cause                                                      |
| ------ | --------------------- | ---------------------------------------------------------- |
| 403    | `local_auth_disabled` | The server does not take passwords                         |
| 403    | `signup_disabled`     | Public signup is off, and there is no valid `invite_token` |
| 409    | `conflict`            | The email already has an account                           |

### GitHub and Single Sign-On

Open one of these in the person's browser. The browser comes back signed in, with the cookies set:

| Method | Path                                | Purpose                                                                           |
| ------ | ----------------------------------- | --------------------------------------------------------------------------------- |
| GET    | `/api/auth/github`                  | Sign in with GitHub. Returns 500 on a server with no GitHub app configured        |
| GET    | `/api/auth/oidc/{provider}/login`   | Sign in with the company's provider. `redirect` or `next` names the page to open  |
| GET    | `/api/auth/oidc/{provider}/refresh` | Renew that sign-in without a prompt. 404 `oidc_silent_refresh_disabled` unless on |

The person has 10 minutes to finish. If it fails, the browser returns to `/login?error=<code>` in
the web app. A single sign-on session has **no refresh token**: when the access cookie expires, the
person signs in again. [Single Sign-On](../deployment/single-sign-on.md) covers setup, roles, and
error codes.

### Device Login

Device login signs in a tool that has no browser of its own. `sibyl auth login` uses it. It follows
the OAuth device flow:

1. **Ask for a code.** The tool calls `POST /api/auth/device`. It can send `client_name`, which the
   approval page shows, `expires_in` (60 to 3600 seconds, default 600), `interval` (1 to 60 seconds,
   default 5), and `scope` (default `mcp`).

   ```bash
   curl -s "$SERVER/api/auth/device" \
     -H "Content-Type: application/json" \
     -d '{"client_name": "storefront-cli"}'
   ```

   The answer has `device_code`, `user_code`, `verification_uri`, `verification_uri_complete`,
   `expires_in`, and `interval`.

2. **Send the person there.** They open `verification_uri_complete`, sign in, and approve.

3. **Wait.** The tool sends `{"device_code": "..."}` to `POST /api/auth/device/token` every
   `interval` seconds. Until the person approves, it gets `400` with an OAuth error such as
   `{"error": "authorization_pending"}`. After that, it gets an access and a refresh token.

MCP clients use a sign-in of their own. See
[Connect an MCP Client](../guide/mcp.md#browser-sign-in).

## Who Is Signed In

```http
GET /api/auth/me
```

Any credential can call it, and an API key needs `api:read` or `api:write`.

**Response** (`200`):

```json
{
  "user": {
    "id": "4f4b1383-db51-4548-a2e7-b5d69a78d196",
    "github_id": null,
    "email": "ada@example.com",
    "name": "Ada",
    "avatar_url": null,
    "is_admin": true,
    "kind": "user",
    "sponsor_user_id": null
  },
  "organization": {
    "id": "158de1d8-fcde-4bdd-9803-14a12e7e5fd7",
    "slug": "storefront",
    "name": "Storefront"
  },
  "org_role": "owner",
  "handle": "ada",
  "inbox": "@ada"
}
```

- `is_admin` is about the server, and `org_role` about the organization.
- `kind` is `user`, or `service` for a bot. A bot has a `sponsor_user_id`.
- `handle` and `inbox` are the address on [sibylnet](../guide/sibylnet.md).

`PATCH` on the same path changes the profile.

## Switch Organizations

Every session works in one organization at a time. To work in another one that you belong to:

```http
POST /api/orgs/{slug}/switch
```

The answer has the `organization` and a new `access_token` and `refresh_token` for it, and both
cookies are replaced. An API key cannot switch, because it belongs to one organization.

## End a Session

| Method | Path                                  | Purpose                                                          |
| ------ | ------------------------------------- | ---------------------------------------------------------------- |
| POST   | `/api/auth/logout`                    | End this session and clear both cookies. Returns `204`           |
| GET    | `/api/users/me/sessions`              | List where you are signed in                                     |
| DELETE | `/api/users/me/sessions/{session_id}` | End one session. Returns `204`                                   |
| DELETE | `/api/users/me/sessions`              | End every session except this one. Returns how many as `revoked` |

## Change or Reset a Password

A change ends every session except the one that made it. A reset ends them all, so sign in again
afterward. Both also end a device or MCP sign-in that you approved and the tool has not finished.
Neither one ends an API key: if someone else may have used the account, also
[revoke its keys](./auth-api-keys.md#replace-or-revoke-a-key).

When you are signed in and know the password:

```http
POST /api/users/me/password
```

```json
{
  "current_password": "a long password",
  "new_password": "a longer password"
}
```

When you forgot it, ask for an email. The server needs
[email set up](../deployment/environment.md#email):

```http
POST /api/users/password/reset
```

```json
{
  "email": "ada@example.com"
}
```

The response is `202` with the same message whether or not the account exists. The server sends at
most one email per account every two minutes, and the token in it works for 60 minutes:

```http
POST /api/users/password/reset/confirm
```

```json
{
  "token": "token-from-the-email",
  "new_password": "a longer password"
}
```

Both ways return `204`. A new password takes 8 to 128 characters. A token that is invalid, used, or
expired gets `400`.

A `503` with the code `account_busy` means the password did not change, because something else kept
changing the account at the same moment. Some sessions may have ended already. Send the request
again: a reset token still works.

## What Is in a Token

Both tokens are JSON Web Tokens (JWTs), signed with `SIBYL_JWT_SECRET`. Changing that secret signs
everyone out. An access token holds these claims:

| Claim        | Meaning                                                           |
| ------------ | ----------------------------------------------------------------- |
| `sub`        | User ID                                                           |
| `org`        | The organization this session works in                            |
| `sid`        | Session ID                                                        |
| `typ`        | `access`, or `refresh` in a refresh token                         |
| `iat`, `exp` | When it was issued, and when it expires                           |
| `scope`      | `mcp`, on tokens from device login and MCP sign-in                |
| `amr`, `idp` | `["oidc"]` and the provider's name, on tokens from single sign-on |

No claim holds a role. The server looks up the caller's role on every request, so a role change
takes effect at once. The operator sets the lifetimes with `SIBYL_ACCESS_TOKEN_EXPIRE_MINUTES` and
`SIBYL_REFRESH_TOKEN_EXPIRE_DAYS`. See the
[environment reference](../deployment/environment.md#authentication).

## Errors

| Status | Error code                | Cause                                                              |
| ------ | ------------------------- | ------------------------------------------------------------------ |
| 401    | `authentication_required` | The token is missing, malformed, expired, or its session has ended |
| 401    | `authentication_required` | The account no longer exists                                       |
| 403    | `forbidden`               | The token names no organization, or you are not a member of it     |
| 404    | `not_found`               | The organization no longer exists                                  |
