---
title: Finding It Again
description: Which command to use, how to read the answer, and what to do when nothing comes back
---

# Finding It Again

Ask Sibyl in your own words, and it returns the memories, decisions and tasks that matter for what
you are doing. This page shows which command to use, how to read the answer, and what to do when
nothing comes back.

```bash
sibyl context "payments fail after a deploy" --intent debug
```

It matches by meaning as well as by words, so "login security" can find a memory about OAuth tokens.

## Which Command to Use

| You want                                         | Use                                                                                  |
| ------------------------------------------------ | ------------------------------------------------------------------------------------ |
| What matters for the work you are about to do    | `sibyl context "<goal>"`                                                             |
| One result in full, with its links               | `sibyl show <id>`                                                                    |
| The whole text of all results, for another agent | `sibyl context "<goal>" --full --budget 1500`                                        |
| All tasks, or tasks about something              | `sibyl task list`, `sibyl task list -q "<words>"`                                    |
| Every decision, rule or other type               | `sibyl entity list --type decision`                                                  |
| What replaced, caused or depends on something    | `sibyl explore related <id>`                                                         |
| One passage of a document in a source            | The **search** page of the web app, or the MCP [`search`](../api/mcp-search.md) tool |
| The words you once typed, exactly                | `sibyl context "<words>" --raw`                                                      |

`--raw` searches one scope at a time: your private captures, unless you add
`--scope project --scope-key <project-id>`.

From an MCP client, call [`context`](../api/mcp-context.md) for the first row and
[`search`](../api/mcp-search.md) for a plain list that you can filter by type, language or date.

## Where It Looks

In a directory [linked to a project](./projects-and-tasks.md#create-and-link-a-project),
`sibyl context` reads that project's shared memories, your own private ones, and those of your
teams. `--project <id>` reads another project, and `--all` reads every project you can access.

Without a link or a default project, it reads nothing and says so:

```
✗ No project for this directory, so nothing was read.
→ Find a project id with: sibyl project list
→ Scope it: --project <id>, or link the directory with: sibyl project link <id>
→ Or read every project you can access on purpose: --all
```

It includes documents you imported with [`sibyl docs`](../cli/sources.md#docs) and the files of
[server folders](./sources.md#local-folders), but not the pages of a
[website that was crawled](./sources.md#websites).

## Read the Answer

Each result is one line, wrapped here to fit the page:

```
project=project_4f1d7a20c9be
error_pattern_9c2f61d0a7e4 error_pattern src=0b7c1f7e-6a5d-4c0e-9a86-1d5f0f3f9c11 rev=1
  as_of=2026-03-02 scope=project | Checkout returns 502 when the payment worker starts before its
  queue | The worker connects once at startup and never retries, so every payment fails until it is
  restarted. Fix: start the queue first, or set WORKER_RETRY=true. …
```

The first line names the project that was read. After it, the best match comes first. Each line has
three parts, separated by `|`: the facts about the memory, its title, and the start of its text.

| Fact          | Meaning                                                                                              |
| ------------- | ---------------------------------------------------------------------------------------------------- |
| the first two | The ID, for `sibyl show`, and the [type](./knowledge-graph.md#entity-types). A task's status follows |
| `as_of`       | When the memory was last changed. Check an old one before you rely on it                             |
| `valid`       | Since when the statement is true, if the writer said so                                              |
| `scope`       | [Who can read it](./sharing-memory.md)                                                               |
| `project`     | The project it belongs to, when that is not the one you asked for                                    |
| `expires`     | A [notice](./sharing-memory.md#time-boxed-team-notices) that ends by itself                          |
| `src`, `rev`  | Where the text came from, and the revision of this entry                                             |

The previews stay near 800 tokens, so that an agent can afford to look. `--limit` asks for fewer or
more results (12 by default, at most 50), and `--budget` for shorter or longer output. Weak matches
are left out, and `--json` shows them too. [The reference](../cli/memory.md#context) has all
options.

## Ask Better

- **Describe the work, not a keyword.** "How do we handle database timeouts in the worker" gives
  Sibyl more to match than "timeout".
- **Paste exact strings.** Error messages, settings and function names are also matched word for
  word.
- **Say what kind of work it is.** `--intent debug` puts known errors first, `plan` puts plans and
  ideas first, `review` puts rules first. `build` is the default.
- **Say when.** With "last month" or "3 weeks ago" in the question, memories from that time come
  first.

## When Nothing Comes Back {#troubleshooting}

**`No matching memories.`**

1. Look at the first line of the answer. If it names the wrong project, use `--project` or `--all`.
2. Use words that you expect in the text itself, such as an error message.
3. Check the organization with `sibyl org list`. Nothing crosses from one to another.

**You know the memory exists.** Read it with `sibyl show <id>`:

- **`Not found: No entity or raw memory matches`:** the ID is wrong, or you may not read it. A
  colleague's private memory looks the same as one that does not exist.
- **It opens, and you saved it a moment ago:** indexing takes a little while. `--wait-searchable` on
  `sibyl remember` waits for it.
- **It opens, and it is old:** a newer memory may have replaced it. Check with
  `sibyl explore related <id> --rel SUPERSEDES`, and `sibyl correct <id>` for its corrections.
- **It opens, and it is current:** then it lacks the words people ask with. Add them with
  `sibyl correct <id> --action revise`, and see
  [How to Write One](./capturing-knowledge.md#how-to-write-one).

**The results are beside the point.** Say more about what you are doing, and choose an intent. With
`--full`, add `--no-related` to drop memories that are only linked to a match.

**It finds exact words, but never the meaning.** The server has no working
[embedding provider](../deployment/environment.md#embeddings). Without one, only words match.
`sibyl debug status` shows the state of the server to an owner. After a change of the embedding
model, memories are found by words alone until the server has processed them again.

## How Results Are Chosen

Sibyl searches in four ways at once: by meaning, by words, by exact
[key](./capturing-knowledge.md#how-to-write-one), and through
[links](./knowledge-graph.md#relationships) from the best matches. A memory that does well in
several of them comes first. Then the order is adjusted. Newer memories, tasks in progress and
memories from your project move up. Superseded and retired memories are removed. An old memory loses
at most 90% of its score, so a good match from last year can still win.

[Retrieval System Architecture](../architecture/retrieval-system.md) has the details.
