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
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import Result
from sibyl_cli import (
    client as cli_client,
    entity as cli_entity,
    main as cli_main,
    memory as cli_memory,
    pending_writes,
)
from sibyl_cli.main import app as cli
from typer.testing import CliRunner

from sibyl.api.routes import memory as memory_routes
from sibyl_core.models.entities import Entity, EntityType, RelationshipType
from sibyl_core.services.graph import EntityManager
from tests.harness.cases import each_case, every
from tests.test_every_read_agrees_store import link
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_private_rows_store import as_stored
from tests.test_routes_taken_titles_store import (
    MINE,
    THEIRS,
    TITLE,
    opened_by,
    replaced_by,
    stored_as,
)
from tests.test_routes_task_notes_store import store, stored_ids, world as world  # noqa: PLC0414

SERVER = "http://sibyl.test/api"


class _Routes(httpx.AsyncBaseTransport):
    """Answers a CLI, which has an event loop of its own, in the loop of the stores."""

    def __init__(self, world: SimpleNamespace, loop: asyncio.AbstractEventLoop) -> None:
        self._routes = httpx.ASGITransport(app=world.app)
        self._world = world
        self._loop = loop

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async def answer() -> tuple[int, httpx.Headers, bytes]:
            response = await self._routes.handle_async_request(request)
            content = await response.aread()
            if request.url.path == "/api/memory/raw":
                await self._world.between_the_requests()
            return response.status_code, response.headers, content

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
    world.title = TITLE
    world.between_the_requests = AsyncMock()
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
    for commands in (cli_memory, cli_entity, cli_main):
        monkeypatch.setattr(commands, "get_client", lambda: client)
    return await asyncio.to_thread(CliRunner().invoke, cli, list(command), input=piped)


async def remember(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, content: str, *options: str
) -> Result:
    return await sibyl(
        world,
        monkeypatch,
        world.ada,
        *("remember", world.title, content, "--kind", "pattern", "--wait-searchable", *options),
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
    """Where Ada's next entry with this title would go, with none of her texts stored yet."""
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
            "SELECT uuid FROM raw_captures WHERE organization_id = $org AND raw_content = $text;",
            org=world.id,
            text=text,
        )
    )


