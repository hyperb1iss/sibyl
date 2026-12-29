"""What a new entry does to the row that already has its title, on the real stores.

An entry's ID comes from its type and title, so a second one with both lands on
the first. Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on
a live server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest

from sibyl.api.routes import entity_mutations, memory as memory_routes
from sibyl.mcp_tools import context as mcp_context, policy as mcp_policy
from sibyl.mcp_tools.memory import _add_mcp_entity, _remember_mcp_memory
from sibyl_core.errors import SharedEntryError
from sibyl_core.memory_pipeline.capture import (
    MemoryCaptureRequest,
    MemoryCaptureResult,
    MemoryCaptureService,
)
from sibyl_core.models.entities import Entity, EntityType, RelationshipType
from sibyl_core.services.content_client import normalize_records, surreal_content_client
from tests.harness.cases import each_case, every
from tests.test_routes_net import (
    api_key,
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_private_rows_store import as_stored, join_team
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414

type Write = Callable[..., Awaitable[str]]

TITLE = "Quasarwombat"
MINE = "Quasarwombat is what I say it is."
THEIRS = "Quasarwombat drops packets."


def body(world: SimpleNamespace, entity_type: EntityType, **metadata: Any) -> dict[str, Any]:
    return {
        "name": world.title,
        "content": MINE,
        "entity_type": entity_type.value,
        "metadata": metadata,
        "skip_conflicts": True,
    }


async def created(world: SimpleNamespace, path: str, sent: dict[str, Any]) -> dict[str, Any]:
    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api/entities{path}", json=sent)
    assert answer.status_code == 201, answer.text
    return answer.json()


async def in_request(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    return (await created(world, "?sync=true", body(world, entity_type, **metadata)))["id"]


async def in_a_job(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    return (await created(world, "", body(world, entity_type, **metadata)))["id"]


async def protected(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    sent = body(world, entity_type, **metadata)
    return (await created(world, "?sync=true&protect_ownership=true", sent))["id"]


async def in_bulk(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    answer = await created(world, "/bulk", {"entities": [body(world, entity_type, **metadata)]})
    return answer["entities"][0]["id"]


async def mcp_add(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    answer = await _add_mcp_entity(
        title=world.title,
        content=MINE,
        entity_type=entity_type.value,
        category=None,
        languages=None,
        tags=None,
        related_to=None,
        metadata=None,
        project=metadata.get("project_id"),
        priority=None,
        assignees=None,
        due_date=None,
        technologies=None,
        depends_on=None,
        repository_url=None,
        skip_conflicts=True,
    )
    assert answer["success"], answer
    return answer["id"]


async def mcp_remember(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    answer = await _remember_mcp_memory(
        title=world.title,
        content=MINE,
        kind=entity_type.value,
        domain=None,
        project=metadata.get("project_id"),
        memory_scope=metadata.get("memory_scope"),
        tags=None,
        related_to=None,
        active_task=False,
    )
    assert answer["success"], answer
    return answer["id"]


# Private to no recorded person, and a scope that nothing can be read by.
NO_READERS = ("private", "public")
OVER_REST = (in_request, in_a_job, protected, in_bulk)
OVER_MCP = (mcp_add, mcp_remember)  # which take a project for every entry
EVERY_PATH = ("?sync=true", "", "?sync=true&protect_ownership=true", "/bulk")


@pytest.fixture(autouse=True)
def as_ada(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    world.title = TITLE
    world.app.include_router(memory_routes.router, prefix="/api")
    token = SimpleNamespace(token=token_for(world, world.ada))
    monkeypatch.setattr(mcp_context, "get_access_token", lambda: token)


async def takes_the_id_of(
    world: SimpleNamespace,
    write: Write,
    entity_type: EntityType = EntityType.PATTERN,
    *,
    writer: str | None = None,
    place: dict[str, str] | None = None,
    **metadata: Any,
) -> str:
    """Store a row where Ada's next entry with this title would go."""
    row_id = await write(world, entity_type, **(place or {}))
    await world.graph.entity_manager.delete(row_id)
    return await store(
        world,
        Entity(
            id=row_id,
            entity_type=entity_type,
            name=world.title,
            content=THEIRS,
            created_by=writer,
            metadata={**(place or {}), **metadata, "seen_by": "nobody"},
        ),
    )


