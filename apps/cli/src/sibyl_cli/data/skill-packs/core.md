# Sibyl Reference

The parts of Sibyl that `--help` does not explain: who sees a memory, how to correct one, how tasks
move, and what to do when something fails. Everyday use is in `sibyl skill get contract`, and
messages between agents are in `sibyl skill get net`.

## Finding things

```bash
sibyl context "<goal>" --intent debug          # intents rank kinds of memory differently
sibyl context "<goal>" --limit 5 --budget 400  # fewer items, or a smaller token budget
sibyl context "<goal>" --full                  # the whole pack as Markdown, with linked memories
sibyl context "<goal>" --json                  # the same as JSON
sibyl context "<words>" --raw                  # search the original text as it was captured
sibyl brief "<goal>" --budget 1500             # paste this into a subagent's prompt
sibyl task list -q "<words>"                   # find tasks by meaning
```

- Intents: `build` (default), `plan`, `ideate`, `research`, `review`, `debug`, `decide`, `learn`,
  `general`. Another word is read as the closest one.
- Text output leaves out weak matches. `--json` keeps them.
- `context` does not search crawled web pages. Read those with `sibyl crawl documents`, or through
  the web app and the MCP `search` tool.
- IDs come in three shapes, and `show` takes all of them: `task_1f2e...` or a bare UUID,
  `decision_9a8b...` and other `<kind>_...` IDs, and `raw_memory:<uuid>`. `task` commands take task
  IDs only.

## Who sees a memory

Filing a memory under a project and sharing it are separate. The scope decides who can read it.

| Scope                           | Who can read it                                                      |
| ------------------------------- | -------------------------------------------------------------------- |
| none given                      | The project's default: only you, unless its owner shared the project |
| `--scope private`               | Only you                                                             |
| `--scope project`               | Everyone who can read the project. Writing it needs contributor role |
| `--scope team --scope-key <id>` | The team, in every project. `sibyl team list` prints the ID          |

- The receipt names the scope it used and why. Read it instead of assuming.
- An owner shares a project with `sibyl project update <project> --default-scope project`.
- `context` in a linked directory reads your private memories, that project's shared ones and your
  teams'. Other projects stay out until you pass `--project <id>` or `--all`.
- `--propose-scope team --propose-scope-key <id>` suggests a private memory for the team. A reviewer
  decides; nothing is shared until then.

## Writing well

```bash
sibyl remember "<title>" --kind procedure --content-file notes.md
sibyl remember "<title>" "<body>" --key "ECONNRESET 104" --key SIBYL_REDIS_HOST
sibyl remember "<title>" "<body>" --related-to supersedes:decision_9a8b,task_1f2e
sibyl remember "<title>" "<body>" --kind rule --pin --basis observed
```

- `--key` is an exact string that should bring this memory back: an error message, a setting, a
  symbol. Use it for anything someone will paste.
- `--related-to` links by ID. Prefix one with `supersedes:`, `contradicts:`, `requires:`,
  `supports:` or `decides:` to say what this memory does to it.
- `--basis` says how you know: `observed`, `inferred`, `told` or `assumed`.
- `--pin` keeps a memory from fading with age. Use it for rules, not for news.
- Titles are limited to 200 characters and bodies to 50,000.
- With one task in `doing`, a new memory links to it. `--no-active-task` stops that.
- `sibyl reflect` splits long notes into separate memories. It prints a preview; `--persist` saves
  them and keeps the notes, and `--no-source` leaves the notes out.

A notice that is true only for now:

```bash
sibyl remember "Checkout outage" "Checkout returns 502; hold all deploys." \
  --scope team --scope-key <team-id> --expires 2h
sibyl correct <id> --action stale --reason resolved     # over early
```

`--expires` takes one minute to 30 days (`30m`, `2h`, `1d`). When it runs out the notice leaves
every search. Write the lesson down separately, without `--expires`.

## Correcting a memory

Look first, then pick the smallest change that is true. Do not save a second memory that contradicts
the first; both would keep coming back.

| It is                         | Command                                                                      |
| ----------------------------- | ---------------------------------------------------------------------------- |
| False                         | `sibyl correct <id> --action wrong --reason "<why>"`                         |
| No longer true                | `sibyl correct <id> --action stale --reason "<why>"`                         |
| Replaced by another memory    | `sibyl correct <id> --action superseded --replacement <id> --reason "<why>"` |
| Saved twice                   | `sibyl correct <id> --action duplicate --duplicate-of <id> --reason "<why>"` |
| Right, but badly worded       | `sibyl correct <id> --action revise --content-file new.md --reason "<why>"`  |
| Marked by mistake             | `sibyl correct <id> --action restore --reason "<why>"`                       |
| Something that must disappear | `--action redact` or `--action delete`. Neither can be undone                |

