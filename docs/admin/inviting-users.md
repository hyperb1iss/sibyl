---
title: Inviting Users
description: Local invitations, OIDC JIT provisioning, admin role changes, and deprovisioning
---

# Inviting Users

How people get into Sibyl depends on the installation. A default local install uses invitations that
an owner or admin creates. An installation with single sign-on (SSO) creates accounts at first
sign-in, from the role your identity provider (IdP) sends.

## Inviting Users (Local / Default Install)

On a default local install, the first signup creates the owner, and everyone else joins by
invitation (unless `SIBYL_PUBLIC_SIGNUPS_ENABLED=true`).

**Sibyl does not email invitations.** Creating one gives you a link, and you send that link to the
person yourself. The link is shown only when the invitation is created, because Sibyl keeps only a
hash of its token. If you lose it, delete the invitation and create a new one.

To invite someone:

- **Web UI:** open **settings**, **teams**, enter the person's email and a role, then copy the
  invite link.
- **API:** `POST /api/orgs/{slug}/invitations` with a JSON body of `email`, `role`, and optional
  `expires_days` (1 to 30, default 7). The response holds the link in `invitation.accept_url`.

```bash
curl -X POST https://sibyl.example.com/api/orgs/acme/invitations \
  -H "Authorization: Bearer <admin-token>" \
  -H "Content-Type: application/json" \
  -d '{"email": "newuser@example.com", "role": "member", "expires_days": 7}'
```

`role` is one of the Sibyl roles `owner`, `admin`, `member`, or `viewer` (read-only). Only an owner
can invite another owner, and only through the API: the web form offers the other three.

The web link has the form `https://sibyl.example.com/login?invite=<token>`. The person opens it and
signs up or signs in with the email address you invited; any other address is refused. A client that
is already signed in as that person can accept directly:

```text
POST /api/invitations/{token}/accept
```

## JIT Provisioning (Enterprise SSO)

With OIDC single sign-on, Sibyl creates a user's account the first time they sign in. This is called
just-in-time (JIT) provisioning, and nobody has to be invited first. Each OIDC provider is bound to
one exact non-personal organization by `organization_slug`. The IdP must send two things: a stable
subject, which identifies the person, and a role claim, which decides what they may do.

On first OIDC login, Sibyl:

1. Verifies the provider ID token.
2. Reads the stable subject key.
3. Reads the configured role claim.
4. Creates a User record if the subject has not been seen before.
5. Creates or updates membership in the provider-bound organization from the role claim.
6. Records an audit event for the login.

Email is not used to find the user. If the email address already belongs to another Sibyl user,
Sibyl still identifies the person by the provider subject and does not store the email on the new
account. A sign-in without a recognized role claim is refused.

Sibyl never chooses the oldest or first organization membership and never changes the user's other
organization memberships during OIDC login.

The role claim is authoritative for the bound organization. Unlike in-app role management, an OIDC
login carrying a lower role can demote the organization's last owner; grant the owner role in the
identity provider and ownership is restored on that user's next login.

## Giving Access

Grant access in the identity provider:

- Assign `Sibyl.Member` for ordinary users.
- Assign `Sibyl.Admin` for people who manage settings, audit, users, and API keys.
- Assign `Sibyl.Owner` only to platform owners. [Break-glass accounts](break-glass.md) are local
  accounts and need no IdP role.

`Sibyl.Member`, `Sibyl.Admin`, and `Sibyl.Owner` are IdP claim **strings**, not Sibyl roles. Sibyl
maps them onto its own organization roles: `Sibyl.Owner` to `owner`, `Sibyl.Admin` to `admin`, and
`Sibyl.Member` to `member` (lowercase `owner`, `admin`, and `member` claim values are accepted too).
The read-only `viewer` role exists for local invitations; no OIDC claim value maps to it.

The next successful login creates the user. For existing users, the next login or silent refresh
updates the organization membership role.

## Bumping Someone To Admin

1. Add or change the user's assignment in the identity provider to `Sibyl.Admin`.
2. Ask the user to sign out and sign back in. Their Sibyl role changes at the next OIDC sign-in, or
   at the next silent refresh if the provider has it turned on (it is off by default).
3. Confirm the user can open the admin pages in Settings.
4. Review the audit log for the sign-in event.

On an installation without SSO, change the role in Settings, Teams. A role changed there applies to
the user's next request.

## Deprovisioning

Removing the role in the IdP stops the next sign-in, and no more than that. The person keeps their
current session (60 minutes by default, set by `session_minutes`), their membership in the Sibyl
organization, and their API keys. To lock someone out at once, do all of these:

1. Remove the role or disable the account in the IdP, so that they cannot sign in again.
2. Remove them from the organization in Settings, Teams, or with
   `DELETE /api/orgs/{slug}/members/{user_id}`. Sibyl checks membership on every request, so open
   sessions lose access to the organization immediately. Only an owner can remove an owner, and the
   last owner cannot be removed.
3. Revoke the API keys they created, with `POST /api/auth/api-keys/{id}/revoke` as an owner or
   admin. The key list shows only your own keys, so take the IDs from the `auth.api_key.create`
   events in the [audit log](audit-log.md), filtered by the person's user ID.
4. Review the audit log for any later activity.

Keep that order. If you remove the membership while the IdP role is still in place, the next OIDC
sign-in adds the person back. Sibyl has no admin control that ends another user's sessions; a user
can end their own under Settings, Security.

Do not rely on blocking an email domain. The role claim and the Sibyl membership decide access.

## Local Accounts

Local accounts with an email and password are the default for one person or a small team. They are
created by the [invitation flow above](#inviting-users-local--default-install), and they also back
[break-glass access](break-glass.md). An SSO installation should set
`SIBYL_LOCAL_AUTH_ENABLED=false` once a corporate OIDC owner can sign in.

Sibyl emails password-reset links only when an email provider is configured. See
[Installing Sibyl](installing.md#transactional-email).