async def opened_by_ada(world: SimpleNamespace, row: str) -> int:
    async with client_for(world, world.ada) as client:
        return (await client.get(f"/api/entities/{row}")).status_code


@each_case(
    every(write=OVER_REST, in_project=[False], scope=[None, *NO_READERS]),
    every(write=[*OVER_REST, *OVER_MCP], in_project=[True], scope=NO_READERS),
)
async def test_a_row_that_nobody_can_read_is_not_taken_over(
    world: SimpleNamespace, write: Write, in_project: bool, scope: str | None
) -> None:
    place = {"project_id": world.shared} if in_project else {}
    named = {"memory_scope": scope} if scope else {}
    hidden = await takes_the_id_of(world, write, place=place, **named)
    before = await as_stored(world, hidden)
    assert await opened_by_ada(world, hidden) == 404

    mine = await write(world, **place)

    assert mine != hidden
    assert await as_stored(world, hidden) == before


@each_case(every(write=[in_request, protected, in_bulk]))
async def test_whoever_saves_the_title_of_a_row_without_a_writer_gets_their_own(
    world: SimpleNamespace, write: Write
) -> None:
    place = {"project_id": world.shared}
    ours = await takes_the_id_of(world, write, place=place)
    before = await as_stored(world, ours)
    assert await opened_by_ada(world, ours) == 200

    mine = await write(world, **place)

    assert mine != ours
    assert await as_stored(world, ours) == before
    assert await write(world, **place) == mine


@each_case(
    every(entity_type=[EntityType.MILESTONE], in_project=[False], scope=[{}]),
    every(entity_type=[EntityType.EPIC], in_project=[True], scope=[{"memory_scope": "private"}]),
)
async def test_a_container_that_the_caller_cannot_see_does_not_take_its_name(
    world: SimpleNamespace, entity_type: EntityType, in_project: bool, scope: dict[str, str]
) -> None:
    place = {"project_id": world.shared} if in_project else {}
    if scope:
        scope = {**scope, "principal_id": world.grace}
    hidden = await takes_the_id_of(
        world, in_request, entity_type, writer=world.grace, place=place, **scope
    )
    before = await as_stored(world, hidden)
    assert await opened_by_ada(world, hidden) == 404

    assert await in_request(world, entity_type, **place) != hidden
    assert await as_stored(world, hidden) == before


async def test_a_container_that_the_caller_can_see_keeps_its_name(world: SimpleNamespace) -> None:
    place = {"project_id": world.shared}
    await takes_the_id_of(world, in_request, EntityType.EPIC, writer=world.grace, place=place)

    async with client_for(world, world.ada) as client:
        answer = await client.post(
            "/api/entities?sync=true", json=body(world, EntityType.EPIC, project_id=world.shared)
        )

    assert (answer.status_code, "duplicate" in answer.text) == (409, True), answer.text
    assert "edit the entity that has it" in answer.text


@each_case(every(has_writer=[True, False]))
async def test_a_project_that_the_caller_cannot_open_is_not_taken_over(
    world: SimpleNamespace, has_writer: bool
) -> None:
    writer = world.grace if has_writer else None
    theirs = await takes_the_id_of(world, in_request, EntityType.PROJECT, writer=writer)
    await world.auth.execute_query(
        "UPDATE projects SET visibility = 'private', owner_user_id = $grace "
        "WHERE graph_project_id = $project;",
        grace=world.grace,
        project=theirs,
    )
    before = await as_stored(world, theirs)
    assert await opened_by_ada(world, theirs) == 403

    mine = await in_request(world, EntityType.PROJECT)

    assert mine != theirs
    assert await opened_by_ada(world, mine) == 200
    assert await as_stored(world, theirs) == before