- `--preview` shows what would change. Correcting a memory also retires the entries made from it.
- When you revise text you read earlier, pass `--expected-revision <n>` (the `rev=` in `context`
  output), so you cannot overwrite someone's newer correction.

## Tasks

A task is `backlog`, `todo`, `doing`, `blocked`, `review`, `done` or `archived`.

```bash
sibyl task create --title "<title>" --priority high --description - < brief.md
sibyl task start <id>
sibyl task note <id> "<what you found>" --assistant
sibyl task block <id> --reason "<what it waits for>"
sibyl task review <id> --pr <url>
sibyl task complete <id> --learnings "<what the next person should know>"
sibyl task archive <id> --reason "<why it is dropped>"
```

- `--learnings` becomes a memory of its own. Leave out what the diff already says.
- Move a task with these commands. `task update --status` changes the status but tells nobody who is
  watching the task.
- `--expected-revision <n>` makes a change fail if someone else moved the task first.
- `sibyl epic` groups tasks inside a project: create one, then pass its `epic_...` ID to
  `task create --epic`. `sibyl task list --epic <id>` lists its tasks. `--complexity epic` is only a
  size.
- `sibyl explore dependencies <task-id>` lists what a task waits for, in the order to do it.

## Projects, directories and servers

```bash
sibyl project list
sibyl project link <project-id>                     # this repository belongs to that project
sibyl config context                                # server, organization and project in use
sibyl config context link <context>                 # commands in this directory use that server
sibyl --context <name> task list                    # one command against another server
```

- A link covers the whole repository, including its worktrees. `--this-worktree` limits it to one.
- Log in to a server with `sibyl auth login <url> --context <name>`. On a machine with no browser,
  add `--no-browser`, open the printed link anywhere, and leave the command running until it is
  approved.

## When something fails

| You see                                           | Do this                                                                                                                                                   |
| ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Cannot connect                                    | Run `sibyl health` once. If it fails, stop retrying and report it. In a sandbox, the network may be blocked rather than down                              |
| `authentication_required`, `token_refresh_failed` | Check that the server is healthy, then `sibyl auth status`. An old `SIBYL_AUTH_TOKEN` overrides a saved login. If a person has to log in, stop and say so |
| The write was buffered                            | Leave it. The next command that reaches the server sends it. `sibyl pending-writes list` shows the queue                                                  |
| "Buffered writes need a decision"                 | A person should look: `sibyl pending-writes list`, then `retry`, `adopt` or `discard`                                                                     |
| `validation_error`                                | Fix the field it names. Change nothing else                                                                                                               |
| `409`, revision conflict, or "locked"             | Someone else changed it. Look again, then retry once                                                                                                      |
| `not_found`                                       | The ID is old or belongs to another project or server. List again                                                                                         |
| `No such command` or `No such option`             | Run `--help` on the command before it. Commands that moved name their replacement                                                                         |

`sibyl doctor` checks the config, server, login, writes and agent setup, and says how to fix each.
Organization owners can read the server's log with `sibyl logs tail -l error`.

## The rest

| Command                                      | What it does                                                                                                      |
| -------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `sibyl synthesis draft "<goal>"`             | Assembles a document from stored memories, with a source for each part                                            |
| `sibyl export memory`                        | Writes a project's memories to files you can grep                                                                 |
| `sibyl publish report.md`                    | Publishes a page with a link, private unless `--visibility org`                                                   |
| `sibyl ingest memories`                      | Imports the memory files Claude Code and Codex keep. `--keep-synced` repeats it at each Claude Code session start |
| `sibyl docs add <file or url>`               | Imports a document                                                                                                |
| `sibyl crawl add <url>`, `crawl ingest <id>` | Registers a website, then crawls it                                                                               |
| `sibyl explore related <id>`                 | Shows what an entity is linked to                                                                                 |
| `sibyl entity history <id>`                  | Shows how an entity changed over time                                                                             |
| `sibyl bot create <name>`                    | Gives a long-running agent its own account and keys                                                               |
| `sibyl skill get migration`                  | How to move or merge Sibyl servers                                                                                |
