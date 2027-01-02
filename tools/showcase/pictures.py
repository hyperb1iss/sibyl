"""Take the public pictures of the web app, from a made-up team called Acme.

The command starts its own server in a new folder, fills it through the API and
throws it away afterwards. The pictures come from that server alone: nobody else
has the password it makes up.
"""

# ruff: noqa: S311

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import os
import random
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from surrealdb import AsyncSurreal

from sibyl_core.backends.surreal.embedded_files import NEW_FOLDER
from tools.baselines.common import emit

TEAM: dict[str, Any] = json.loads(Path(__file__).with_name("team.json").read_text())
AGENTS = {"ada": "claude-code", "grace": "codex"}
EMAIL = "{}@acme.example"
ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "apps/web"
API_PORT, WEB_PORT = 18100, 18101
API_URL, WEB_URL = f"http://127.0.0.1:{API_PORT}", f"http://localhost:{WEB_PORT}"
#: What each step adds, and the pictures that can be taken once it is there.
QUIET = ("net", "projects", "tasks", "entities", "search", "sources")
LIVE = ("dashboard",)
CROWDED = ("graph",)
#: The share of memories and tasks that is more than a day old.
BEFORE_TODAY = 0.7


class Team:
    """Two signed-in people and what they do through the server's own API."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=f"{API_URL}/api", timeout=120)
        self.tokens: dict[str, str] = {}
        self.projects: dict[str, str] = {}

    def call(
        self, who: str | None, path: str, body: Any = None, method: str = "", **params: Any
    ) -> Any:
        headers = {"Authorization": f"Bearer {self.tokens[who]}"} if who else {}
        method = method or ("GET" if body is None else "POST")
        answer = self.http.request(method, path, json=body, params=params, headers=headers)
        self.http.cookies.clear()
        if answer.is_error:
            raise SystemExit(f"{method} {path}: {answer.status_code} {answer.text[:300]}")
        return answer.json()

    def sign_up(self, password: str) -> None:
        def account(who: str, **extra: str) -> str:
            body = {"email": EMAIL.format(who), "name": who.title(), "password": password}
            return self.call(None, "/auth/local/signup", body | extra)["access_token"]

        self.tokens["ada"] = account("ada")
        acme = self.call("ada", "/orgs", {"name": "Acme", "slug": "acme"})
        self.tokens["ada"] = acme["access_token"]
        # Or the welcome tour would cover every picture.
        seen = {"preferences": {"is_onboarded": True}}
        self.call("ada", "/users/me/preferences", seen, method="PATCH")
        guest = {"email": EMAIL.format("grace"), "role": "admin"}
        invitation = self.call("ada", "/orgs/acme/invitations", guest)
        token = invitation["invitation"]["accept_url"].split("/")[-2]
        self.tokens["grace"] = account("grace", invite_token=token)

    def sign_in(self, password: str) -> None:
        for who in AGENTS:
            body = {"email": EMAIL.format(who), "password": password}
            self.tokens[who] = self.call(None, "/auth/local/login", body)["access_token"]
            self.tokens[who] = self.call(who, "/orgs/acme/switch", {})["access_token"]
        rows = self.call("ada", "/entities", entity_type="project", page_size=100)["entities"]
        self.projects = {row["name"]: row["id"] for row in rows}

    def save(self, who: str, project: str | None, kind: str, title: str, text: str) -> str:
        place = {"project_id": self.projects[project], "memory_scope": "project"} if project else {}
        body = {
            "name": title,
            "description": text,
            "content": text,
            "entity_type": kind,
            "metadata": place,
            "skip_conflicts": True,
        }
        return self.call(who, "/entities", body, sync="true")["id"]

    def add_task(self, project: str, title: str, status: str, priority: str, who: str) -> None:
        body = {
            "title": title,
            "project_id": self.projects[project],
            "status": status,
            "priority": priority,
            "assignees": [who] if status == "doing" else [],
        }
        self.call("ada", "/tasks", body)

    def play(self, steps: list[list[str]], pause: float) -> None:
        for who, action, *rest in steps:
            if action == "save":
                self.save(who, *rest)
            elif action == "finish":
                project, learnings = rest
                query = {"entity_type": "task", "project_ids": self.projects[project]}
                rows = self.call("ada", "/entities", page_size=100, **query)["entities"]
                task = next(row for row in rows if row["metadata"].get("status") == "doing")
                self.call(who, f"/tasks/{task['id']}/complete", {"learnings": learnings})
            else:
                channel, thread, text = rest
                body = {
                    "channel": channel,
                    "thread": thread,
                    "body": text,
                    "kind": "decision" if action == "decide" else "message",
                    "agent": AGENTS[who],
                    "session": f"{who}-1",
                }
                self.call(who, "/net/messages", body)
            time.sleep(pause)

    def build(self, password: str) -> None:
        self.sign_up(password)
        for name, text in TEAM["projects"].items():
            self.projects[name] = self.save("ada", None, "project", name, text)
        for name, folder, *_ in TEAM["sources"]:
            body = {"name": name, "url": f"file://{folder}", "source_type": "local"}
            self.call("ada", "/sources", body)
        memories = [(p, *row) for p, rows in TEAM["memories"].items() for row in rows]
        people = itertools.cycle(("ada", "ada", "grace"))
        tasks = [(p, *row) for p, rows in TEAM["tasks"].items() for row in rows]
        more = TEAM["more_tasks"]
        statuses = [s for s, count in more["statuses"].items() for _ in range(count)]
        names = list(self.projects)
        for n, status in enumerate(statuses):
            verb = more["verbs"][n % 12]
            thing = more["things"][(n * 5 + n // 12) % 12]
            priority = random.choice(("high", "medium", "medium", "low"))
            tasks.append((names[n % len(names)], f"{verb} {thing}", status, priority))
        # Memories come last: the memory page starts with the newest changes.
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda row, who: self.add_task(*row, who), tasks, people))
            list(pool.map(lambda row, who: self.save(who, *row), memories, people))
        self.play(TEAM["earlier"], 0)

    def fill_map(self) -> None:
        """Add the many small memories that only the picture of the graph needs."""
        sizes, kinds = TEAM["map"]["sizes"], TEAM["map"]["kinds"]
        rows = [
            (project, random.choices(list(kinds), list(kinds.values()))[0], n + 1)
            for project, count in sizes.items()
            for n in range(count)
        ]
        random.shuffle(rows)

        def add(row: tuple[str, str, int]) -> None:
            project, kind, n = row
            title = f"{project}: {kind.replace('_', ' ')} {n}"
            self.save("ada", project, kind, title, title)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(add, rows))


@contextmanager
def running(
    name: str, command: list[str], folder: Path, ready: str, **more: str
) -> Generator[None]:
    """Run a command with its home in the folder and none of this machine's settings."""
    with suppress(httpx.TransportError):
        httpx.get(ready, timeout=5)
        raise SystemExit(f"Something else already answers at {ready}. Stop it first.")
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("SIBYL_", "NEXT_"))}
    env = keep | {"HOME": str(folder), "BROWSER": "true"} | more
    place = WEB if name == "web" else folder

    def tail() -> str:
        return (folder / f"{name}.log").read_text()[-2000:]

    with (folder / f"{name}.log").open("a") as log:
        process = subprocess.Popen(  # noqa: S603
            command, env=env, cwd=place, stdout=log, stderr=log
        )
    try:
        for _ in range(120):
            if process.poll() is not None:
                raise SystemExit(tail())
            try:
                httpx.get(ready, timeout=30).raise_for_status()
                break
            except httpx.HTTPError:
                time.sleep(0.5)
        else:
            raise SystemExit(f"Nothing answers at {ready}. Its log is:\n{tail()}")
        yield
    finally:
        process.terminate()
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def api(folder: Path) -> Any:
    command = [str(Path(sys.executable).with_name("sibyld")), "serve", "--embedded"]
    return running(
        "api",
        [*command, "-p", str(API_PORT)],
        folder,
        f"{API_URL}/api/health",
        SIBYL_EMBEDDED_DATA_DIR=str(folder / "surreal"),
        SIBYL_ENVIRONMENT="development",
        SIBYL_MOCK_LLM="true",
        SIBYL_MOCK_EMBEDDINGS="true",
        SIBYL_PUBLIC_URL=WEB_URL,
    )