@each_case(every(write=[in_request, protected, mcp_add], visibility=["private", "org"]))
async def test_who_was_removed_from_their_project_no_longer_describes_it(
    world: SimpleNamespace, write: Write, visibility: str
) -> None:
    """Saving its name again takes what an edit of it takes."""
    project = await write(world, EntityType.PROJECT)
    await world.auth.execute_query(
        "UPDATE projects SET visibility = $visibility, owner_user_id = $grace "
        "WHERE graph_project_id = $project;",
        visibility=visibility,
        grace=world.grace,
        project=project,
    )
    before = await as_stored(world, project)
    async with client_for(world, world.ada) as client:
        edit = await client.patch(f"/api/entities/{project}", json={"content": MINE})
    assert edit.status_code in {403, 404}

    if visibility == "org":  # They still see it, so they may know that it has the name.
        with pytest.raises(AssertionError, match=r"duplicate entity name|already exists"):
            await write(world, EntityType.PROJECT)
    else:
        assert await write(world, EntityType.PROJECT) != project
    assert await as_stored(world, project) == before


@each_case(
    every(path=EVERY_PATH, entity_type=[EntityType.PATTERN]),
    every(path=["?sync=true"], entity_type=[EntityType.PROJECT]),
)
async def test_a_key_bound_to_a_project_adds_outside_it_but_replaces_nothing(
    world: SimpleNamespace, path: str, entity_type: EntityType
) -> None:
    _, key = await api_key(world, world.ada, projects=[world.shared])
    async with client_for(world, world.ada, token=key) as client:

        async def save(content: str, **metadata: Any) -> httpx.Response:
            entry = {**body(world, entity_type, **metadata), "content": content}
            sent = {"entities": [entry]} if path == "/bulk" else entry
            return await client.post(f"/api/entities{path}", json=sent)

        first = await save(THEIRS)
        assert first.status_code == 201, first.text
        added = (first.json()["entities"][0] if path == "/bulk" else first.json())["id"]
        before = await as_stored(world, added)

        again = await save(MINE)
        assert (again.status_code, "duplicate" in again.text) == (409, True), again.text
        assert await as_stored(world, added) == before

        if entity_type is EntityType.PATTERN:
            place = {"project_id": world.shared}
            inside = [await save(content, **place) for content in (THEIRS, MINE)]
            assert [answer.status_code for answer in inside] == [201, 201]


@each_case(every(write=[in_request, protected]))
async def test_creating_a_project_again_finishes_the_one_that_broke_off(
    world: SimpleNamespace, write: Write
) -> None:
    """Its record is written last, and until then not even its writer can open it."""
    project = await write(world, EntityType.PROJECT)
    await world.auth.execute_query(
        "DELETE projects WHERE graph_project_id = $project;", project=project
    )

    assert await write(world, EntityType.PROJECT) == project
    assert await opened_by_ada(world, project) == 200


async def delegate_to(world: SimpleNamespace, *people: str) -> str:
    key, space = str(uuid4()), str(uuid4())
    await world.auth.execute_query(
        "CREATE memory_spaces CONTENT $space;",
        space={
            "uuid": space,
            "organization_id": world.id,
            "memory_scope": "delegated",
            "scope_key": key,
            "state": "active",
            "created_by_user_id": world.ada,
        },
    )
    for person in people:
        await world.auth.execute_query(
            "CREATE memory_space_members CONTENT $member;",
            member={
                "uuid": str(uuid4()),
                "organization_id": world.id,
                "space_id": space,
                "principal_type": "user",
                "principal_id": person,
                "created_by_user_id": world.ada,
            },
        )
    return key


async def stored_as(world: SimpleNamespace, audience: str) -> tuple[dict[str, str], dict[str, str]]:
    """Where an entry with this audience is, and the scope that it names."""
    place = {"project_id": world.shared}
    if audience.startswith("team"):
        team = await join_team(world, world.ada, world.grace)
        return place if audience == "team_in_project" else {}, {
            "memory_scope": "team",
            "scope_key": team,
        }
    if audience == "delegated":
        key = await delegate_to(world, world.ada, world.grace)
        return place, {"memory_scope": "delegated", "scope_key": key}
    return place, {
        "project": {"memory_scope": "project", "scope_key": world.shared},
        # As 1.7.0 left it when it was moved: readable by who can open both.
        "between_projects": {"memory_scope": "project", "scope_key": world.other},
        "organization": {"memory_scope": "organization", "principal_id": world.ada},
        "unnamed": {},
        "private": {"memory_scope": "private", "principal_id": world.ada},
    }[audience]


