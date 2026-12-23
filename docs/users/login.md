---
title: Signing In
description: How Sibyl sign-in works, from a local single-user install to enterprise OIDC
---

# Signing In

How you sign in depends on how your server was set up. A personal or small-team server uses an email
address and a password. A company server can use single sign-on (SSO) instead, so you sign in with
your work account.

## Local Sign-In (Default)

The first account created during setup owns the server. After that, new people join by
[invitation](../admin/inviting-users.md) unless the operator allows public signups. Sign in on the
web login screen with your email and password. If you forget the password, see
[Forgot Your Password](#forgot-your-password).

### Password Sign-In on a Docker Install

Servers that `sibyl up` or `sibyl docker` started before version 1.7 stop accepting passwords as
soon as their first account exists: "Local sign-in is disabled for this instance." To fix one,
update the CLI and run `sibyl up`, or `sibyl docker upgrade`. Both turn password sign-in on and keep
your data. Sessions and API keys that work now go on working.

For other deployments, see [Authentication](../deployment/environment.md#authentication).

## Enterprise SSO

The rest of this page applies only when an operator has turned on OpenID Connect (OIDC), the
standard behind most company sign-in systems. Your company's identity provider proves who you are,
Sibyl reads your role from the provider's response, and then Sibyl starts its own short session for
the web app.

## What Happens At Login

1. Open the Sibyl web app and choose the organization sign-in provider.
2. The browser redirects to the identity provider, such as Microsoft Entra ID.
3. The provider enforces its policies: MFA, device posture, sign-in frequency, and conditional
   access.
4. The browser returns to Sibyl with a one-time code, which the server exchanges for an ID token.
5. Sibyl verifies the token signature, issuer, audience, expiry, nonce, and role claim.
6. If the role claim contains a Sibyl role, Sibyl creates or updates your membership in the
   provider-bound organization and signs you in.

Sibyl does not use your email address as the identity key. Email is only a profile field for display
and audit readability.

Operators bind each provider to one non-personal organization with `organization_slug`. Login never
selects an organization from your other memberships.

## Role Claims

A claim is a named field in the ID token that the identity provider sends. Your provider must put
one of these values in the role claim the operator configured. Each one maps to a Sibyl organization
role:

| Claim string   | Maps to Sibyl role | Meaning                                                                       |
| -------------- | ------------------ | ----------------------------------------------------------------------------- |
| `Sibyl.Member` | `member`           | Standard user. Can use memory, projects, CLI, and MCP within assigned scopes. |
| `Sibyl.Admin`  | `admin`            | Organization admin. Manages users, settings, audit exports, and controls.     |
| `Sibyl.Owner`  | `owner`            | Full control of the organization. Give it to very few people.                 |

Lowercase `member`, `admin`, and `owner` claim values are accepted as well. The read-only `viewer`
role is available for local invitations but has no dedicated OIDC claim string.

If the role claim is missing, Sibyl denies the login.

## Microsoft Entra Example

The reference enterprise setup uses Microsoft Entra ID app roles:

1. Create an App Registration for Sibyl.
2. Add a web redirect URI:

   ```text
   https://sibyl.example.com/api/auth/oidc/entra/callback
   ```

3. Define App Roles named `Sibyl.Member`, `Sibyl.Admin`, and `Sibyl.Owner`.
4. Assign a security group, such as `Sibyl Users`, to `Sibyl.Member`.
5. Assign admin roles only to people who should administer Sibyl.
6. Require phishing-resistant MFA or your organization's standard MFA policy for the Sibyl app
   through Conditional Access.

For Entra, Sibyl identifies a person by tenant ID plus object ID (`tid` and `oid`). Both stay the
same when an email address changes and across every application in the tenant.

## Other Providers

| Provider           | Stable identity | Common role claim shape                                  |
| ------------------ | --------------- | -------------------------------------------------------- |
| Microsoft Entra ID | `tid` + `oid`   | App Roles in the `roles` claim                           |
| Okta               | `iss` + `sub`   | Groups or custom claim mapped to `roles`                 |
| Auth0              | `iss` + `sub`   | Namespaced custom claim such as `urn:sibyl:roles`        |
| Keycloak           | `iss` + `sub`   | `realm_access.roles` or `resource_access.<client>.roles` |
| Generic OIDC       | `iss` + `sub`   | Configured claim path, default `roles`                   |

Sibyl supports dotted claim paths. For example, a Keycloak deployment can use
`resource_access.sibyl.roles` without flattening the claim.

## Session Renewal

An OIDC web session lasts 60 minutes unless the operator changes it (`session_minutes`). It does not
get a long-lived Sibyl refresh cookie, so when it ends you sign in through the provider again.
Someone who has lost the role in the identity provider cannot start a new session.

An operator can turn on silent refresh (`silent_refresh_enabled`, off by default). It adds an
address, `/api/auth/oidc/<provider>/refresh`, that renews the session without a prompt while the
provider's own session is still valid. The web app does not open it by itself yet. If the provider
answers that it needs the user, the browser returns to the Sibyl login screen.

## Forgot Your Password

This applies to password sign-in only. On the web login screen, choose **Forgot password?**, enter
your email, and submit. When Sibyl has an email provider configured (SMTP or Resend), it sends a
reset link; follow it to set a new password and sign in. The response is the same whether or not an
account exists, so it never reveals which emails are registered.

If no reset email arrives, the instance may not have email configured yet; ask your admin to set up
[transactional email](../admin/installing.md#transactional-email). OIDC users do not have a Sibyl
password and reset credentials at their identity provider instead.

## Troubleshooting

| Symptom                             | What to check                                                                      |
| ----------------------------------- | ---------------------------------------------------------------------------------- |
| The provider button is missing      | Ask an admin to confirm `oidc.providers` is configured.                            |
| Login returns to the sign-in page   | The provider may have returned a soft OIDC error. Try full sign-in.                |
| "Local sign-in is disabled"         | See [Password Sign-In on a Docker Install](#password-sign-in-on-a-docker-install). |
| Missing role claim or access denied | Ask an admin to confirm your account is assigned one of the roles above.           |
| You changed email and still sign in | Expected. Sibyl identity is the provider subject, not email.                       |
