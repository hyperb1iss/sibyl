---
title: Pending Writes
description: Recover writes the server did not confirm
---

# Pending Writes

When a command such as `sibyl remember` cannot reach the server, the CLI saves the request on this
machine. A later command that reaches the server sends it, though `sibyl context` does not wait to
do so. Most of the time you do nothing.

```bash
sibyl pending-writes list
sibyl pending-writes retry                # send everything that is ready
sibyl pending-writes retry <write-id>     # also one the server refused
sibyl pending-writes discard <write-id>
```

Sending a write twice is safe. Each one carries a unique key, and the server recognizes a request it
has already handled. A memory, a reflection or a synthesis is the exception: it can be saved twice
when the first try arrived but its receipt was lost. If the server notices, the command stops with
`idempotency_reconciliation_required` and names the write. Look for the first copy, then `discard`
the write if you find it, or `retry` it if you do not.

## What needs you

After a command, the CLI prints a line when writes need a decision, or have been waiting for more
than five minutes. `list` puts each one in a class:

| Class             | What it means                                                 | What to do                                    |
| ----------------- | ------------------------------------------------------------- | --------------------------------------------- |
| `retrying`        | A later command sends it again, after up to five minutes      | Nothing                                       |
| `needs_attention` | The server refused it, left a conflict, or kept failing on it | Fix the cause, then `retry` or `discard` it   |
| `unowned`         | No login on this machine can be shown to own it               | `adopt` or `discard` it                       |
| `foreign_server`  | It is meant for a different server                            | Switch to that server's context, or `discard` |
| `corrupt`         | The saved file cannot be read                                 | Repair the file, or `discard` it              |

Writes to the same record are sent in the order you made them, so one that is stuck holds back the
later ones. New memories, tasks, reflections and syntheses do not wait for each other.

A write that the server clearly refuses the first time is not kept, because sending it again would
fail the same way. The command says so when it happens.

## Whose writes are sent

A write is sent only as the account that made it, to the server it was meant for. After you switch
accounts or organizations, earlier writes wait until you sign in again as the same user in the same
organization. A write made with an API key needs that same key, with the same access.

Writes from an old CLI, or made while nobody was signed in, have no owner. Select the context they
were meant for, then claim them:

```bash
sibyl -C <context> pending-writes adopt
```

`adopt` prints how many writes it will send, where and as whom, and asks first. If one of these
writes came from an older login, name it and add `--unverified`, but only when you know it is yours.
A write that has an owner cannot be claimed. If its API key is gone, copy the text out of the file
and discard the write.

## Throwing writes away

`discard` deletes the saved copy for good, without sending it. Take one write by its ID, `--foreign`
for everything meant for another server, or `--rejected` for everything the server refused for good.

The queue is in `~/.config/sibyl/pending_writes`, readable only by you. Copy anything you still need
out of the file first.
