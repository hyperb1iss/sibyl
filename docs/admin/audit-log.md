---
title: Audit Log
description: Find out who signed in, read, or changed something, and export the record
---

# Audit Log

The audit log shows who did what in one organization: sign-ins, API keys, membership changes, and
who read or changed which memories. Only owners and admins of the organization can open it. Everyone
else gets HTTP 403.

## Open the Audit Log

In the web app, open **settings**, **audit log**. Pick a person or an action to see only their
events. **more filters** has the rest:

- **from** and **until:** start and end time, both inclusive.
- **done to:** text to look for in the event details, such as the ID of a project or a memory.
- **person ID** and **action name:** for someone or something missing from the lists. The ID is a
  UUID, and an action name looks like `memory.recall`.

**done to** searches only the most recent events that match the other filters, at least 200 and at
most 5,000 of them. To look for a resource further back, narrow the time range first.

The API is `GET /api/admin/audit`. It takes `action`, `user_id`, `resource`, `start_time`,
`end_time`, `limit` (at most 200), and `offset`, and returns `events`, `total`, and `has_more`.

## Export Events

**download CSV** and **download JSON** export the newest 5,000 events that match the filters.
`GET /api/admin/audit/export?format=csv` (or `format=json`) returns 1,000, or as many as `limit`
asks for, up to 5,000. A CSV file does not say that older events are missing. A JSON file does:
check `has_more` and `total` in it.

::: warning Export a complete record through the paged API

For an incident record or a SIEM, read `/api/admin/audit` page by page until `has_more` is `false`:

```bash
offset=0
while :; do
  page=$(curl -fsS -G https://sibyl.example.com/api/admin/audit \
    -H "Authorization: Bearer $SIBYL_TOKEN" \
    --data-urlencode "start_time=2026-01-01T00:00:00Z" \
    --data-urlencode "end_time=2026-01-08T00:00:00Z" \
    -d limit=200 -d "offset=$offset") || break
  printf '%s' "$page" | jq -c '.events[]' >> audit.jsonl
  [ "$(printf '%s' "$page" | jq .has_more)" = true ] || break
  offset=$((offset + 200))
done
```

Set an `end_time` in the past, so that new events do not shift the pages while you read them.

:::

## Events to Expect

| Event family   | Examples                                                                                                                                            |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Authentication | `auth.oidc.login`, `auth.local.login`, `auth.break_glass.login`, `auth.token.refresh`, `auth.logout`                                                |
| API keys       | `auth.api_key.create`, `auth.api_key.revoke`                                                                                                        |
| Memory         | `memory.remember`, `memory.recall`, `memory.context_pack`, `memory.promote`, `memory.correction.delete`                                             |
| Denied reads   | `memory.policy_deny`                                                                                                                                |
| Access control | `org.member.update_role`, `org.member.remove`, `org.invitation.create`, `project.member.add`, `project.member.update_role`, `project.member.remove` |
| Projects       | `project.create`, `project.update`, `project.delete`, `project.settings.update`                                                                     |
| Bots           | `bot.create`, `bot.project.grant`, `bot.project.revoke`, `bot.transfer`, `bot.delete`                                                               |

Memory events name memories by their ID and don't quote them. They say which person and which agent
asked, but hold no titles, search words, or other text that people or agents wrote. An agent's name
shows if it is one word. The `metadata` sent with a correction is recorded only for memories that
belong to a project. The same rule applies when older events are shown. In the database and its
backups, an event stays as the version that wrote it left it. See
[Inspection and Audit](../api/rest-memory.md#inspection-and-audit).

These are not recorded:

- Failed sign-in attempts. They show only as requests in the API or ingress access log.
- Backups, restores, and changes to server settings.
- Sessions a user revokes for themselves.

Each event names its actor and marks whether that actor is a person (`user`) or a bot (`service`),
in the `actor_kind` field of the JSON and a column of the CSV. Changes a person makes to a bot are
recorded under that person, with the bot in `details.bot_user_id`; a key issued to a bot names the
bot in `details.owner_user_id`. See [Bot Accounts](../guide/bot-accounts.md).

**Treat an export as sensitive.** It holds IP addresses, user agents, and which records people
opened.

## Which Organization Holds a Sign-In

Each event belongs to one organization, and the audit log shows only the organization you are
working in.

- Single sign-on (OIDC) sign-ins are recorded in the organization the provider is bound to.
- Password, GitHub, and break-glass sign-ins are recorded in the user's own personal organization.
  They do not appear in a shared organization's log. Only that user can read them there. In the
  shared organization, `org.switch` shows when a user switched to it.

For what a break-glass event contains and where to find it, see
[Break-Glass Access](./break-glass.md#audit-expectations).

## Retention

Sibyl keeps audit events until the database is deleted. There is no retention setting and nothing
removes old events. If your policy needs a separate copy or a fixed retention period, forward the
events to your SIEM or log warehouse with the paged API above.

## Incident Review

For a suspected account issue:

1. Find the user's ID and filter by it and by the suspected time window.
2. Check the sign-in events, with their IP address and user agent. Remember that password and GitHub
   sign-ins are in the user's personal organization.
3. Review API key creation and revoke events.
4. Review memory and project actions after the suspicious sign-in.
5. Save the complete record through the paged API.
