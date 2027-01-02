# Taking the Public Screenshots

How to replace the pictures of the web app in the README and the documentation site.

They show Acme, a team that doesn't exist. One command makes Acme, photographs it and throws it
away:

```bash
pnpm --dir apps/web exec playwright install --only-shell chromium   # once
moon run showcase
```

It replaces these files in `docs/public/screenshots/`:

| Page        | Picture             |
| ----------- | ------------------- |
| `/`         | `web-dashboard.png` |
| `/projects` | `web-projects.png`  |
| `/graph`    | `web-graph.png`     |
| `/tasks`    | `web-tasks.png`     |
| `/entities` | `web-entities.png`  |
| `/search`   | `web-search.png`    |
| `/sources`  | `web-sources.png`   |
| `/net`      | `web-net.png`       |

Look at every picture at full size before you commit it.

## Nothing private can get in

Never photograph a real organization, and never rename real data to make it look generic.

The command starts a server of its own in a new temporary folder, without any of your Sibyl settings
or your home directory. It makes up a password, signs Ada and Grace up, and fills the server through
the API. The browser signs in with that password, which works on no other server. Everything Acme
knows is in `tools/showcase/team.json`.

## Change what Acme does

Edit `tools/showcase/team.json`, where its projects, memories, tasks, folders and conversations are.
To look around without taking pictures, run `uv run python -m tools.showcase.pictures --serve`. It
prints the address and the sign-in, and removes everything when you stop it.

The command uses ports 18100 and 18101. Stop `moon run dev` first if it runs from the same checkout,
because Next.js allows one development server in each folder.
