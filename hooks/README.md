# Sibyl Hook for Claude Code

One hook, which runs when a Claude Code session starts or resumes. It shows the agent new messages,
the linked project's active tasks and a few related memories.

`sibyl setup` installs it, so most people never need this folder. To install the version in this
checkout while you work on it, run this and restart Claude Code:

```bash
moon run hooks:install
moon run hooks:uninstall
```

| File               | What it does                                                                     |
| ------------------ | -------------------------------------------------------------------------------- |
| `session-start.py` | The hook. The CLI ships the same file, and a test keeps the two equal            |
| `configure.py`     | Adds the hook to `~/.claude/settings.json`, and leaves everybody else's in place |

[Skills & Hooks](https://hyperb1iss.github.io/sibyl/guide/skills.html) describes what the agent
sees.