async def rewritten(world: SimpleNamespace, row: str) -> dict[str, Any]:
    """The metadata of a row once its new text is there. A job writes it a moment later."""
    for _ in range(100):
        _, content, metadata = await as_stored(world, row)
        if content == MINE:
            return metadata
        await asyncio.sleep(0.05)
    raise AssertionError("the new text was never written")


async def captured(world: SimpleNamespace) -> int:
    async with surreal_content_client() as client:
        rows = await client.execute_query(
            "SELECT raw_content FROM raw_captures WHERE organization_id = $org"
            " AND raw_content = $text;",
            org=world.id,
            text=MINE,
        )
    return len(normalize_records(rows))


async def opened_by(world: SimpleNamespace, row: str) -> set[str]:
    readers = set()
    for name in ("ada", "grace", "vic"):
        async with client_for(world, getattr(world, name)) as client:
            if (await client.get(f"/api/entities/{row}")).status_code == 200:
                readers.add(name)
    return readers


@each_case(
    # An MCP save reads the project that it names, and so no entry like these.
    every(
        project_default=["private", "project"],
        write=OVER_REST,
        audience=["team", "between_projects"],
    ),
    every(
        project_default=["private", "project"],
        write=[*OVER_REST, *OVER_MCP],
        audience=[
            "team_in_project",
            "project",
            "delegated",
            "organization",
            "unnamed",
            "private",
        ],
    ),
)
async def test_saving_a_title_again_leaves_the_readers_of_its_entry(
    world: SimpleNamespace, write: Write, audience: str, project_default: str
) -> None:
    """The save names no scope, and it doesn't get the one that a new entry would."""
    await world.auth.execute_query(
        "UPDATE projects SET default_memory_scope = $scope WHERE graph_project_id = $project;",
        scope=project_default,
        project=world.shared,
    )
    place, scope = await stored_as(world, audience)
    entry = await takes_the_id_of(world, write, writer=world.ada, place=place, **scope)
    readers = await opened_by(world, entry)
    assert ("ada" in readers, len(readers) > 1) == (True, audience != "private")
    if write in OVER_MCP and project_default == "private" and audience != "private":
        # Nobody chose to show this text to others.
        before = await as_stored(world, entry), await captured(world)
        with pytest.raises(SharedEntryError, match="Use another title for a new entry"):
            await write(world, **place)
        assert (await as_stored(world, entry), await captured(world)) == before
        return

    assert await write(world, **place) == entry

    after = await rewritten(world, entry)
    assert await opened_by(world, entry) == readers
    if audience != "unnamed":
        assert (after["memory_scope"], after.get("scope_key")) == (
            scope["memory_scope"],
            scope.get("scope_key"),
        )


@each_case(every(path=EVERY_PATH, audience=["team", "project", "private"]))
async def test_the_answer_names_the_readers_that_the_entry_has(
    world: SimpleNamespace, path: str, audience: str
) -> None:
    write = in_bulk if path == "/bulk" else in_request
    place, scope = await stored_as(world, audience)
    entry = await takes_the_id_of(world, write, writer=world.ada, place=place, **scope)
    sent = body(world, EntityType.PATTERN, **place)

    answer = await created(world, path, {"entities": [sent]} if path == "/bulk" else sent)

    saved = answer["entities"][0] if path == "/bulk" else answer
    assert saved["id"] == entry
    assert {name: saved["metadata"].get(name) for name in scope} == scope


