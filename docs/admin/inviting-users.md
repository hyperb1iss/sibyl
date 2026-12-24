---
title: Inviting Users
description: Invite people, change what they may do, and remove them
---

# Inviting Users

How to bring people into your organization, change their role, and lock someone out. This page is
for the owners and admins of a Sibyl organization.

**With single sign-on, you invite nobody.** People get an account the first time they sign in, and
your identity provider decides their role. See
[Role Claims](../deployment/single-sign-on.md#role-claims) for giving access, and
[Remove Someone](#remove-someone) for taking it away.

## Invite Someone

1. In the web app, open **settings**, **teams**.
2. Enter the person's email address, choose a role, and select **invite**.
3. Copy the link and send it to them yourself. **Sibyl does not email invitations.**

The person opens the link and signs up, or signs in, with the email address you invited. Any other
address is refused. The link works for 7 days.

**Check:** once they have joined, they appear in the member list on the same page.

::: warning The link is shown only once

Sibyl keeps only a hash of it. If you lose the link, delete the invitation and make a new one.

:::

### Roles

| Role     | Can                                                                               |
| -------- | --------------------------------------------------------------------------------- |
| `viewer` | Read                                                                              |
| `member` | Read everything shared with them, save memories, and create projects of their own |
| `admin`  | Also manage members, settings, and the audit log                                  |
| `owner`  | Everything, including managing other owners and deleting the organization         |

Only an owner can invite another owner, and only through the API.

An invitation gives at most what the person who made it can still give when it is accepted. If they
were demoted to `member` or `viewer`, or have left, the people they invited can still join, but as a
`member` at most. An admin can raise the role afterwards. An invitation that someone made for
themselves stops working once they are no longer an owner or admin.

**A member can read a project that somebody else created, but not change it.** To let them work on
its tasks, [give them write access](#give-people-write-access-to-a-project).

### Invite From a Script

`POST /api/orgs/{slug}/invitations` takes `email`, `role`, and optionally `expires_days` (1 to 30):

```bash
curl -fsS -X POST https://sibyl.example.com/api/orgs/storefront/invitations \
  -H "Authorization: Bearer $SIBYL_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"email": "ada@example.com", "role": "member", "expires_days": 14}' \
  | jq -r '.invitation.accept_url
      | capture("/invitations/(?<token>[^/]+)/accept$")
      | "https://sibyl.example.com/login?invite=\(.token)"'
```

This prints the link to send. The `accept_url` in the answer is not that link: it is the API address
that a program calls with `POST`, signed in as the invited person.

## Give People Write Access to a Project

New projects are readable for every member of the organization. Creating and updating tasks, and
saving memories in the project, takes the contributor role there. Give it to a team, and add people
to the team as they join:

```bash
sibyl org members list storefront --json      # shows user IDs
sibyl project list                            # shows project IDs

sibyl team create "Platform"
sibyl team add-member platform <user-id>
sibyl team link-project platform <project-id> --role project_contributor
```

You need to be an owner or admin of the organization. Repeat the last line for each project the team
works on, new ones too.

**Check:** a person in the team can run `sibyl task create --title "Try it" --project <project-id>`.

Owners and admins can change every project without this.
[Project Roles](../api/auth-authorization.md#project-roles) lists the other roles and what each may
do.

## Change a Role

Open **settings**, **teams**, and choose the new role beside the person's name. It applies to their
next request. The CLI does the same:

```bash
sibyl org members list storefront --json      # shows user IDs
sibyl org members role storefront <user-id> admin
```

**With single sign-on,** change the role in the identity provider instead, and ask the person to
sign out and in again. The provider's role replaces the one in Sibyl at every sign-in.

## Remove Someone

Work through these in order. With single sign-on, skipping the first step lets the person back in
with their next sign-in.

1. **With single sign-on, take the role away in the identity provider,** or disable the account
   there. This stops new sign-ins and nothing else: an open web session lasts up to 60 minutes, and
   a CLI login until it is unused for 30 days.
2. **Remove the person from the organization** in **Settings**, **Teams**, or with
   `sibyl org members remove storefront <user-id>`. Sibyl checks membership on every request, so
   open sessions lose the organization at once. Only an owner can remove an owner, and nobody can
   remove the last one.
3. **Withdraw the invitations they made.** Otherwise the people they invited can still join, and one
   of them may be the same person with a second address. In the [audit log](./audit-log.md), look
   for `org.invitation.create` events with the person's user ID from the last 30 days, the longest
   an invitation can work. The details have each invitation's ID and email address. Delete those
   that are still open in **Settings**, **Teams**, or by their ID:

   ```bash
   curl -fsS -X DELETE https://sibyl.example.com/api/orgs/storefront/invitations/<invitation-id> \
     -H "Authorization: Bearer $SIBYL_TOKEN"
   ```

   If one of the addresses is in the member list, somebody has already joined with it. Check that
   you know who. Delete open invitations to the person's own address too, whoever made them.

4. **Revoke the API keys they created.** The key list shows only your own, so look in the
   [audit log](./audit-log.md) for `auth.api_key.create` events with the person's user ID, and
   revoke each key as an owner or admin:

   ```bash
   curl -fsS -X POST https://sibyl.example.com/api/auth/api-keys/<key-id>/revoke \
     -H "Authorization: Bearer $SIBYL_TOKEN"
   ```

5. **Give their bots a new sponsor.** Bots stop working when their sponsor leaves; see
   [When a Sponsor Leaves](../guide/bot-accounts.md#when-a-sponsor-leaves).
6. **Look for later activity** by that user in the audit log.

**Check:** the person is gone from the member list, and the audit log shows `org.member.remove`.

No admin control ends another person's sessions. They stay signed in to their own personal
organization on the server, and can end their sessions themselves under **Settings**, **Security**.

::: warning

Blocking an email domain does not keep anyone out. The role from the identity provider and the
membership in Sibyl decide.

:::
