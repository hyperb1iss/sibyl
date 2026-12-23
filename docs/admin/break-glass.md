---
title: Break-Glass Access
description: Let one owner sign in with a password when single sign-on does not work
---

# Break-Glass Access

Break-glass access lets one local owner sign in with a password when single sign-on (OIDC) does not
work: the identity provider (IdP) is down, it is misconfigured, or every admin has lost the admin
role. In an emergency, go straight to the [Runbook](#runbook). Otherwise, create the account and
test it before you need it.

This page is for servers installed with the Helm chart. The Ansible role cannot use break-glass
access: it has no setting for the allowed addresses.

## Create the Account

Put the owner's email and a long, random password in a Secret. **Use an address that no Sibyl
account has yet.** For an existing account, such as your own from single sign-on, the Job below
makes it a server administrator but sets no password, so nobody could sign in with it:

```bash
kubectl create secret generic sibyl-break-glass -n sibyl \
  --from-literal=owner-email=break-glass@example.com \
  --from-literal=owner-password="$(openssl rand -hex 24)"
```

The Helm chart's bootstrap Job creates the owner account from it. It runs after each install and
upgrade, and only when `bootstrap.enabled` is `true` (the default is `false`). With
`breakGlass.enabled` alone the chart opens the login but creates no account, and
`breakGlass.existingSecret` is not read.

```yaml
bootstrap:
  enabled: true
  organization:
    name: Storefront
    slug: storefront

breakGlass:
  enabled: true
  allowedIPs:
    - 203.0.113.0/24
  expiresAt: "<UTC timestamp no more than four hours out>"
  existingSecret: sibyl-break-glass
  ownerEmailKey: owner-email
  ownerPasswordKey: owner-password
```

Set `bootstrap.organization` to the organization you want to rescue. The account becomes its owner.

`breakGlass.enabled: true` sets `SIBYL_BREAK_GLASS_ENABLED=true`. While it is on:

- `expiresAt` and at least one `allowedIPs` CIDR are required. Sibyl denies the login after
  `expiresAt`, when `expiresAt` is more than four hours away, and from an address outside
  `allowedIPs`. An override left in place therefore stops working by itself.
- Every sign-in must give an incident reason of at most 512 characters. The web login form, the
  device approval page, and `sibyl auth login` all take it, and the audit log keeps it.
- These rules apply to every password sign-in, whichever local account it uses, even when local auth
  is on. Single sign-on is not affected.
- Local auth can stay off. Leave `SIBYL_LOCAL_AUTH_ENABLED=false` on single sign-on deployments;
  break-glass sign-in does not need it.

From a terminal, give the reason together with the email and password:

```bash
sibyl auth login https://sibyl.example.com \
  --email owner@example.com \
  --password "$BREAK_GLASS_PASSWORD" \
  --break-glass-reason "INC-1234: IdP outage"
```

**Check:** sign in once with the command above, and look for `auth.break_glass.login` in that
account's [audit log](#audit-expectations). Then turn `breakGlass.enabled` off again. The account
stays, and is ready for an emergency.

The CIDR allowlist is a second line of defense inside the application. Keep the same restriction at
the ingress or firewall when possible. Behind an ingress the app sees only the proxy's address until
`backend.forwardedAllowIps` (or `SIBYL_FORWARDED_ALLOW_IPS`) names the proxies, so set it before
relying on the allowlist, and list the operators' real addresses in `allowedIPs` rather than the
proxy range.

## Store the Password

Keep the credentials in your organization's emergency secret store, not in Git, chat, or a normal
password note. If you can, require two authorized people to take them out.

Rotate the password after every use, and after any staff change that affects who may use it.
Changing the Secret alone does not rotate it: the bootstrap Job sets the password only when it
creates the account. Change it in the web app under **Settings**, **Security** while signed in as
that account, then update the Secret to match.

## Runbook

1. Declare the break-glass event in the incident channel.
2. Restrict access at the ingress or firewall if possible.
3. Enable the break-glass values with CIDRs and an expiry no more than four hours out, and run
   `helm upgrade`.
4. Sign in with the break-glass owner and enter the incident or change record as the reason.
5. Fix the IdP, OIDC secret, role assignment, or admin membership issue.
6. Confirm normal OIDC admin login works in a separate browser session.
7. Still signed in as the break-glass owner, change its password under **settings**, **security**,
   choose **sign out everywhere else** there, and update the Secret.
8. Sign out of the break-glass account.
9. Disable the break-glass values and run `helm upgrade`.
10. Export the relevant audit log window and attach it to the incident record.

Do steps 7 and 8 before step 9. Disabling break-glass or reaching `expiresAt` stops new sign-ins and
nothing else: a session that is already open keeps working and can refresh for up to 30 days by
default. Changing the password does not end other sessions either.

If sign-in is refused, the error code names the cause:

| Code                                                         | Fix                                                                                      |
| ------------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| `break_glass_expiry_required`                                | Set `breakGlass.expiresAt`                                                               |
| `break_glass_expired`                                        | Set a new `expiresAt`                                                                    |
| `break_glass_expiry_too_long`                                | Bring `expiresAt` within four hours                                                      |
| `break_glass_ip_required`                                    | Add at least one CIDR to `breakGlass.allowedIPs`                                         |
| `break_glass_ip_denied`                                      | Add the operator's address, or fix `backend.forwardedAllowIps` if Sibyl sees the proxy's |
| `break_glass_reason_required`, `break_glass_reason_too_long` | Give a reason of 1 to 512 characters                                                     |

## Audit Expectations

A break-glass sign-in is recorded as an `auth.break_glass.login` audit event. The details include
the actor name, email, incident reason, break-glass start timestamp, and configured expiry.

The event is stored in the break-glass account's personal organization, not in the organization it
rescued. To read or export it, switch to that account's personal organization before you open the
audit log. Changes the account then makes to the shared organization are in that organization's log.

Treat every use as an incident, even when it is planned maintenance. The incident record should say
who approved the access, when it started, when it ended, and what changed.