@each_case(
    every(
        write=OVER_REST,
        audience=[
            "team",
            "project",
            "between_projects",
            "delegated",
            "organization",
            "unnamed",
        ],
    ),
    every(write=[mcp_remember], audience=["project", "delegated", "organization", "unnamed"]),
)
async def test_a_narrower_scope_is_refused_under_the_title_of_a_shared_entry(
    world: SimpleNamespace, write: Write, audience: str
) -> None:
    """The text was meant for one person, so it may not land in front of the others."""
    place, scope = await stored_as(world, audience)
    entry = await takes_the_id_of(world, write, writer=world.ada, place=place, **scope)
    before = await as_stored(world, entry)

    # Naming the scope of the others is refused as well, so it is no way on.
    change = {
        "team": f"`team` and the scope key `{scope.get('scope_key')}`",
        "project": "`project`",
        "unnamed": "`project`",
    }.get(audience)
    shared_with = {
        "unnamed": "project",
        "between_projects": "project",
        "delegated": "memory space",
    }.get(audience, audience)

    with pytest.raises((AssertionError, SharedEntryError)) as refused:
        await write(world, **place, memory_scope="private")

    assert f"entry shared with the {shared_with}. " in str(refused.value)
    assert "Use another title for a new entry" in str(refused.value)
    assert ("to change that one" in str(refused.value)) == (change is not None)
    assert change is None or f"or save with the scope {change} to change that one" in str(
        refused.value
    )
    assert await as_stored(world, entry) == before


@each_case(every(write=OVER_REST))
async def test_another_team_is_not_a_wider_scope(world: SimpleNamespace, write: Write) -> None:
    place, scope = await stored_as(world, "team")
    entry = await takes_the_id_of(world, write, writer=world.ada, place=place, **scope)
    before = await as_stored(world, entry)
    others = await join_team(world, world.ada, world.vic)

    with pytest.raises(AssertionError, match="belongs to an entry shared with the team"):
        await write(world, memory_scope="team", scope_key=others)

    assert await as_stored(world, entry) == before


@each_case(
    every(
        write=[*OVER_REST, mcp_remember],
        audience=["private", "project", "unnamed"],
        asked=["project"],
    ),
    every(write=OVER_REST, audience=["team"], asked=["team"]),
)
async def test_an_entry_is_saved_again_with_the_same_readers_or_more(
    world: SimpleNamespace, write: Write, audience: str, asked: str
) -> None:
    place, scope = await stored_as(world, audience)
    entry = await takes_the_id_of(world, write, writer=world.ada, place=place, **scope)
    named = scope if asked == "team" else {"memory_scope": "project", "scope_key": world.shared}

    assert await write(world, **place, **named) == entry

    assert (await rewritten(world, entry))["memory_scope"] == asked
    assert await opened_by(world, entry) > {"ada"}


@each_case(every(write=OVER_REST, named=[True, False]))
async def test_a_team_entry_without_a_writer_is_nobodys_to_take(
    world: SimpleNamespace, write: Write, named: bool
) -> None:
    """Editing it answers 403, and saving its title may not do more."""
    _, scope = await stored_as(world, "team")
    entry = await takes_the_id_of(world, write, **scope)
    before = await as_stored(world, entry)
    async with client_for(world, world.ada) as client:
        edit = await client.patch(f"/api/entities/{entry}", json={"content": MINE})
    assert edit.status_code == 403

    assert await write(world, **(scope if named else {})) != entry

    assert await as_stored(world, entry) == before


async def remember(world: SimpleNamespace, content: str, scope: str) -> MemoryCaptureResult:
    """Save a memory the way `sibyl remember --scope` does."""
    async with client_for(world, world.ada) as client:

        async def send(path: str, sent: dict[str, Any]) -> dict[str, Any]:
            answer = await client.post(f"/api{path}", json=sent)
            assert answer.status_code < 300, answer.text
            return answer.json()

        async def raw(request: MemoryCaptureRequest) -> dict[str, Any]:
            return await send(
                "/memory/raw",
                {
                    "title": world.title,
                    "raw_content": content,
                    "memory_scope": scope,
                    "scope_key": request.scope_key,
                    "project_id": world.shared,
                    "metadata": dict(request.metadata),
                },
            )

        async def entry(_: MemoryCaptureRequest, metadata: Mapping[str, Any]) -> dict[str, Any]:
            sent = body(world, EntityType.PATTERN, **metadata)
            return await send("/entities?sync=true", {**sent, "content": content})

        return await MemoryCaptureService(
            remember_raw_memory=raw, create_graph_entity=entry
        ).capture(
            MemoryCaptureRequest(
                title=world.title,
                content=content,
                entity_type="pattern",
                memory_scope=scope,
                scope_key=world.shared if scope == "project" else None,
                metadata={"project_id": world.shared, "capture_mode": "remember"},
            )
        )


