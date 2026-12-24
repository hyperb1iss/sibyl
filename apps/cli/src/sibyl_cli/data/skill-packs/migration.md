# Moving Sibyl Data Between Servers

Pick the lane before you run anything. Both read Sibyl's own data only; archives from other memory
systems or from before 1.0 are not supported.

| The person wants                                         | Use                          |
| -------------------------------------------------------- | ---------------------------- |
| One of their projects on a team server they do not run   | `sibyl migrate to-team`      |
| Several of their own servers merged into one they do run | `sibyld migrate consolidate` |

Always show the person the dry run before the real one. Do not start a server for them; ask.

## One project to a team server

The person needs contributor rights in the team's project, and maintainer rights to use `--undo`.
The local data is not changed. Every copy is saved under the account that runs this, whoever wrote
the original, so if several people share the source server, each should move their own work. Other
people's private records always stay on the source.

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

## Several servers into one

This is for the operator of the target: it needs SSH and Docker access there. The command exports
each source, merges the archives, copies the result over and runs the import as a dry run. Accounts,
sessions and keys on the target are left alone.

```bash
sibyld migrate consolidate \
  --source local=<org-id> --source user@laptop=<org-id> \
  --canonical-org-id <target-org-id> \
  --target-host <ssh-host> --target-sudo
```

- `--plan` prints the steps without running them. Add `--apply` only after a clean dry run.
- Already have the archives? Pass each one with `--archive <file>` instead of `--source`.
- It expects the Compose project in `/opt/sibyl` with a container called `sibyl-backend`.
  `--target-compose-dir`, `--target-service` and `--target-container` change that.
- Exporting from a development server needs the same `SIBYL_SURREAL_URL`, username and password that
  server runs with. Without them the export reads an empty in-memory database.
- Check the result on the target with `sibyld migrate verify <archive> --org-id <target-org-id>`. It
  compares the graph only, so also look up a few raw memories with `sibyl context "<words>" --raw`.
- Take a backup of the target first. Never pass a password on the command line.