def web(folder: Path) -> Any:
    command = [str(WEB / "node_modules/.bin/next"), "dev", "--port", str(WEB_PORT)]
    return running(
        "web",
        command,
        folder,
        f"{WEB_URL}/login",
        # Each of these falls back to the port of a real server.
        SIBYL_BACKEND_URL=API_URL,
        SIBYL_API_URL=f"{API_URL}/api",
        NEXT_PUBLIC_WS_URL=f"ws://localhost:{API_PORT}/api/ws",
        # It would write its settings into the folder while that is being removed.
        NEXT_TELEMETRY_DISABLED="1",
    )


def photograph(names: tuple[str, ...], password: str) -> None:
    subprocess.run(  # noqa: S603
        ["node", "scripts/capture-showcase.mjs", WEB_URL, *names],  # noqa: S607
        cwd=WEB,
        env=os.environ | {"SHOWCASE_EMAIL": EMAIL.format("ada"), "SHOWCASE_PASSWORD": password},
        check=True,
    )


async def spread_over_days(folder: Path) -> None:
    """Move what was just saved into the past, most of it to earlier days."""
    now = datetime.now(UTC)
    files = {name: (count, hours) for name, _, count, hours in TEAM["sources"]}

    def age(table: str, talk: Iterator[int]) -> timedelta:
        if table == "net_messages":
            return timedelta(minutes=next(talk))
        if random.random() < BEFORE_TODAY:
            return timedelta(hours=random.uniform(30, 96))
        return timedelta(hours=20 * random.random() ** 1.6, minutes=12)

    connection: Any = AsyncSurreal(f"surrealkv://{folder / 'surreal' / NEW_FOLDER}")
    async with connection as db:

        async def ask(question: str) -> Any:
            return (await db.query(question))[0]

        await db.use("showcase", "showcase")
        for namespace in (await ask("INFO FOR ROOT;"))["namespaces"]:
            await db.use(namespace, "showcase")
            for database in (await ask("INFO FOR NS;"))["databases"]:
                await db.use(namespace, database)
                tables = (await ask("INFO FOR DB;"))["tables"]
                for table in ("entity", "raw_captures", "net_messages"):
                    if table not in tables:
                        continue
                    question = f"SELECT id, created_at FROM {table} ORDER BY created_at;"  # noqa: S608
                    talk = iter(range(17, 0, -3))
                    for row in await ask(question):
                        at = {"id": row["id"], "at": now - age(table, talk)}
                        await db.query("UPDATE $id SET created_at = $at;", at)
                if "crawl_sources" not in tables:
                    continue
                for row in await ask("SELECT id, name FROM crawl_sources;"):
                    count, hours = files.get(row["name"], (None, None))
                    if count:
                        read = {"id": row["id"], "n": count, "at": now - timedelta(hours=hours)}
                        await db.query(
                            "UPDATE $id SET crawl_status = 'completed', document_count = $n,"
                            " chunk_count = $n * 6, last_crawled_at = $at;",
                            read,
                        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--serve", action="store_true", help="Take no pictures; keep the team up to look around"
    )
    args = parser.parse_args()
    random.seed(7)
    # Stop the servers too when this command is told to end.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    password = secrets.token_urlsafe(18)
    with tempfile.TemporaryDirectory(prefix="sibyl-showcase-") as name:
        folder = Path(name).resolve()
        with api(folder):
            Team().build(password)
        asyncio.run(spread_over_days(folder))
        with api(folder), web(folder):
            team = Team()
            team.sign_in(password)
            if args.serve:
                team.play(TEAM["now"], 0)
                emit(f"{WEB_URL}\n{EMAIL.format('ada')}\n{password}\nStop with Ctrl-C.")
                sys.stdout.flush()
                signal.pause()
            photograph(QUIET, password)
            team.play(TEAM["now"], 5)
            photograph(LIVE, password)
            team.fill_map()
            photograph(CROWDED, password)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