async def correct(world: SimpleNamespace, memory: MemoryCaptureResult, action: str) -> None:
    async with client_for(world, world.ada) as client:
        answer = await client.post(
            f"/api/memory/inspect/{memory.raw_memory_id}/corrections",
            json={"action": action, "reason": "Saved with the wrong scope"},
        )
    assert answer.status_code == 200, answer.text
    assert answer.json()["applied"] is True, answer.text


@each_case(every(action=["delete", "mark_wrong", "mark_stale", "hide", "mark_sensitive", "redact"]))
async def test_what_was_shared_too_widely_is_taken_back_and_saved_again_for_one_person(
    world: SimpleNamespace, action: str
) -> None:
    """The way that the sharing guide gives, over the routes that the CLI uses."""
    shared = await remember(world, THEIRS, "project")
    entry = shared.payload["id"]
    assert await opened_by(world, entry) == {"ada", "grace"}

    await correct(world, shared, action)
    withdrawn = await as_stored(world, entry)
    assert await opened_by(world, entry) == set()
    mine = (await remember(world, MINE, "private")).payload["id"]

    assert mine != entry
    assert await opened_by(world, mine) == {"ada"}
    assert await as_stored(world, entry) == withdrawn
    async with client_for(world, world.grace) as client:
        listed = await client.get(f"/api/entities?project_ids={world.shared}&page_size=200")
    assert (listed.status_code, world.title in listed.text) == (200, False), listed.text

    # The next save edits the new entry, and one that takes this back starts another.
    again = await remember(world, "Quasarwombat, once more.", "private")
    assert again.payload["id"] == mine
    await correct(world, again, action)
    third = (await remember(world, MINE, "private")).payload["id"]
    assert third not in {entry, mine}
    assert (await remember(world, MINE, "private")).payload["id"] == third


@each_case(every(write=[*OVER_REST, *OVER_MCP]))
async def test_a_save_that_names_no_scope_is_new_beside_a_withdrawn_entry(
    world: SimpleNamespace, write: Write
) -> None:
    place, scope = await stored_as(world, "project")
    await world.auth.execute_query(
        "UPDATE projects SET default_memory_scope = 'private' WHERE graph_project_id = $project;",
        project=world.shared,
    )
    entry = await takes_the_id_of(
        world, write, writer=world.ada, place=place, **scope, lifecycle_state="deleted"
    )
    withdrawn = await as_stored(world, entry)

    new = await write(world, **place)

    assert new != entry
    assert await as_stored(world, entry) == withdrawn
    over_mcp = {"ada"}  # whose default in this project is private
    assert await opened_by(world, new) == (over_mcp if write in OVER_MCP else {"ada", "grace"})
    assert await write(world, **place) == new
    assert await replaced_by(world, entry) == []


async def test_a_withdrawn_entry_comes_back_as_it_was(world: SimpleNamespace) -> None:
    shared = await remember(world, THEIRS, "project")
    await correct(world, shared, "delete")
    mine = (await remember(world, MINE, "private")).payload["id"]

    await correct(world, shared, "restore")

    entry = shared.payload["id"]
    assert await opened_by(world, entry) == {"ada", "grace"}
    assert (await as_stored(world, entry))[1] == THEIRS
    assert ((await as_stored(world, mine))[1], await opened_by(world, mine)) == (MINE, {"ada"})


