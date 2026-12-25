"""The scope backfill beside the routes that write and open what it reads.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from random import Random
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.persistence.row_captures import StoredRowCaptures
from sibyl.persistence.row_owners import resolve_row_owners
from sibyl.services.row_readers import member_readers
from sibyl_core.migrate.scope_backfill import (
    LEFT_PRIVATE_WITHOUT_OWNER,
    LEFT_PROJECT_UNREADABLE,
    backfill_entity_scope_in_org,
)
from sibyl_core.migrate.unopened_rows import (
    EVERY_MEMBER,
    NO_MEMBER,
    NOBODY_IN_SCOPE,
    READER_GONE,
    SOME_MEMBERS,
    SOURCE_CLOSED,
    UnopenedRows,
    count_unopened_rows,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph import EntityManager
from sibyl_core.services.graph_capture_availability import SourceLookupError
from sibyl_core.services.surreal_content import remember_raw_memory
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_private_rows_store import join_team
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414

CAPTURED = {"raw_policy_reason": "same_scope_write_allowed"}
FORMER = str(uuid4())


async def remember_with_an_old_client(world: SimpleNamespace, writer: str, text: str) -> str:
    """What `sibyl remember` sent to `/entities` until 1.1.2, for a capture it had made."""
    async with client_for(world, writer) as client:
        answer = await client.post(
            "/api/entities",
            params={"sync": True},
            json={
                "name": text,
                "content": text,
                "entity_type": "episode",
                "metadata": {
                    "capture_mode": "remember",
                    "capture_surface": "cli",
                    "raw_memory_id": "raw_memory:lost",
                    **CAPTURED,
                },
            },
        )
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


async def test_the_archived_copy_names_who_remembered_a_row(world: SimpleNamespace) -> None:
    row = await remember_with_an_old_client(world, world.ada, "The gate code changed.")
    both = await remember_with_an_old_client(world, world.ada, "The door sticks.")
    copy = await world.content.execute_query(
        "SELECT * OMIT id FROM raw_captures WHERE entity_id = $row;", row=both
    )
    for changes in (
        # Grace wrote the same title later, onto the same row.
        {"principal_id": world.grace},
        # Promotion names the row it made, and that is no copy of anybody's.
        {"entity_id": "promoted", "memory_scope": "organization"},
        {"entity_id": row, "organization_id": world.other_org, "principal_id": world.ozzy},
    ):
        await world.content.execute_query(
            "CREATE raw_captures CONTENT $copy;", copy={**copy[0], **changes, "uuid": str(changes)}
        )
    captures = StoredRowCaptures(world.id)

    assert await captures.audience("raw_memory:lost") is None
    assert {name: await captures.writer(name) for name in (row, both, "promoted")} == {
        row: world.ada,
        both: None,
        "promoted": None,
    }


async def seed(
    world: SimpleNamespace,
    name: str,
    entity_type: EntityType = EntityType.EPISODE,
    *,
    by: str | None = None,
    **metadata: Any,
) -> str:
    return await store(
        world,
        Entity(
            id=f"{name}_{world.id}",
            entity_type=entity_type,
            name=name,
            content=name,
            created_by=by,
            metadata=metadata,
        ),
    )


async def capture(world: SimpleNamespace, person: str, scope: str, key: str | None = None) -> str:
    memory = await remember_raw_memory(
        organization_id=world.id,
        principal_id=person,
        source_id=f"source:{uuid4().hex}",
        raw_content="The gate code changed.",
        memory_scope=scope,
        scope_key=key,
        accessible_projects=[world.shared, world.other],
        embedding_provider=None,
    )
    return memory.id


async def add_bot(world: SimpleNamespace, *, sponsor: str) -> str:
    bot = str(uuid4())
    await world.auth.execute_query(
        "CREATE users CONTENT $user; CREATE organization_members CONTENT $member;",
        user={
            "uuid": bot,
            "email": f"{bot}@example.test",
            "kind": "service",
            "sponsor_user_id": sponsor,
        },
        member={
            "uuid": str(uuid4()),
            "organization_id": world.id,
            "user_id": bot,
            "role": "member",
            "handle": bot,
        },
    )
    return bot


async def opened_by(world: SimpleNamespace, people: list[str]) -> dict[str, set[str]]:
    """Who opens each stored row by its ID, asked over the route."""
    rows = await world.graph.client.execute_query("SELECT VALUE uuid FROM entity;")
    readers: dict[str, set[str]] = {str(row): set() for row in rows}
    for person in people:
        async with client_for(world, person) as client:
            for row, who in readers.items():
                answer = await client.get(
                    f"/api/entities/{row}", params={"include_summary": False, "related_limit": 0}
                )
                assert answer.status_code in {200, 403, 404}, answer.text
                if answer.status_code == 200:
                    who.add(person)
    return readers


async def backfill(world: SimpleNamespace, *, dry_run: bool) -> UnopenedRows:
    who = await resolve_row_owners(world.id)
    result = await backfill_entity_scope_in_org(
        world.graph.client,
        group_id=world.id,
        captures=StoredRowCaptures(world.id),
        members=who.members,
        bots=who.bots,
        owner=world.owen,
        dry_run=dry_run,
    )
    assert result.success, result.errors
    return await count_unopened_rows(
        world.graph.client,
        group_id=world.id,
        readers=await member_readers(world.id, who),
        backfill=result,
    )


async def test_the_count_is_what_nobody_can_open(world: SimpleNamespace) -> None:
    team = await join_team(world, world.grace)
    bot = await add_bot(world, sponsor=world.ada)
    suspended = await add_bot(world, sponsor=FORMER)
    adas, graces = [await capture(world, who, "private") for who in (world.ada, world.grace)]
    deleted, revoked = [await capture(world, world.ada, "private") for _ in range(2)]
    await world.content.execute_query(
        "UPDATE raw_captures SET deleted_at = time::now() WHERE uuid = $deleted;"
        "UPDATE raw_captures SET metadata.lifecycle_state = 'archived',"
        " metadata.review_state = 'archived' WHERE uuid = $revoked;",
        deleted=deleted,
        revoked=revoked,
    )
    private = {"memory_scope": "private"}
    ghost = f"project_{uuid4().hex}"
    fact: dict[str, Any] = {"entity_type": EntityType.CLAIM, "projection_kind": "memory_fact"}
    passage = EntityType.PASSAGE

    await seed(world, "unscoped", by=world.ada)
    await seed(world, "by_a_bot", by=bot)
    await seed(world, "linked", raw_memory_id=adas)
    await seed(world, "in_a_team", memory_scope="team", scope_key=team)
    await seed(world, "in_a_project_of_grace", project_id=world.secret)
    await seed(world, "in_a_project_without_a_record", project_id=ghost)
    memory = await seed(world, "memory", by=world.ada)
    await seed(world, "its_passage", passage, source_entity_id=memory)
    ghosts = await seed(world, "memory_there", project_id=ghost)
    await seed(world, "its_passage_there", passage, source_entity_id=ghosts, project_id=ghost)

    # The person it is private to can't open it.
    await seed(world, "of_somebody_gone", **private, principal_id=FORMER)
    await seed(world, "captured_by_somebody_gone", by=FORMER, **CAPTURED)
    await seed(world, "by_a_suspended_bot", by=suspended)
    await seed(
        world, "in_a_closed_project", **private, principal_id=world.ada, project_id=world.secret
    )
    # Its scope has nobody in it.
    closed = await seed(world, "shared", by=world.ada, memory_scope="shared")
    await seed(world, "project_without_a_key", memory_scope="project")
    await seed(world, "in_a_deleted_team", memory_scope="team", scope_key=str(uuid4()))
    # Nothing says whose it is.
    await seed(world, "captured_by_nobody", **CAPTURED)
    # Its project isn't text, whoever wrote it, captured it, or has it in the old copy alone.
    odd = await seed(world, "project_a_number", by=world.ada, project_id=5)
    await seed(world, "project_a_list", raw_memory_id=adas, project_id=[world.shared])
    await seed(world, "project_for_everyone", project_id=0, memory_scope="organization")
    await seed(world, "project_and_private", **private, principal_id=world.ada, project_id=[])
    await seed(world, "note_there", EntityType.NOTE, by=world.grace, task_id=odd)
    copied = await seed(world, "project_in_the_copy", EntityType.TASK, by=world.ada)
    await world.graph.client.execute_query(
        "UPDATE entity SET attributes = {metadata: $copy} WHERE uuid = $uuid;",
        copy='{"project_id": 5}',
        uuid=copied,
    )
    # What it was made from is gone, retired, or somebody else's.
    replaced = await seed(world, "replaced", by=world.ada, lifecycle_state="superseded")
    await seed(world, "capture_gone", raw_memory_id="raw_memory:lost", project_id=world.shared)
    await seed(world, "capture_deleted", raw_memory_id=deleted)
    await seed(world, "capture_archived", raw_memory_id=revoked)
    await seed(world, "capture_of_grace", **private, principal_id=world.ada, raw_memory_id=graces)
    await seed(world, "memory_gone", **fact, by=world.ada, source_entity_id="episode_lost")
    await seed(world, "memory_closed", **fact, by=world.ada, source_entity_id=closed)
    await seed(world, "memory_replaced", passage, source_entity_id=replaced)
    await seed(world, "without_a_memory", **fact, by=world.ada)

    planned = await backfill(world, dry_run=True)
    done = await backfill(world, dry_run=False)
    people = [world.ada, world.grace, world.vic, world.owen, bot]
    readers = await opened_by(world, people)

    unopened = {row.removesuffix(f"_{world.id}") for row, who in readers.items() if not who}
    assert unopened == {
        "of_somebody_gone",
        "captured_by_somebody_gone",
        "by_a_suspended_bot",
        "in_a_closed_project",
        "shared",
        "project_without_a_key",
        "in_a_deleted_team",
        "captured_by_nobody",
        "project_a_number",
        "project_a_list",
        "project_for_everyone",
        "project_in_the_copy",
        "replaced",
        "capture_gone",
        "capture_deleted",
        "capture_archived",
        "capture_of_grace",
        "memory_gone",
        "memory_closed",
        "memory_replaced",
        "without_a_memory",
    }
    for counted in (planned, done):
        assert counted.by_reason == {
            READER_GONE: {"episode": 4},
            NOBODY_IN_SCOPE: {
                "shared": 1,
                "project without a key": 1,
                "team with nobody in it": 1,
            },
            LEFT_PRIVATE_WITHOUT_OWNER: {"episode": 1},
            LEFT_PROJECT_UNREADABLE: {"episode": 3, "task": 1},
            SOURCE_CLOSED: {"episode": 4, "claim": 3, "passage": 1},
        }
        assert counted.retired == {"episode": 1}
        assert counted.total + 1 == len(unopened)


@pytest.mark.parametrize(
    ("store_name", "lookup"),
    [
        ("content", "FROM raw_captures WHERE uuid IN"),
        ("graph", "uuid IN $parent_ids"),
        ("graph", "target_kind='graph_entity' AND target_id IN"),
    ],
    ids=["capture", "parent", "proof"],
)
async def test_a_lookup_that_fails_once_stops_the_count(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, store_name: str, lookup: str
) -> None:
    """The server hides such a row until it can look again. A count has to say so instead."""
    note = await capture(world, world.ada, "private")
    await seed(world, "linked", by=world.ada, raw_memory_id=note)
    memory = await seed(world, "memory", by=world.ada)
    await seed(world, "its_passage", EntityType.PASSAGE, source_entity_id=memory)
    client = world.content if store_name == "content" else world.graph.client
    ask = client.execute_query
    failures = iter([ConnectionError("the database hung up")])

    async def fails_once(query: str, **params: Any) -> Any:
        if lookup in " ".join(query.split()) and (failure := next(failures, None)):
            raise failure
        return await ask(query, **params)

    monkeypatch.setattr(client, "execute_query", fails_once)

    with pytest.raises(SourceLookupError, match="the database hung up"):
        await backfill(world, dry_run=True)

    assert next(failures, None) is None
    assert (await backfill(world, dry_run=True)).total == 0


async def test_rows_for_the_organization_are_counted_by_who_opens_them(
    world: SimpleNamespace,
) -> None:
    """Their project and what they came from decide as well."""
    everyone = {"memory_scope": "organization"}
    await world.auth.execute_query(
        "UPDATE projects SET visibility = 'org' WHERE graph_project_id = $project;",
        project=world.readonly,
    )
    graces = await capture(world, world.grace, "private")
    replaced = await seed(world, "replaced", by=world.ada, lifecycle_state="superseded")
    pattern, rule = EntityType.PATTERN, EntityType.RULE
    rows = {
        await seed(world, "said", **everyone): EVERY_MEMBER,
        await seed(
            world, "in_an_open_project", **everyone, project_id=world.readonly
        ): EVERY_MEMBER,
        await seed(world, "nowhere", rule, **everyone, project_id="project_ghost"): EVERY_MEMBER,
        await seed(world, "in_a_closed_project", **everyone, project_id=world.secret): SOME_MEMBERS,
        await seed(world, "of_graces", pattern, **everyone, raw_memory_id=graces): SOME_MEMBERS,
        await seed(world, "damaged", **everyone, project_id=5): NO_MEMBER,
        await seed(world, "lost", pattern, **everyone, raw_memory_id="raw_memory:lost"): NO_MEMBER,
        await seed(world, "corrected", rule, **everyone, lifecycle_state="superseded"): NO_MEMBER,
    }
    # Nobody said it of these.
    await seed(world, "page", EntityType.DOCUMENT, by="crawler_graph_integration")
    await seed(world, "stored_page", by="crawler_graph_integration", **everyone)
    await seed(world, "part", EntityType.PASSAGE, **everyone, source_entity_id=replaced)

    planned = await backfill(world, dry_run=True)
    done = await backfill(world, dry_run=False)
    people = [world.ada, world.grace, world.vic, world.owen]
    readers = await opened_by(world, people)

    assert {row: who_opens(readers[row], people) for row in rows} == rows
    assert planned == done
    assert done.said_organization == {
        EVERY_MEMBER: {"episode": 2, "rule": 1},
        SOME_MEMBERS: {"episode": 1, "pattern": 1},
        NO_MEMBER: {"episode": 1, "pattern": 1, "rule": 1},
    }
    # Those that nobody opens are in the other counts too, beside the memory
    # that was replaced and its part.
    assert done.by_reason == {
        LEFT_PROJECT_UNREADABLE: {"episode": 1},
        SOURCE_CLOSED: {"pattern": 1, "passage": 1},
    }
    assert done.retired == {"episode": 1, "rule": 1}


def who_opens(readers: set[str], people: list[str]) -> str:
    if not readers:
        return NO_MEMBER
    return EVERY_MEMBER if readers == set(people) else SOME_MEMBERS


async def test_the_count_holds_for_any_mix_of_rows(world: SimpleNamespace) -> None:
    pick = Random(11).choice  # noqa: S311
    team = await join_team(world, world.grace)
    people = [world.ada, world.grace, world.vic, world.owen]
    captures = ["raw_memory:lost"]
    for person in (world.ada, world.grace):
        captures.append(await capture(world, person, "private"))
    captures.append(await capture(world, world.ada, "project", world.shared))
    rows: list[str] = []
    for_everyone: list[tuple[str, str]] = []
    for number in range(90):
        metadata: dict[str, Any] = {}
        scopes = [None, None, None, "private", "project", "team", "organization", "shared", ""]
        if scope := pick(scopes):
            metadata["memory_scope"] = scope
        for_all = scope == "organization"
        for key, values in (
            ("principal_id", [None, world.ada, world.grace, FORMER]),
            ("scope_key", [None, None, world.shared, world.secret, team]),
            ("project_id", [None, None, None, world.shared, world.secret, "project_ghost", 5]),
            ("raw_memory_id", [None, None, None, *captures]),
            ("raw_policy_reason", [None, None, "same_scope_write_allowed"]),
            ("source_entity_id", [None] if for_all else [None, *rows[-6:], "episode_lost"]),
            ("task_id", [None, None, *rows[-3:]]),
            ("projection_kind", [None, None, None, "memory_fact"]),
            ("lifecycle_state", [None] * 9 + ["superseded"]),
        ):
            if (value := pick(values)) is not None:
                metadata[key] = value
        kinds = ["episode", "task", "note", "passage", "claim", "pattern"]
        writer = pick([None, *people, FORMER, "raw_promotion"])
        kind = EntityType(pick(kinds))
        rows.append(await seed(world, f"row_{number}", kind, by=writer, **metadata))
        if for_all:
            for_everyone.append((rows[-1], kind.value))

    planned = await backfill(world, dry_run=True)
    done = await backfill(world, dry_run=False)
    readers = await opened_by(world, people)

    assert planned == done
    unopened = sum(not who for who in readers.values())
    assert 0 < unopened < len(readers)
    assert done.total + sum(done.retired.values()) == unopened
    said: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for row, kind in for_everyone:
        said[who_opens(readers[row], people)][kind] += 1
    assert done.said_organization == said
    assert len(said) == 3


def before_the_write(
    monkeypatch: pytest.MonkeyPatch, work: Callable[[], Awaitable[object]]
) -> None:
    """Let work land once, after a route decided on a row and before it writes that row."""
    update = EntityManager.update

    async def after_work(manager: EntityManager, *args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(EntityManager, "update", update)
        await work()
        return await update(manager, *args, **kwargs)

    monkeypatch.setattr(EntityManager, "update", after_work)


async def move(world: SimpleNamespace, person: str, row: str, project: str) -> Any:
    async with client_for(world, person) as client:
        return await client.patch(
            f"/api/entities/{row}", json={"metadata": {"project_id": project}}
        )


async def test_a_move_that_meets_the_stamp_ends_with_the_readers_of_its_project(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stamp names the project that Grace takes the memory out of. Ada isn't in that one."""
    row = await seed(world, "memory", by=world.grace, project_id=world.secret)
    before_the_write(monkeypatch, lambda: backfill(world, dry_run=False))

    moved = await move(world, world.grace, row, world.shared)

    assert moved.status_code == 200, moved.text
    assert (await opened_by(world, [world.ada, world.grace]))[row] == {world.ada, world.grace}
    stored = (await world.graph.entity_manager.get(row)).metadata
    assert (stored["memory_scope"], stored["scope_key"]) == ("project", world.shared)


async def test_a_move_does_not_take_a_memory_that_was_saved_again(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memory that Grace moves is gone, and Ada kept the new one to herself."""
    row = await seed(world, "memory", by=world.ada, project_id=world.shared)

    async def saved_as_private() -> None:
        await world.graph.entity_manager.delete(row)
        private = {"memory_scope": "private", "principal_id": world.ada}
        await seed(world, "memory", by=world.ada, project_id=world.shared, **private)

    before_the_write(monkeypatch, saved_as_private)

    moved = await move(world, world.grace, row, world.secret)

    assert moved.status_code == 404, moved.text
    assert (await opened_by(world, [world.ada, world.grace]))[row] == {world.ada}
