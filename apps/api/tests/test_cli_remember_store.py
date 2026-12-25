"""`sibyl remember` against the routes and the real stores.

It stores the text first and the entry after that, in two requests, so both have
to end with the same readers. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from click.testing import Result
from sibyl_cli import client as cli_client, memory as cli_memory, pending_writes
from sibyl_cli.main import app as cli
from typer.testing import CliRunner

from sibyl.api.routes import memory as memory_routes
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_private_rows_store import as_stored
from tests.test_routes_taken_titles_store import MINE, THEIRS, TITLE, opened_by, stored_as
from tests.test_routes_task_notes_store import store, stored_ids, world as world  # noqa: PLC0414

SERVER = "http://sibyl.test/api"


class _Routes(httpx.AsyncBaseTransport):
    """Answers a CLI, which has an event loop of its own, in the loop of the stores."""

    def __init__(self, world: SimpleNamespace, loop: asyncio.AbstractEventLoop) -> None:
        self._routes = httpx.ASGITransport(app=world.app)
        self._loop = loop

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async def answer() -> tuple[int, httpx.Headers, bytes]:
            response = await self._routes.handle_async_request(request)
            return response.status_code, response.headers, await response.aread()

        work: Awaitable[tuple[int, httpx.Headers, bytes]] = asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(answer(), self._loop)
        )
        status, headers, content = await work
        return httpx.Response(status, headers=headers, content=content, request=request)


@pytest.fixture(autouse=True)
def nobodys_home(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The CLI keeps its login and its queue at home, and links folders to projects."""
    for variable in ("SIBYL_API_URL", "SIBYL_AUTH_TOKEN", "SIBYL_CONTEXT"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    world.app.include_router(memory_routes.router, prefix="/api")


async def sibyl(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    person: str,
    *command: str,
    piped: str | None = None,
) -> Result:
    """Run a command the way this person's terminal does."""
    client = cli_client.SibylClient(base_url=SERVER, auth_token=token_for(world, person))
    routes = _Routes(world, asyncio.get_running_loop())

    async def connected() -> httpx.AsyncClient:
        if client._client is None or client._client.is_closed:
            client._client = httpx.AsyncClient(
                transport=routes, base_url=client.base_url, headers=client._default_headers()
            )
        return client._client

    monkeypatch.setattr(client, "_get_client", connected)
    monkeypatch.setattr(cli_memory, "get_client", lambda: client)
    return await asyncio.to_thread(CliRunner().invoke, cli, list(command), input=piped)


async def remember(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, content: str, *options: str
) -> Result:
    return await sibyl(
        world,
        monkeypatch,
        world.ada,
        *("remember", TITLE, content, "--kind", "pattern", "--wait-searchable", *options),
    )


async def recalled_by(world: SimpleNamespace, text: str, teams: list[str]) -> set[str]:
    """Who gets this text from raw recall, in any scope that they can name."""
    spaces = [("private", None), ("project", world.shared), *(("team", team) for team in teams)]
    people = set()
    for name in ("ada", "grace", "vic"):
        async with client_for(world, getattr(world, name)) as client:
            for scope, key in spaces:
                answer = await client.post(
                    "/api/memory/raw/recall",
                    json={"query": TITLE, "memory_scope": scope, "scope_key": key, "limit": 50},
                )
                if answer.status_code == 403:
                    continue
                assert answer.status_code == 200, answer.text
                if text in {memory["raw_content"] for memory in answer.json()["memories"]}:
                    people.add(name)
    return people


async def share_new_memories(world: SimpleNamespace, scope: str) -> None:
    await world.auth.execute_query(
        "UPDATE projects SET default_memory_scope = $scope WHERE graph_project_id = $project;",
        scope=scope,
        project=world.shared,
    )


async def entry_id(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> str:
    """Where Ada's next entry with this title would go."""
    before = await stored_ids(world)
    saved = await remember(world, monkeypatch, "First.", "--project", world.shared)
    assert saved.exit_code == 0, saved.output
    (row,) = await stored_ids(world) - before
    await world.graph.entity_manager.delete(row)
    await world.content.execute_query(
        "DELETE raw_captures WHERE organization_id = $org;", org=world.id
    )
    return row


async def stored_texts(world: SimpleNamespace, text: str) -> int:
    return len(
        await world.content.execute_query(
            "SELECT uuid FROM raw_captures WHERE raw_content = $text;", text=text
        )
    )


@pytest.mark.parametrize("shares", [True, False], ids=["sharing", "keeping"])
@pytest.mark.parametrize(
    "audience",
    [
        *(None, "private", "project", "team_in_project", "unnamed"),
        *("between_projects", "delegated", "organization"),
    ],
)
async def test_a_save_without_a_scope_has_the_readers_of_its_entry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, audience: str | None, shares: bool
) -> None:
    """The text and the entry are read by the same people, and by nobody new."""
    await share_new_memories(world, "project" if shares else "private")
    row = await entry_id(world, monkeypatch)
    here = ("--project", world.shared)
    if audience is None:
        saved = await remember(world, monkeypatch, MINE, *here)

        assert saved.exit_code == 0, saved.output
        everybody = {"ada", "grace"} if shares else {"ada"}
        assert await opened_by(world, row) == everybody
        assert await recalled_by(world, MINE, []) == everybody
        return
    place, scope = await stored_as(world, audience)
    await store(
        world,
        Entity(
            id=row,
            entity_type=EntityType.PATTERN,
            name=TITLE,
            content=THEIRS,
            created_by=world.ada,
            metadata={**place, **scope},
        ),
    )
    readers, before = await opened_by(world, row), await as_stored(world, row)
    teams = [scope["scope_key"]] if audience == "team_in_project" else []

    saved = await remember(world, monkeypatch, MINE, *here)

    assert await opened_by(world, row) == readers
    nameable = audience not in ("between_projects", "delegated", "organization")
    if audience == "private" or (shares and nameable):
        assert saved.exit_code == 0, saved.output
        assert (await as_stored(world, row))[1] == MINE
        assert await recalled_by(world, MINE, teams) == readers
        return
    # Nobody chose to show this text to the readers of that entry, or the
    # request for the entry could not name them.
    assert saved.exit_code == 1, saved.output
    assert ("--scope" in saved.stderr) is nameable
    assert "Use another title for a new entry" in " ".join(saved.output.split())
    assert await as_stored(world, row) == before
    assert (await stored_texts(world, MINE), pending_writes.pending_write_count()) == (0, 0)


async def test_a_private_entry_stays_private_when_it_is_saved_again(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project shares new memories, and this one isn't new."""
    await share_new_memories(world, "project")
    here = ("--project", world.shared)
    before = await stored_ids(world)
    first = await remember(world, monkeypatch, THEIRS, *here, "--scope", "private")
    (row,) = await stored_ids(world) - before

    again = await remember(world, monkeypatch, MINE, *here)

    assert (first.exit_code, again.exit_code) == (0, 0), again.output
    assert "Scope: private (the entry with this title keeps its readers)" in again.output
    assert await stored_ids(world) - before == {row}
    assert (await as_stored(world, row))[1] == MINE
    assert await opened_by(world, row) == {"ada"}
    assert await recalled_by(world, MINE, []) == {"ada"}


@pytest.mark.parametrize("kind", ["pattern", "epic"])
async def test_text_that_its_entry_refuses_is_not_stored(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Ada names fewer readers than her pattern has, and the epic is Grace's."""
    await share_new_memories(world, "project")
    here = ("--project", world.shared, "--kind", kind)
    scope = ("--scope", "private") if kind == "pattern" else ()
    writer = world.ada if kind == "pattern" else world.grace
    saved = await sibyl(
        world, monkeypatch, writer, "remember", TITLE, THEIRS, "--wait-searchable", *here
    )
    assert saved.exit_code == 0, saved.output

    refused = await sibyl(
        world, monkeypatch, world.ada, "remember", TITLE, *here, *scope, piped=MINE
    )

    assert refused.exit_code == 1, refused.output
    assert "constraint_violation" in refused.output
    assert MINE in refused.stderr
    assert (await stored_texts(world, MINE), pending_writes.pending_write_count()) == (0, 0)


async def test_text_that_gets_no_entry_takes_the_default_of_its_project(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await share_new_memories(world, "project")
    here = ("--project", world.shared)
    await remember(world, monkeypatch, THEIRS, *here, "--scope", "private")

    saved = await remember(world, monkeypatch, MINE, *here, "--raw")

    assert saved.exit_code == 0, saved.output
    assert await recalled_by(world, MINE, []) == {"ada", "grace"}


def raw_body(world: SimpleNamespace, **changes: Any) -> dict[str, Any]:
    """What `sibyl remember` sends first, up to 1.6 with the category in `domain`."""
    return {
        "title": TITLE,
        "raw_content": MINE,
        "capture_surface": "cli",
        "metadata": {
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "pattern",
            "domain": "wombats",
            "project_id": world.shared,
        },
        "provenance": {"remember_kind": "pattern", "related_to": []},
        **changes,
    }


async def entry_in_a_category(world: SimpleNamespace, scope: str) -> str:
    async with client_for(world, world.ada) as client:
        saved = await client.post(
            "/api/entities?sync=true",
            json={
                "name": TITLE,
                "content": THEIRS,
                "entity_type": "pattern",
                "category": "wombats",
                "metadata": {
                    "project_id": world.shared,
                    "memory_scope": scope,
                    **({"scope_key": world.shared} if scope == "project" else {}),
                },
            },
        )
    assert saved.status_code == 201, saved.text
    return saved.json()["id"]


async def test_an_older_client_finds_its_entry_by_category(world: SimpleNamespace) -> None:
    await share_new_memories(world, "project")
    row = await entry_in_a_category(world, "private")

    async with client_for(world, world.ada) as client:
        raw = (await client.post("/api/memory/raw", json=raw_body(world))).json()
        # It names the scope that it got back, as if somebody had asked for it.
        metadata = {**raw_body(world)["metadata"], "raw_memory_id": raw["id"]}
        metadata |= {"memory_scope": raw["memory_scope"], "scope_key": raw["scope_key"]}
        entry = await client.post(
            "/api/entities?sync=true",
            json={
                "name": TITLE,
                "content": MINE,
                "entity_type": "pattern",
                "category": "wombats",
                "metadata": metadata,
            },
        )

    assert raw["scope_resolution"] == "stored_entry_keeps_scope"
    assert (entry.status_code, entry.json()["id"]) == (201, row), entry.text
    assert await opened_by(world, row) == await recalled_by(world, MINE, []) == {"ada"}


async def test_refused_text_gives_its_idempotency_key_back(world: SimpleNamespace) -> None:
    await share_new_memories(world, "private")
    row = await entry_in_a_category(world, "project")

    async def send() -> httpx.Response:
        async with client_for(world, world.ada) as client:
            return await client.post(
                "/api/memory/raw", json=raw_body(world), headers={"Idempotency-Key": "wombats"}
            )

    refused = [await send(), await send()]
    await world.graph.entity_manager.delete(row)
    landed = [await send(), await send()]

    assert [answer.status_code for answer in (*refused, *landed)] == [409, 409, 200, 200]
    assert landed[0].json()["id"] == landed[1].json()["id"]
    assert await stored_texts(world, MINE) == 1


async def test_a_copied_memory_goes_where_the_migration_sends_it(world: SimpleNamespace) -> None:
    """`sibyl migrate to-team` copies the text alone, with all that the first save sent."""
    await entry_in_a_category(world, "private")
    copied = raw_body(
        world, memory_scope="project", scope_key=world.shared, capture_surface="migration"
    )
    async with client_for(world, world.ada) as client:
        answer = await client.post("/api/memory/raw", json=copied)

    assert (answer.status_code, answer.json()["memory_scope"]) == (200, "project"), answer.text