@each_case(every(changed=[{}, {"name": "Quasarwombat, for me"}]))
async def test_a_refused_save_gives_its_idempotency_key_back(
    world: SimpleNamespace, changed: dict[str, str]
) -> None:
    """`sibyl migrate to-team` sends a refused entry again under its key in the next run."""
    place, scope = await stored_as(world, "project")
    entry = await takes_the_id_of(world, protected, writer=world.ada, place=place, **scope)
    sent = body(world, EntityType.PATTERN, **place, memory_scope="private")

    async def send(**changes: str) -> httpx.Response:
        async with client_for(world, world.ada) as client:
            return await client.post(
                "/api/entities?sync=true&protect_ownership=true&replay_interrupted=false",
                json={**sent, **changes},
                headers={"Idempotency-Key": f"migrate-graph-{world.title}"},
            )

    for refused in (await send(), await send()):
        assert (refused.status_code, "entry shared with the project" in refused.text) == (409, True)
    if not changed:
        await world.graph.entity_manager.delete(entry)

    landed = await send(**changed)

    assert landed.status_code == 201, landed.text
    assert (await send(**changed)).json()["id"] == landed.json()["id"]


async def edit(world: SimpleNamespace, row: str, **changes: Any) -> None:
    async with client_for(world, world.ada) as client:
        answer = await client.patch(f"/api/entities/{row}", json=changes)
    assert answer.status_code == 200, answer.text


async def replaced_by(world: SimpleNamespace, row: str) -> list[str]:
    """The entries that stand in for this one, each as often as a link says so."""
    links = await world.graph.relationship_manager.get_for_entity(
        row, relationship_types=[RelationshipType.SUPERSEDES], direction="incoming"
    )
    return sorted(link.source_id for link in links)


RENAMED = {"name": "Quasarwombat, as it was"}


@each_case(
    every(
        write=[*OVER_REST, *OVER_MCP],
        entity_type=[EntityType.PATTERN],
        change=[RENAMED, {"category": "network"}],
    ),
    every(
        write=[in_request, mcp_add],
        entity_type=[EntityType.PROJECT, EntityType.EPIC, EntityType.TASK],
        change=[RENAMED],
    ),
)
async def test_an_entry_that_was_given_another_title_no_longer_holds_the_old_one(
    world: SimpleNamespace, write: Write, entity_type: EntityType, change: dict[str, str]
) -> None:
    place = {} if entity_type is EntityType.PROJECT else {"project_id": world.shared}
    renamed = await write(world, entity_type, **place)
    await edit(world, renamed, content=THEIRS, **change)
    before = await as_stored(world, renamed)

    new = await write(world, entity_type, **place)

    assert new != renamed
    assert await as_stored(world, renamed) == before
    assert await write(world, entity_type, **place) == new
    assert await replaced_by(world, renamed) == []
    await edit(world, new, **change)
    third = await write(world, entity_type, **place)
    assert third not in {renamed, new}
    assert await write(world, entity_type, **place) == third


async def test_the_name_of_a_container_is_free_once_its_writer_renames_it(
    world: SimpleNamespace,
) -> None:
    place = {"project_id": world.shared}
    theirs = await takes_the_id_of(
        world, in_request, EntityType.EPIC, writer=world.grace, place=place
    )
    with pytest.raises(AssertionError, match="duplicate entity name"):
        await in_request(world, EntityType.EPIC, **place)
    async with client_for(world, world.grace) as client:
        renamed = await client.patch(f"/api/entities/{theirs}", json=RENAMED)
    assert renamed.status_code == 200, renamed.text

    assert await in_request(world, EntityType.EPIC, **place) != theirs
    assert (await as_stored(world, theirs))[1] == THEIRS


@each_case(
    every(
        write=[in_request, in_a_job, in_bulk],
        entity_type=[EntityType.PATTERN, EntityType.PROCEDURE, EntityType.DECISION],
        category=["network", "", None],
    )
)
async def test_a_category_in_the_metadata_is_not_another_category(
    world: SimpleNamespace, write: Write, entity_type: EntityType, category: str | None
) -> None:
    """The ID is made without it, and the entry may hold it all the same."""
    place = {"project_id": world.shared}
    saved = {await write(world, entity_type, **place, category=category) for _ in range(3)}
    assert len(saved) == 1


@each_case(every(write=[*OVER_REST, *OVER_MCP]))
async def test_titles_that_only_differ_at_the_end_are_two_entries(
    world: SimpleNamespace, write: Write
) -> None:
    """The ID is made from the first 100 characters of a title."""
    title = f"{world.title} {'and what it does to the lanes ' * 4}"
    saved = []
    for ending in ("in May", "in June", "in May", "in June"):
        world.title = title + ending
        saved.append(await write(world, project_id=world.shared))
    assert saved[:2] == saved[2:]
    assert len(set(saved)) == 2


