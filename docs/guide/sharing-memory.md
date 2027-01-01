---
title: Sharing Memory
description: Who can read each memory, and how to share one with a project or a team
---

# Sharing Memory

This page tells you who can read each thing you store in Sibyl, and how to share a memory with a
project or a team. Read the first two sections before you save anything you would not say to the
whole organization.

**A new memory is private to the account that saved it**, unless its project shares new memories or
you choose a scope yourself. Sibyl prints the scope every time you save one.

## Who Can Read What

| What you store                                                                                            | Who can read it                                                         |
| --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| A `private` memory                                                                                        | Only the account that saved it                                          |
| A `project` memory                                                                                        | Everyone who can read the project: **every member of the organization** |
| A `team` memory                                                                                           | The team's members, and every owner and admin of the organization       |
| Projects, epics, tasks, task notes, and a task's learnings                                                | Every member of the organization, unless created over REST with a scope |
| The same work outside a project                                                                           | Only the account that created it                                        |
| A document added with [`sibyl docs`](../cli/sources.md#docs)                                              | Everyone who can read its project                                       |
| Files read from a [server folder](./sources.md#local-folders), and [crawled pages](./sources.md#websites) | Every member of the organization                                        |
| Messages on [sibylnet](./sibylnet.md)                                                                     | Every member of the organization                                        |
| A page made with [`sibyl publish`](../cli/documents.md#publish)                                           | Only you, or every member with `--visibility org`                       |

Nothing here is readable from [another organization](./multi-tenancy.md).

::: warning A project is not a wall

Every project can be read by every member of its organization, viewers included, and no setting
hides one. Project scope means "everyone here may read this". If some people must not see some work,
put it in a separate organization.

:::

::: danger Never save a password, a token or a key, not even privately

Private keeps a memory out of other people's searches, packs and agents. It does not hide it from
the people who run the server. An organization owner can read every stored record with
`sibyl debug query`, and so can anyone who holds the database or a backup.

:::

A bot is an account of its own. Its private memories are the bot's, and
[its sponsor](./bot-accounts.md) does not see them in a search.

## Choose a Scope When You Save

| You learned something about                         | Use                              |
| --------------------------------------------------- | -------------------------------- |
| Your own habits, your machine, unfinished ideas     | `--scope private`                |
| One project: a decision, a cause, a command, a rule | `--scope project`                |
| Something a team needs in all its projects          | `--scope team --scope-key <key>` |

```bash
sibyl remember "Storefront sessions last 30 days" \
  "Raised from 14 after support asked. Set in config/session.yml." \
  --kind decision --scope project
```

Project scope uses the project your directory is [linked to](../cli/projects.md#link-a-directory).
From anywhere else, add `--project <id>`. You need to be a contributor to the project.

For a team, `sibyl team list` prints the key in its Scope column. You need to be a member of the
team, or an owner or admin of the organization:

```bash
sibyl remember "On-call escalation" \
  "Page the platform rotation first. Escalate after fifteen minutes." \
  --scope team --scope-key 0f8b6c52-4d2e-4a7a-9c1d-6e5b2a9f3d10
```

You cannot save a memory for the whole organization. `--scope org` answers
`organization scope isn't enabled yet; use project or team instead`, and the server refuses `shared`
and `public` with `scope_not_enabled`. Only the server uses the `organization` scope, on what it
read from [sources](./sources.md). The last scope, `delegated`, is for memory spaces that an admin
grants to people and agents through the [REST API](../api/rest-memory.md).

## Share Everything New in a Project {#project-default-scope}

Each project has a default scope for memories saved without `--scope`. It starts as `private`. To
let the project's readers see new memories, change it once:

```bash
sibyl project update <project-id> --default-scope project
```

```
✓ Default write scope: project (captures are shared with the project's readers)
```

You need to own the project, hold the maintainer role on it yourself, or be an owner or admin of the
organization. The web app has the same switch on the project page, under **Memory sharing**.

The setting covers new memories only. What was private stays private, and what was shared stays
shared if you turn it off again. An explicit `--scope` always wins.

::: tip Your agents follow this setting

An agent that saves over MCP can choose the readers with the `memory_scope` argument, `private` or
`project`. Without it, the project's default decides, except for an API key that can only write
project memory: it always saves for the project.

:::

### When You Save a Title Again

Saving a memory under a title you used before edits the entry that has it. The entry keeps its
readers unless you name a scope that gives it more. Without `--scope`, the new text gets the readers
of that entry, also in a project that shares new memories. The receipt says so. The text it had
before is not recalled any more, also when the entry is deleted later. It stays if the entry was
shared and has got other readers since, for example because it moved to another project. Everybody
who could read the old text then goes on finding it.

Earlier versions didn't do this, so a text that was replaced on one of them is still found.
`sibyl context "<words>"` lists it as `raw_memory:<id>`. Read it with `sibyl show raw_memory:<id>`
before you take it out: on those versions a second save within a day didn't always reach the entry,
so this text can be the newer one. If it is the old one, take it out of recall:

```bash
sibyl correct raw_memory:<id> --action stale --reason "Replaced by a later save"
```

The server refuses a private text under the title of an entry that others read. Without `--scope`
that happens too, when the project keeps new memories private. Nothing is stored then, and the
message says how to go on: use another title, or name the scope of that entry to change it.

To share an entry that only you could read, save it again and name the scope, for example with
`--scope project`. Others then see the text and the tags of that command. What else the entry held,
such as an older description, was written for you alone. Sibyl takes it off, and `sibyl remember`
prints it so that you can add back what others may read. A task keeps its status, priority, dates,
and assignees.

If you piped the text in, `sibyl remember` prints it whenever the server refuses it, so that you
don't lose it.

## Check Where a Memory Went

`sibyl remember` and `sibyl reflect --persist` print the scope they used:

```
→ Saved decision: Storefront sessions last 30 days
  ID: decision_7be2140c55d8
  Scope: project (the project shares new memories)
```

The words in brackets say why:

| The receipt says                              | What it means                                                                               |
| --------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `the project shares new memories`             | The project's default is `project`                                                          |
| `the project keeps new memories private`      | The project's default is `private`                                                          |
| `sharing here needs contributor access`       | The project shares, but you only have the viewer role, so the memory stayed private         |
| `this key is not granted project memory`      | The project shares, but your API key may not write project memory, so it stayed private     |
| `this key can only write project memory`      | Your API key has no access to private memory, so the memory was **shared** with the project |
| `the entry with this title keeps its readers` | You saved a title again, and the entry that has it decides                                  |
| Nothing in brackets                           | You named the scope yourself, or the memory has no project                                  |

`sibyl show <id>` prints the scope of any stored memory, and `sibyl show <project-id>` prints the
project's default as `New memories`.

### If You Shared Too Much

A scope cannot be narrowed afterwards. Take the memory out of everyone's reach, then save it again
with the right scope:

```bash
sibyl correct <id> --action delete --reason "Saved with the wrong scope"
sibyl remember "<title>" "<body>" --scope private
```

The one you took back no longer holds its title, so the second command makes a new entry. Every
correction that takes a memory out of recall frees its title, `hide`, `redact` and `mark_sensitive`
too. If you restore the old one later, you get it back as it was, beside the new one.

If the text held a secret, change the secret. [`sibyl correct`](../cli/memory.md#correct) explains
what stays on the server.

## Limit What an Agent or a Script Can Read

An API key acts as you, so an agent that uses yours reads your private memories too. Limiting the
key with `--projects` does not change that. You have two ways to keep it out:

- **Give the agent a [bot account](./bot-accounts.md).** It gets private memories of its own and
  never sees yours. This is the better choice for an agent that works on its own.
- **Limit the key to memory spaces** with `--memory-spaces`. An organization admin
  [creates them](../api/rest-memory.md#memory-space-administration) first. The key then reads and
  writes only the memories in those spaces. It still reads tasks, notes, and entries without a scope
  wherever you can, and over REST it changes them too. Add `--projects` to limit those as well.

## Move a Private Memory to a Project or a Team

To share a memory you already saved, share it as it is or promote it. Read it first as a stranger
would: does it say what was learned, why it matters, and what to do?

```bash
sibyl admin memory share <id> --scope project --scope-key <project-id>            # preview
sibyl admin memory share <id> --scope project --scope-key <project-id> --apply
```

You need to be allowed to write where it goes: contributor on the project, or a member of the team.

To suggest a memory for a team and let a teammate decide, keep it private and name the team:

```bash
sibyl remember "Review ritual" "A second person verifies every migration." --kind rule \
  --scope private --propose-scope team --propose-scope-key <team-uuid>
```

Nothing is shared yet. Automatic review never publishes to a team. It lists the suggestion as an
exception, and a member of the team publishes it:

```bash
sibyl admin memory promote <id> --scope team            # preview
sibyl admin memory promote <id> --scope team --apply
```

Naming a team you do not belong to is refused with `unverified_membership`. Owners and admins can
see who shared, promoted and read what with `sibyl admin memory audit`.

## Time-Boxed Team Notices

An outage or a deploy freeze matters to everyone, but only for a while. Give it an expiry:

```bash
sibyl remember "Checkout outage" \
  "Checkout returns 502. Hold all deploys until the on-call agent clears it." \
  --scope team --scope-key <team-uuid> --expires 2h
```

`--expires` takes `30m`, `2h`, `1d` or `1h30m`, from one minute to 30 days. Until then the notice
appears in the team's context packs, in any project, when it fits what somebody is working on. So
write it in the words an agent would search for. It carries an `expires=` marker there. After the
deadline it leaves recall within a minute or so.

- **End it early** with `sibyl correct <id> --action stale --reason resolved`.
- **Bring an expired one back** with `sibyl correct <id> --action restore --reason "<why>"`. It does
  not expire a second time. One that you ended before its deadline keeps the deadline.
- **Write the lesson** as a normal memory when the incident is over. Never put an expiry on
  something worth keeping.

## Which Memories `sibyl context` Shows

Being allowed to read a memory does not mean it shows up everywhere. In a directory linked to a
project, `sibyl context` returns your private memories, that project's shared memories, and your
teams' memories. Other projects appear only when you ask, with `--project <id>` or `--all`.

## Old Memories That Name No Reader {#old-memories}

This matters only to operators of a server that holds memories from before Sibyl recorded scopes.
Such a memory can lack both a scope and a project. Only the member who wrote it can read it, and
when no member did, nobody can. That includes the notes on a task: an old one shows only to the
person who wrote it. The memory is still stored, unchanged. The server logs how many are waiting
when it starts and after a restore, and this migration finds their readers. It counts until you add
`--apply`:

```bash
sibyld migrate scope-backfill
sibyld migrate scope-backfill --apply
```

Counting changes nothing in the database, so you can count at any time, with the new version against
the database of the old one. Only an [embedded](../deployment/storage.md#embedded) database needs
the old server stopped for that. The command notices a server of this version, or an older
`sibyl serve` of the same account, and refuses to run beside it. Stop any other one yourself.

### Upgrade With the Server Stopped {#old-memories-upgrade}

To upgrade, stop the old server, apply the migration with the new version, and then start the new
server. Nothing is hidden from its readers that way, and nobody can change a memory while the
migration decides about it. [Back up](../admin/backup-restore.md) first.

::: warning The first line of the output names the version that runs

It has to be the new one. A command that you run inside the old server is the old one, and the usual
upgrade starts the new server before you can apply anything. Every version before this one has
another command under this name, or none. It prints no version, and can say `would stamp 0` although
memories are waiting.

:::

These commands run the new version while the server is stopped. Run them one by one, and stop when
one fails. Each block counts first and then applies. Go on when the count looks right to you:

::: code-group

```bash [Your own machine]
cd ~/.sibyl/docker
NEW="<new version>"
cat > new-version.yml <<EOF
services:
  api:
    image: ghcr.io/hyperb1iss/sibyl-api:$NEW
EOF
export COMPOSE_FILE=docker-compose.yml:new-version.yml

docker compose pull api
docker compose stop api    # and "worker", if you started one
docker compose run --rm --no-deps api sibyld migrate scope-backfill
docker compose run --rm --no-deps api sibyld migrate scope-backfill --apply

unset COMPOSE_FILE
rm new-version.yml
sibyl docker upgrade --tag "$NEW"
```

```bash [One host (Ansible)]
# On the server
cd /opt/sibyl
NEW="<new version>"
sudo docker pull "ghcr.io/hyperb1iss/sibyl-api:$NEW"
sudo docker compose stop backend
sudo env SIBYL_VERSION="$NEW" docker compose run --rm --no-deps backend \
  sibyld migrate scope-backfill
sudo env SIBYL_VERSION="$NEW" docker compose run --rm --no-deps backend \
  sibyld migrate scope-backfill --apply

# On your machine: set the new version in requirements.yml, then
ansible-galaxy collection install -r requirements.yml --force
ansible-playbook site.yml --limit my-host --ask-vault-pass
```

```bash [Kubernetes]
NEW="<new version>"
# A pod with the backend's settings and the new image, but without the server
kubectl get deployment sibyl-backend -n sibyl -o json | jq --arg new "$NEW" '
  {apiVersion: "v1", kind: "Pod", metadata: {name: "sibyl-scope-backfill"},
   spec: (.spec.template.spec | .restartPolicy = "Never"
     | .containers[0] |= (del(.args, .ports, .startupProbe, .livenessProbe, .readinessProbe)
       | .image |= sub("(:[^:/@]+)?(@.+)?$"; ":" + $new)
       | .command = ["sleep", "infinity"]))}' > sibyl-scope-backfill.json

kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=0
kubectl apply -n sibyl -f sibyl-scope-backfill.json
kubectl wait -n sibyl --for=condition=Ready pod/sibyl-scope-backfill --timeout=10m
kubectl exec -n sibyl sibyl-scope-backfill -- sibyld migrate scope-backfill
kubectl exec -n sibyl sibyl-scope-backfill -- sibyld migrate scope-backfill --apply
kubectl delete pod -n sibyl sibyl-scope-backfill

helm repo update
helm upgrade sibyl sibyl/sibyl -n sibyl -f values-sibyl.yaml --version "$NEW"
# Only with autoscaling, which never starts from zero
kubectl scale deployment -n sibyl -l app.kubernetes.io/name=sibyl --replicas=1
```

```bash [Without Docker]
sibyl down    # or stop the service that you installed
cp -R ~/.sibyl/data/surreal ~/sibyl-before-upgrade    # delete it when all is well
uv tool install --upgrade sibyld
sibyl serve    # converts the database; press Ctrl+C when the server runs
SIBYL_SURREAL_DATA_DIR=~/.sibyl/data/surreal sibyld migrate scope-backfill
SIBYL_SURREAL_DATA_DIR=~/.sibyl/data/surreal sibyld migrate scope-backfill --apply
sibyl serve --background
```

:::

With a Compose file of your own, do as on your own machine, but use the name that your file gives
the API service, and start the new version the way you usually do.

### Upgrade With the Server Running

If you can't stop it, a server on version 1.7.0 or later can keep running while you apply, unless
its database is embedded. Apply once more after the upgrade, for what was saved in between. Until
then the old server hides what was taken out of documentation sources. Ask people not to move
anything to another project during that time. A memory that somebody moves can keep the scope of its
old project: on 1.7.0 always, and on later versions if the migration writes it at that very moment.
Then only those who can open both projects read it. Another run doesn't repair that, but moving the
memory away and back on the new version does.

### Who Can Read Them Afterwards

Each memory gets the first of these that applies:

1. The scope it was captured with, when the original capture still exists, or an old copy of the
   memory's own data names it.
2. The readers of the task it is a note on, or of the memory it was taken out of, if they have any.
   So on a task that only one person can read, that person gets the notes of others as well, and
   whoever wrote one can't read it any more. A note in another project than its task keeps the
   readers of that project.
3. The whole organization, for a page of a documentation source.
4. The members of its project.
5. The member who wrote it. A bot keeps what it wrote.
6. The organization's owner. That includes what somebody wrote who has left since, unless they had
   marked it private or captured it.

A capture was private unless its writer said otherwise. So a memory outside every project whose
capture can't be found any more belongs to whoever wrote it, also after they have left, and never to
the owner. In a project it stays with the project's members, even if it was captured privately.

If an organization has no owner, the command says how to give it one. With several, you choose one
for the last step. `sibyl org members list <org> --json` shows the user IDs:

```bash
sibyld migrate scope-backfill --org-id <org-uuid> --owner <user-id> --apply
```

When the command says `would stamp 0 row(s)`, it has nothing left to write. A server in use rarely
gets there again, because new tasks and notes in a project are stored without a scope: their project
says who reads them. Applying it to them changes nobody's access.

A count of 0 does not mean that every memory has a reader. The line after it counts the ones that
nobody can read, and names the reason:

- No member wrote it, and you have not chosen the owner who takes it.
- It is marked private, and nothing says whose it is.
- Somebody kept it private who can't open it any more, because they left the organization or can't
  open its project. It stays theirs.
- Its scope lets nobody in. `public` and the old `shared` are like that, and so is a scope for a
  project or a team that doesn't say which one.
- What says who reads it is damaged. Its `project_id` isn't text, or an old copy of the memory's
  data can't be read and is the only place that names a scope, a project or the person it is private
  to. The migration doesn't guess what was meant.
- The capture or memory it was taken from is gone or was replaced, or its readers can't read that
  one.

Only the first of these changes when you run the command again, with `--owner`. Memories that were
corrected or replaced are hidden on purpose, and have a line of their own.

A memory that already named the whole organization is left as it is. That does not mean that
everybody can read it, because its project, or what it was taken from, can still keep people out. So
the command says how many of these every member reads, how many only some do, and how many nobody
does.

To take the migration back, run it with `--reverse --apply`. Each memory gets back the scope, the
project and the owner that it had. A memory that somebody moved since then keeps the readers it has.
Some of the oldest memories held a second copy of their data. The migration merges it into the
memory, and the way back doesn't take it apart again.

## Old Captures in the `shared` Scope

This matters only to operators of a server first installed before version 1.4.3. Captures in the
retired `shared` scope are still stored, but nobody can read them. A migration moves each one to the
team its key names, if its author still belongs to that team or is an admin. The rest stay hidden,
with their text and history kept. Run it once per organization. It previews until you add `--apply`:

```bash
sibyld migrate retire-shared --org-id <org-uuid>
sibyld migrate retire-shared --org-id <org-uuid> --apply
```

It prints a JSON receipt with a decision for each capture, and exits non-zero after an error or a
conflicting write. Run it again to handle the ones that are left.
