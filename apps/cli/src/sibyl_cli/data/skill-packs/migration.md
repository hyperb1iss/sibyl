# Moving Sibyl Data Between Servers

`sibyl migrate to-team` copies one project to another Sibyl server, where people can read the
copies. Use it for a single project, and also when several servers become one. It does not read
other memory systems.

`sibyld migrate merge` and `sibyld migrate consolidate` were removed: merging archives left notes
and memories unreadable, and `to-team` moves them so that they can be read. When somebody asks for
one of them, follow [Several servers into one](#several-servers-into-one).

Always show the person the dry run before the real one. Do not start a server for them; ask.

## One project to a team server

The person needs contributor rights in the team's project, and maintainer rights to use `--undo`.
The local data is not changed. Every copy is saved under the account that runs this, whoever wrote
the original.

```bash
sibyl auth login https://sibyl.example.com --context team     # they approve this in a browser
sibyl -C team project create --name "<project name>"          # once, if it does not exist there
sibyl migrate to-team --target-context team --project project_<id> --dry-run
sibyl migrate to-team --target-context team --project project_<id>
```

- It moves memories shared with the project, then tasks, epics, decisions and other authored
  entities with their links. `--no-graph` moves only the memories.
- The person's own private entities move too, and only they can read the copies. `--share-private`
  shows them to the whole project, so ask first.
- It reads the source's database directly, at `ws://localhost:8000/rpc` unless
  `--source-surreal-url` names another one. It finds the login of a server that `sibyl up` started.
  For any other, pass `--source-surreal-user` and set `SIBYL_SOURCE_SURREAL_PASS`. Never put a
  password on the command line.
- If it stops and asks for `--source-user`, pass the person's email on the source server. Ask them
  which account is theirs; do not guess.
- A notice saved with `--expires` keeps its end date. One that has already ended stays behind.
- Run the same command again to finish an interrupted run. Its progress file is under
  `~/.sibyl/migrations`; never delete it to get past an error.
- `--undo` removes what the migration created and nobody has changed since. Try it with `--dry-run`.
- Creation dates become today. The originals are kept with each item.
- Upgrade the team server first. It needs a working embedding key, or new items are found only by
  their exact words.

Afterwards, run `sibyl -C team context "<topic they know>" --project <new-project-id>` a few times
and let them judge the results. The directory stays linked to the old project until they run
`sibyl project link <new-project-id>` with the team context in use.

## What stays on the old server

Tell the person before they start. The dry run counts the first three only.

- Other people's private records in the project.
- Whatever belongs to a team or an agent, because those exist only there.
- Memories taken out of recall, notices that have ended, and anything else with an end date.
- Memories and other entries that are filed under no project.
- Raw memories that are not shared with the project, such as what somebody saved with `--raw` for
  themselves.
- Channels with their messages, documentation sources, and published artifacts.
- Accounts, roles, teams and API keys, and the project's own settings and members.

## Several servers into one

1. Pick the server that stays, and upgrade it.
2. Everybody gets an account there and signs in with `sibyl auth login <url> --context team`.
3. Each person moves their own projects from each old server, one project at a time:

```bash
sibyl -C team project create --name "<project name>"          # prints the new id
sibyl migrate to-team --target-context team --project project_<id> --target-project <new-id> \
  --source-surreal-url ws://<old-server>:8000/rpc --dry-run
sibyl migrate to-team --target-context team --project project_<id> --target-project <new-id> \
  --source-surreal-url ws://<old-server>:8000/rpc
```

- Always pass `--target-project`, and make a new project for each one that moves. Without it, two
  projects with one name end up in one, and there an entry replaces the person's own entry that has
  the same title.
- One person moves each project. A run from a second account copies what the project shares once
  more.
- The database login of a server opens everybody's data on it, so do not pass it on to others who
  used that server. There, whoever runs it moves the projects, and the others save what is private
  to them again on the server that stays.
- The old servers stay until people have looked at the result, and for as long as somebody needs
  what did not move.
