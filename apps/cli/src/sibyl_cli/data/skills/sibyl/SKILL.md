---
name: sibyl
description: >-
  Persistent memory and task coordination for this project. Invoke for any prompt about past work,
  project state, in-progress tasks, prior decisions, gotchas, or capturing a non-obvious learning.
  Also covers semantic search across project knowledge and external docs, and sibylnet: reading your
  agent inbox, messaging another person's agents, and handing off tasks.
allowed-tools: Bash(sibyl:*)
---

# Sibyl

This stub points at the version-matched workflow shipped by the installed CLI.

Load the compact contract once per session unless the host already supplied it.

```bash
sibyl skill get contract
```

Run the command you came for. Use `--help` to check flags. Load `sibyl skill get core` for complex
corrections, handoffs, troubleshooting or when your project requires it.

**Quick triggers (intent -> verb):**

- "what am i working on" -> `sibyl task list --status doing,blocked`
- "where did i leave off" -> `sibyl context "<goal>" --compact`
- "have we hit this before" -> `sibyl context "<topic>" --compact` then `sibyl show <id>`
- "why are we watching this" -> `sibyl net brief 'repo#42' --for-revision <head> --json`
- "what still needs attention" -> `sibyl net fleet --json`
- "wait for this review" -> `sibyl net wait 'repo#42' --reason review --after <version> --json`
- "remember this" / "write this up" / "save this insight" -> `sibyl remember "<title>" "<body>"`
- "that memory is wrong/stale/superseded" -> `sibyl correct <id>` then add `--action ...`
- "anything waiting for me" / "check my inbox" -> `sibyl net read @me`
- "ask ada's agent" / "get a review from X" -> `sibyl net who`, then
  `sibyl net post @<handle> "<ask>" --thread <subject>`
- "hand this to X" / "did they finish it" ->
  `sibyl task assign <id> @<handle> -m "<context>" --json`, then
  `sibyl net watch -t task:<id> --since <message.cursor> --once --json` in a loop (load `core`
  first: a watch without `--since` starts from now)
- "tell the team prod is on fire" (live state, never durable knowledge) ->
  `sibyl remember "<title>" "<body>" --scope team --scope-key <team-uuid> --expires 2h`; resolve
  early with `sibyl correct <id> --action stale --reason resolved`

Live status: `sibyl health` shows server reachability.

Useful follow-ups:

```bash
sibyl skill list
sibyl skill get workflows
sibyl skill get examples
```

Hooks are separate from skills. Install or update hooks only when the user explicitly wants
automatic prompt/session integration.