@each_case(
    every(
        write=OVER_REST,
        scopes=[({}, {"memory_scope": "private"}), ({"memory_scope": "private"}, {})],
    )
)
async def test_an_open_and_a_private_save_of_one_title_are_one_entry_of_their_writer(
    world: SimpleNamespace, write: Write, scopes: tuple[dict[str, str], ...]
) -> None:
    """Outside every project, what names no scope is its writer's alone as well."""
    first, second = scopes
    entry = await write(world, **first)
    await edit(world, entry, content=THEIRS)

    assert await write(world, **second) == entry

    _, content, metadata = await as_stored(world, entry)
    assert (content, metadata["memory_scope"]) == (MINE, "private")
    assert await opened_by(world, entry) == {"ada"}


@each_case(every(write=[*OVER_REST, *OVER_MCP]))
async def test_what_was_marked_wrong_stays_so_when_its_title_is_saved_again(
    world: SimpleNamespace, write: Write
) -> None:
    wrong = await remember(world, THEIRS, "project")
    await correct(world, wrong, "mark_wrong")
    entry = wrong.payload["id"]
    before = await as_stored(world, entry)

    right = await write(world, project_id=world.shared)

    assert right != entry
    assert await as_stored(world, entry) == before
    assert (await as_stored(world, right))[1] == MINE
    assert "ada" in await opened_by(world, right)
    assert await opened_by(world, entry) == set()


async def by_default(
    world: SimpleNamespace, entity_type: EntityType = EntityType.PATTERN, **metadata: Any
) -> str:
    """A save whose scope a client filled in, as `sibyl remember` does without `--scope`."""
    scope = {"memory_scope": "project", "scope_key": world.shared}
    sent = body(world, entity_type, **metadata, **scope)
    return (await created(world, "?scope_from_default=true", sent))["id"]


@each_case(every(write=[*OVER_MCP, by_default], private=["before", "meanwhile"]))
async def test_a_private_entry_stays_private_in_a_project_that_shares(
    world: SimpleNamespace, write: Write, private: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither do the tags and the metadata show, which the entry keeps.

    It can also be stored after the scope of the save was looked up, and before the save is.
    """
    await world.auth.execute_query(
        "UPDATE projects SET default_memory_scope = 'project' WHERE graph_project_id = $project;",
        project=world.shared,
    )
    place = {"project_id": world.shared}

    async def save_privately() -> str:
        kept = {"memory_scope": "private", "client": "Nebulaferret"}
        sent = body(world, EntityType.PATTERN, **place, **kept) | {"tags": ["payroll"]}
        return (await created(world, "", sent | {"content": THEIRS}))["id"]

    with monkeypatch.context() as patched:
        if private == "before":
            hers = await save_privately()
        else:
            for module, name in (
                (mcp_policy, "authorize_save"),
                (entity_mutations, "_scope_under_a_title"),
            ):
                look_up = getattr(module, name)

                async def with_a_save_after_it(*args: Any, _look_up: Any = look_up, **named: Any):
                    found = await _look_up(*args, **named)
                    patched.undo()
                    world.hers = await save_privately()
                    return found

                patched.setattr(module, name, with_a_save_after_it)
        entry = await write(world, **place)
    hers = hers if private == "before" else world.hers

    assert entry == hers
    _, content, metadata = await as_stored(world, entry)
    assert (content, metadata["memory_scope"]) == (MINE, "private")
    assert (metadata["tags"], metadata["client"]) == (["payroll"], "Nebulaferret")
    assert await opened_by(world, entry) == {"ada"}
    async with client_for(world, world.grace) as client:
        listed = await client.get(f"/api/entities?project_ids={world.shared}&page_size=200")
        found = await client.post("/api/search", json={"query": f"{world.title} Nebulaferret"})
    for rows in (listed.json()["entities"], found.json()["results"]):
        assert not [word for word in (entry, "Nebulaferret", "payroll") if word in str(rows)]