@each_case(
    every(
        shares=[True, False],
        audience=[
            *(None, "private", "project", "team_in_project", "unnamed"),
            *("between_projects", "delegated", "organization"),
        ],
    )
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
            name=world.title,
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
    assert ("save with the scope" in " ".join(saved.stderr.split())) is nameable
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


@each_case(
    every(meanwhile=["private"], shares=[True], option=[(), ("--scope", "project")]),
    every(meanwhile=["project"], shares=[False], option=[()]),
)
async def test_an_entry_that_changes_between_the_requests_keeps_its_readers(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    shares: bool,
    option: tuple[str, ...],
) -> None:
    """The second request names the scope that the first one got, unless Ada named it."""
    await share_new_memories(world, "project" if shares else "private")
    here = ("--project", world.shared, *option)
    before = await stored_ids(world)
    saved = await remember(world, monkeypatch, THEIRS, *here)
    assert saved.exit_code == 0, saved.output
    (row,) = await stored_ids(world) - before
    scopes = {
        "private": {"memory_scope": "private", "scope_key": None, "principal_id": world.ada},
        "project": {"memory_scope": "project", "scope_key": world.shared},
    }
    world.between_the_requests = lambda: world.graph.entity_manager.update(
        row, {"metadata": scopes[meanwhile]}
    )

    again = await remember(world, monkeypatch, MINE, *here)

    world.between_the_requests = AsyncMock()
    # Her new text is private, and the others read the entry by now.
    refused = meanwhile == "project"
    assert again.exit_code == int(refused), again.output
    assert (await as_stored(world, row))[1] == (THEIRS if refused else MINE)
    assert await opened_by(world, row) == ({"ada", "grace"} if option else {"ada"})


@each_case(every(project=["readonly", "secret"], taken=[True, False]))
async def test_text_for_a_project_that_the_writer_cannot_write_to_is_not_stored(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, project: str, taken: bool
) -> None:
    """Refused like the entry would be, and not for a title that Ada may not know about."""
    here = ("--project", getattr(world, project), "--kind", "epic")
    if taken:
        theirs = await sibyl(world, monkeypatch, world.owen, "remember", world.title, THEIRS, *here)
        assert theirs.exit_code == 0, theirs.output

    refused = await sibyl(world, monkeypatch, world.ada, "remember", world.title, *here, piped=MINE)

    assert refused.exit_code == 1, refused.output
    assert "project_access_denied" in refused.output
    assert MINE in refused.stderr
    assert (await stored_texts(world, MINE), pending_writes.pending_write_count()) == (0, 0)


@each_case(every(kind=["pattern", "epic"]))
async def test_text_that_its_entry_refuses_is_not_stored(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Ada names fewer readers than her pattern has, and the epic is Grace's."""
    await share_new_memories(world, "project")
    here = ("--project", world.shared, "--kind", kind)
    scope = ("--scope", "private") if kind == "pattern" else ()
    writer = world.ada if kind == "pattern" else world.grace
    saved = await sibyl(
        world, monkeypatch, writer, "remember", world.title, THEIRS, "--wait-searchable", *here
    )
    assert saved.exit_code == 0, saved.output

    refused = await sibyl(
        world, monkeypatch, world.ada, "remember", world.title, *here, *scope, piped=MINE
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


def raw_body(world: SimpleNamespace, surface: str = "cli", **changes: Any) -> dict[str, Any]:
    """What `sibyl remember --domain wombats --surface ...` of 1.6.0 sends first."""
    return {
        "title": world.title,
        "raw_content": MINE,
        "diary": False,
        "tags": [],
        "metadata": {
            "capture_mode": "remember",
            "capture_surface": surface,
            "remember_kind": "pattern",
            "domain": "wombats",
            "project_id": world.shared,
        },
        "provenance": {"remember_kind": "pattern", "related_to": []},
        "capture_surface": surface,
        **changes,
    }


async def entry_in_a_category(world: SimpleNamespace, scope: str) -> str:
    async with client_for(world, world.ada) as client:
        saved = await client.post(
            "/api/entities?sync=true",
            json={
                "name": world.title,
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


@each_case(every(surface=["cli", "my-agent", "migration"]))
async def test_an_older_client_finds_its_entry_by_category(
    world: SimpleNamespace, surface: str
) -> None:
    await share_new_memories(world, "project")
    row = await entry_in_a_category(world, "private")
    first = raw_body(world, surface)

    async with client_for(world, world.ada) as client:
        raw = (await client.post("/api/memory/raw", json=first)).json()
        # It names the scope that it got back, as if somebody had asked for it.
        metadata = {**first["metadata"], "raw_memory_id": raw["id"]}
        metadata |= {"memory_scope": raw["memory_scope"], "scope_key": raw["scope_key"]}
        entry = await client.post(
            "/api/entities?sync=true",
            json={
                "name": world.title,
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
    await entry_in_a_category(world, "project")

    async def send(**corrected: str) -> httpx.Response:
        async with client_for(world, world.ada) as client:
            return await client.post(
                "/api/memory/raw",
                json=raw_body(world, **corrected),
                headers={"Idempotency-Key": "wombats"},
            )

    refused = [await send(), await send()]
    landed = [await send(title="Quasarwombat, for me") for _ in range(2)]

    assert [answer.status_code for answer in (*refused, *landed)] == [409, 409, 200, 200]
    assert landed[0].json()["id"] == landed[1].json()["id"]
    assert await stored_texts(world, MINE) == 1


async def test_a_copied_memory_goes_where_the_migration_sends_it(world: SimpleNamespace) -> None:
    """`sibyl migrate to-team` copies the text alone, with all that the first save sent.

    A save with this title and scope would be refused, because the team reads its entry.
    """
    row = await entry_in_a_category(world, "private")
    _, team = await stored_as(world, "team_in_project")
    await world.graph.entity_manager.update(row, {"metadata": team})
    saved = raw_body(world, "migration", memory_scope="project", scope_key=world.shared)
    copied = {**saved, "provenance": {**saved["provenance"], "migration": {"origin_raw_id": "1"}}}

    async with client_for(world, world.ada) as client:
        answers = [await client.post("/api/memory/raw", json=sent) for sent in (saved, copied)]

    assert [answer.status_code for answer in answers] == [409, 200], answers[1].text
    assert answers[1].json()["memory_scope"] == "project"


@each_case(every(moment=["afterwards", "before it commits", "before it answers"]))
async def test_a_title_is_remembered_again_after_or_during_the_delete_of_its_entry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    here = ("--project", world.shared, "--scope", "private")
    before = await stored_ids(world)
    assert (await remember(world, monkeypatch, THEIRS, *here)).exit_code == 0
    (row,) = await stored_ids(world) - before
    delete_many = EntityManager.delete_many

    async def again() -> None:
        saved = await remember(world, monkeypatch, MINE, *here)
        assert saved.exit_code == 0, saved.output

    async def meanwhile(self: EntityManager, ids: Any, **more: Any) -> set[str]:
        patched.undo()
        if moment == "before it commits":
            await again()
        deleted = await delete_many(self, ids, **more)
        if moment == "before it answers":
            await again()
        return deleted

    with monkeypatch.context() as patched:
        patched.setattr(EntityManager, "delete_many", meanwhile)
        gone = await sibyl(world, monkeypatch, world.ada, "entity", "delete", row, "--yes")
    if moment == "afterwards":
        await again()

    refused = moment == "before it commits"
    said = " ".join(gone.output.split())
    assert (gone.exit_code, "It changed since" in said) == (int(refused), refused), said
    assert (await as_stored(world, row))[1] == MINE
    assert await opened_by(world, row) == {"ada"}
    assert pending_writes.pending_write_count() == 0


async def test_a_replaced_title_that_is_remembered_again_stands_in_for_the_old_entry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = ("--project", world.shared, "--scope", "project")

    async def saved(content: str) -> str:
        before = await stored_ids(world)
        said = await remember(world, monkeypatch, content, *here)
        assert said.exit_code == 0, said.output
        return next(iter(await stored_ids(world) - before), "")

    old = await saved(THEIRS)
    freeze = Entity(
        id="decision_freeze",
        entity_type=EntityType.DECISION,
        name="Freeze",
        created_by=world.ada,
        metadata={"project_id": world.shared},
    )
    await world.graph.entity_manager.create_direct(freeze)
    await link(world, freeze.id, old, RelationshipType.SUPERSEDES)

    new = await saved(MINE)

    assert await replaced_by(world, old) == sorted([freeze.id, new])
    await world.graph.entity_manager.delete(freeze.id)
    assert await saved("The third text.") == ""
    texts = [(await as_stored(world, row))[1] for row in (old, new)]
    assert texts == [THEIRS, "The third text."]
