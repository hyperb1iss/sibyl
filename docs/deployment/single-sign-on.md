---
title: Single Sign-On
description: Let your team sign in with its work accounts over OpenID Connect
---

# Single Sign-On

This page connects a Sibyl server to your company's identity provider, so people sign in with their
work accounts and get their role from there. The worked example is Microsoft Entra ID; Okta, Auth0,
Keycloak, and any other OpenID Connect (OIDC) provider [differ in two places](#other-providers).

With single sign-on (SSO), nobody needs an invitation. Sibyl creates an account the first time
someone signs in, puts it in one organization you name, and sets its role from a claim in the token.

The commands use the names from [Run Sibyl on Kubernetes](./kubernetes.md).
[Without Helm](#without-helm) has the same settings as environment variables.

## Set It Up With Microsoft Entra ID

### 1. Register Sibyl in Entra

1. Create an **App registration** for Sibyl. Add a redirect URI of the type **Web**:

   ```text
   https://sibyl.example.com/api/auth/oidc/entra/callback
   ```

   `entra` in this address is the provider's `name` from step 3.

2. Under **App roles**, create three roles for users and groups with the values `Sibyl.Owner`,
   `Sibyl.Admin`, and `Sibyl.Member`.
3. In the matching **Enterprise application**, assign yourself `Sibyl.Owner`. Assign your team, or a
   group, `Sibyl.Member`. Give `Sibyl.Owner` and `Sibyl.Admin` to very few people.
4. Under **Certificates & secrets**, create a client secret and copy its value.
5. Require multi-factor sign-in for the application through Conditional Access. Sibyl leaves that to
   the provider and does not check it.

Note the **Application (client) ID** and the **Directory (tenant) ID** from the overview page.

### 2. Store the Client Secret

Add it to the Secret the API already reads:

```bash
kubectl patch secret sibyl-secrets -n sibyl --type merge \
  -p "{\"stringData\":{\"SIBYL_OIDC_ENTRA_CLIENT_SECRET\":\"$ENTRA_CLIENT_SECRET\"}}"
```

An SSO-only server needs its model provider keys in this Secret too. The page that saves keys in the
web app is only for an instance admin, and people who sign in through SSO never are one, not even as
owners.

### 3. Configure the Provider

Add this to `values-sibyl.yaml`:

```yaml
auth:
  localAuthEnabled: false

oidc:
  providers:
    - name: entra
      issuer: "https://login.microsoftonline.com/<tenant-id>/v2.0"
      client_id: "<client-id>"
      client_secret_env: SIBYL_OIDC_ENTRA_CLIENT_SECRET
      organization_slug: storefront

# Creates the organization that organization_slug names.
bootstrap:
  enabled: true
  organization:
    name: Storefront
    slug: storefront
```

`organization_slug` is required. It must exactly match an organization that exists and is not a
personal one. Everyone who signs in through this provider joins that organization and no other.

::: warning A server that already has password accounts

Leave `auth.localAuthEnabled` at `true` until an owner has signed in through SSO, then turn it off.
Leave out `bootstrap`, and use the slug of the organization your team already works in
(`sibyl org list` shows it).

SSO accounts are always new. Sibyl never matches people by email, so someone who had a password
account gets a second account, and private memories stay with the first one.

:::

On a new server, turn password sign-in off from the start, as above. While it is on and nobody has
an account, anyone who reaches the server can sign up and become its owner.

### 4. Apply and Check

```bash
helm upgrade --install sibyl sibyl/sibyl -n sibyl -f values-sibyl.yaml
kubectl rollout status deployment/sibyl-backend -n sibyl --timeout=10m
curl -s https://sibyl.example.com/api/auth/providers
```

```json
{
  "local_auth_enabled": false,
  "break_glass_enabled": false,
  "providers": [{ "name": "entra", "label": "Entra", "login_url": "/api/auth/oidc/entra/login" }]
}
```

### 5. Sign In as the First Owner

Open the provider's sign-in address directly:

```text
https://sibyl.example.com/api/auth/oidc/entra/login
```

Use the address and not the web app's front page: until a server has an owner or admin, the web app
opens the password setup wizard, which an SSO-only server refuses. The first sign-in with the
`Sibyl.Owner` or `Sibyl.Admin` role completes the setup. After that, everyone gets the provider's
button on the login page.

**Check:** you arrive in the web app, and **Settings, Teams** lists you as owner of Storefront.
`curl -s https://sibyl.example.com/api/setup/status` contains `"setup_complete":true`.

People then connect their machines with [`sibyl setup`](../cli/setup.md), which opens the same
sign-in in the browser.

## Role Claims

A claim is a named field in the token the provider sends. Sibyl reads the role from the claim that
`oidc.role_claim` names, `roles` by default. The claim holds one value or a list:

| Value in the claim         | Role in Sibyl | Can                                                                               |
| -------------------------- | ------------- | --------------------------------------------------------------------------------- |
| `Sibyl.Member` or `member` | `member`      | Read everything shared with them, save memories, and create projects of their own |
| `Sibyl.Admin` or `admin`   | `admin`       | Manage members, settings, and the audit log                                       |
| `Sibyl.Owner` or `owner`   | `owner`       | Everything, including deleting an organization                                    |

- **The spelling must match exactly.** Other values are ignored, and with several matches the
  highest role wins.
- **Without one of these values, the sign-in is refused.** There is no default role, and no value
  for the read-only `viewer` role, which only invitations give.
- **A member can only read the projects others created** until you
  [give their team write access](../admin/inviting-users.md#give-people-write-access-to-a-project).
  Teams are managed in Sibyl, not in the identity provider.
- **Point `role_claim` at a claim that holds only Sibyl's roles.** The short names count too, so a
  general `admin` role from another system would make that person a Sibyl admin.
- **The provider decides at every sign-in.** It overwrites a role changed in Sibyl, and it can
  demote the last owner. Give the owner role back in the provider, and it returns with that person's
  next sign-in.

`role_claim` can be a path with dots, such as `resource_access.sibyl.roles` for Keycloak. Every dot
is a step into the token, so a claim whose own name contains a dot, such as a URL, cannot be used.

## Other Providers

Only the issuer and the place where roles come from differ:

| Provider     | `issuer`                                      | Where the roles come from                                                               |
| ------------ | --------------------------------------------- | --------------------------------------------------------------------------------------- |
| Okta         | The authorization server's issuer URI         | A groups claim, with groups named after the values above. Add the scope it needs        |
| Auth0        | `https://<tenant>.<region>.auth0.com/`        | An Action that copies the RBAC roles into a custom claim, such as `urn:sibyl:roles`     |
| Keycloak     | `https://keycloak.example.com/realms/<realm>` | Client roles, with `role_claim: resource_access.sibyl.roles`, or a mapper that flattens |
| Generic OIDC | The `issuer` value in its discovery document  | Any claim in the ID token                                                               |

**The issuer must match the token's `iss` exactly,** including a slash at the end if the provider
has one, as Auth0 does. `<issuer>/.well-known/openid-configuration` shows it.

A provider can read its own claim with `role_claim_override`. `scopes` defaults to
`["openid", "profile", "email"]` and must contain `openid`:

```yaml
oidc:
  providers:
    - name: okta
      issuer: "https://storefront.okta.com/oauth2/default"
      client_id: "<client-id>"
      client_secret_env: SIBYL_OIDC_OKTA_CLIENT_SECRET
      organization_slug: storefront
      scopes: ["openid", "profile", "email", "groups"]
      role_claim_override: groups
```

GitHub and Google are refused as OIDC providers unless `oidc.extra_providers_enabled` is `true`.
Leave it off for a company server.

## What Sibyl Stores

At each sign-in, Sibyl verifies the token's signature, issuer, audience, and expiry, creates or
updates the account and its membership, and records `auth.oidc.login` in the
[audit log](../admin/audit-log.md).

- **Identity.** Sibyl recognizes a person by the provider's own ID: tenant and object ID (`tid` and
  `oid`) for Entra, issuer and subject (`iss` and `sub`) for all others. A changed email address
  changes nothing.
- **Email** is only a profile field. If the address already belongs to another Sibyl account, the
  new account is created without one.
- **Other organizations** a person belongs to are left alone.

## How Long Sign-Ins Last

| Sign-in | Lasts                                                                                                          |
| ------- | -------------------------------------------------------------------------------------------------------------- |
| Web app | 60 minutes, set with `oidc.session_minutes` (5 to 1440). Then the person signs in with the provider again      |
| CLI     | Until it is unused for 30 days, set with `SIBYL_REFRESH_TOKEN_EXPIRE_DAYS`. It does not ask the provider again |

Taking a role away in the provider therefore stops new sign-ins and nothing else. To lock someone
out at once, follow [Remove Someone](../admin/inviting-users.md#remove-someone).

`oidc.silent_refresh_enabled` adds an address, `/api/auth/oidc/<provider>/refresh`, that renews a
web session without a prompt while the provider's own session is valid. Allow it as a second
redirect URI. It is off by default, and the web app does not call it by itself.

## When the Provider Is Down

[Break-glass access](../admin/break-glass.md) lets one local owner sign in with a password for up to
four hours. Create and test the account before you need it.

## When Sign-In Fails

A refused sign-in shows an `error` code in the browser:

| Code                            | Meaning                                                    | Fix                                                                              |
| ------------------------------- | ---------------------------------------------------------- | -------------------------------------------------------------------------------- |
| `oidc_missing_role`             | The token has none of the [role values](#role-claims)      | Assign a role in the provider, or correct `role_claim`                           |
| `oidc_organization_unavailable` | No shared organization has the slug in `organization_slug` | Correct the slug, or turn `bootstrap` on                                         |
| `oidc_client_secret_missing`    | The variable that `client_secret_env` names is not set     | Add it to the Secret and restart the API                                         |
| `oidc_id_token_invalid`         | The signature, audience, issuer, or expiry is wrong        | Compare `issuer` and `client_id` with the provider, and check the server's clock |
| `oidc_subject_incomplete`       | An Entra token without `tid` or `oid`                      | Keep `profile` in `scopes`, and use your tenant's v2.0 issuer                    |
| `oidc_provider_not_found`       | The address names a provider that is not configured        | Use a `name` from `/api/auth/providers`                                          |

- **The provider says the redirect URI does not match:** it must be
  `<publicUrl>/api/auth/oidc/<name>/callback`, character by character. `redirect_uri_base` replaces
  the first part when the server has another address.
- **The login page shows "Something went wrong. Please try again.":** the provider sent the person
  back with an error. The address bar shows it after `error=`.
- **"Local sign-in is disabled for this instance.":** password sign-in is off, as it should be. Use
  the provider's button.

## Without Helm

`SIBYL_OIDC` holds the same settings as JSON, and the client secret goes into the variable you name:

```bash
SIBYL_LOCAL_AUTH_ENABLED=false
SIBYL_OIDC_ENTRA_CLIENT_SECRET=<client-secret>
SIBYL_OIDC='{"providers": [{"name": "entra", "issuer": "https://login.microsoftonline.com/<tenant-id>/v2.0", "client_id": "<client-id>", "client_secret_env": "SIBYL_OIDC_ENTRA_CLIENT_SECRET", "organization_slug": "storefront"}]}'
```

| Key                       | Default | Meaning                                            |
| ------------------------- | ------- | -------------------------------------------------- |
| `providers`               | `[]`    | The list of providers, with the fields shown above |
| `role_claim`              | `roles` | The claim that holds the role                      |
| `redirect_uri_base`       | (empty) | Replaces `SIBYL_SERVER_URL` in the redirect URI    |
| `session_minutes`         | `60`    | Length of a web session (5-1440)                   |
| `silent_refresh_enabled`  | `false` | Turn on the renewal address                        |
| `extra_providers_enabled` | `false` | Allow GitHub and Google                            |

Create the organization with the server's own command, in the same environment as the server:

```bash
sibyld bootstrap org --name Storefront --slug storefront
```

The [Ansible role](./ansible.md) has no settings for SSO.
