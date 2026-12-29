"""Deleting several entities at once takes their edges with them.

Passage retirement sweeps every index a memory could own, so it deletes up to
`MAX_PASSAGES_PER_SOURCE` ids per deleted row; one transaction for the range
replaces a round trip per index.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server. Each needs something the other doesn't: only the embedded engine
leaves links behind, and only the server limits the length of an indexed list.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

import pytest

from sibyl_core.backends.surreal.connection import SurrealConnectTimeout
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import graph_entities, graph_entity_store
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.services.graph_account_rows import GoingRow
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from sibyl_core.services.graph_records import observed_row
from tests.conftest import StoreConnection

GROUP = "delete-many-org"


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


@pytest.fixture
async def client(connection: StoreConnection) -> AsyncIterator[SurrealGraphClient]:
    client = SurrealGraphClient(group_id=GROUP, **connection.graph)
    await client.connect()
    try:
        await prepare_graph_schema(client)
        yield client
    finally:
        await client.close()
        # Each test has a store of its own, and preparing one is remembered per group.
        mark_graph_schema_dirty(GROUP)


async def stored(client: SurrealGraphClient, table: str) -> set[str]:
    return {row["uuid"] for row in await client.execute_query(f"SELECT uuid FROM {table};")}


async def test_delete_many_removes_rows_and_links_and_reports_what_existed(
    client: SurrealGraphClient,
) -> None:
    """Every note is linked to a kept one both ways, and to the next note.

    The links between the notes show a missing lookup. The embedded engine stops
    at a link that already went and leaves the note's other ones. Which it meets
    first is random, so one pair of notes would show it only half of the time.
    """
    entities = EntityManager(client, group_id=GROUP)
    doomed = [f"note-{i}" for i in range(40)]
    await entities.create_direct_bulk(
        [
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE)
            for uuid in (*doomed, "kept", "also-kept")
        ],
        generate_embeddings=False,
    )
    pairs = [
        *((uuid, "kept") for uuid in doomed),
        *(("kept", uuid) for uuid in doomed),
        *itertools.pairwise(doomed),
        ("kept", "also-kept"),
    ]
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id=f"{source}>{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.RELATED_TO,
            )
            for source, target in pairs
        ]
    )
    assert len(await stored(client, "relates_to")) == len(pairs)

    removed = await entities.delete_many([*doomed, "note-missing", doomed[0]])

    assert removed == set(doomed)
    assert await stored(client, "entity") == {"kept", "also-kept"}
    assert await stored(client, "relates_to") == {"kept>also-kept"}


async def test_the_database_drops_the_mentions_of_a_deleted_entity(
    client: SurrealGraphClient,
) -> None:
    """`delete_many` never names `mentions`: its rows go with the entity they end at."""
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("note-a", "note-b", "kept"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id=f"{source}>{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.RELATED_TO,
            )
            for source, target in (("note-a", "note-b"), ("kept", "note-b"), ("note-a", "kept"))
        ]
    )
    await client.execute_query(
        """
        CREATE episode SET uuid = 'talk', name = 'talk', content = 'talk', source = 'text',
            source_description = 'talk', group_id = $group;
        """,
        group=GROUP,
    )
    for uuid in ("note-a", "note-b", "kept"):
        await client.execute_query(
            """
            LET $talk = (SELECT VALUE id FROM episode WHERE uuid = 'talk')[0];
            LET $note = (SELECT VALUE id FROM entity WHERE uuid = $uuid)[0];
            RELATE $talk->mentions->$note SET uuid = $uuid, group_id = $group,
                source_id = 'talk', target_id = $uuid;
            """,
            group=GROUP,
            uuid=uuid,
        )
    assert await stored(client, "mentions") == {"note-a", "note-b", "kept"}

    await entities.delete_many(["note-a", "note-b"])

    assert await stored(client, "mentions") == {"kept"}


async def test_delete_many_keeps_the_rows_of_another_organization(
    client: SurrealGraphClient,
) -> None:
    theirs = EntityManager(client, group_id="other-org")
    for uuid in ("their-note", "their-other-note"):
        await theirs.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id="other-org").create_direct_bulk(
        [
            Relationship(
                id="their-edge",
                source_id="their-note",
                target_id="their-other-note",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    ours = EntityManager(client, group_id=GROUP)

    assert await ours.delete_many(["their-note"]) == set()
    assert await ours.delete("their-note") is False
    assert len(await client.execute_query("SELECT uuid FROM entity;")) == 2
    assert len(await client.execute_query("SELECT uuid FROM relates_to;")) == 1


@pytest.mark.parametrize(
    "more",
    [{}, {"made_from": "note-0"}, {"made_from": "note-0", "lessons": ["lesson-0", "lesson-1"]}],
    ids=["rows", "with what was made from one", "with lessons"],
)
@pytest.mark.parametrize("count", [1, 40], ids=["one", "past one clump"])
async def test_a_delete_finds_every_row_by_index(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, count: int, more: dict[str, Any]
) -> None:
    """Reading all edges for each id made one delete take seconds on a real graph.

    The server reads the whole table for a list of more than 32 ids.
    """
    sent: list[tuple[str, dict[str, Any]]] = []
    execute = graph_entities._execute_graph_transaction

    async def recording(client: Any, query: str, **params: Any) -> list[dict[str, Any]]:
        sent.append((query, params))
        return await execute(client, query, **params)

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    await EntityManager(client, group_id=GROUP).delete_many(
        [f"note-{i}" for i in range(count)], at_revision=("note-0", 1), **more
    )

    # What was made from an entry is looked at once more after the commit.
    assert len(sent) == (2 if more else 1)
    tables = set()
    for query, params in sent:
        searches = re.findall(r"\((SELECT [^()]+ FROM \w+ [^()]+)\)|(DELETE FROM [^;]+);", query)
        lookups = query.count(" FROM entity WHERE") + query.count(" FROM relates_to WHERE")
        assert len(searches) == lookups
        for search in (select or delete for select, delete in searches):
            plan = json.dumps(await client.execute_query(f"{search} EXPLAIN;", **params))
            assert re.search("Iterate Index|IndexScan", plan), search
            assert not re.search("Iterate Table|TableScan", plan), search
            tables.update(re.findall(r"FROM (\w+)", search))
    assert tables == {"relates_to", "entity"}


@pytest.mark.parametrize("many", [False, True], ids=["delete", "delete_many"])
async def test_a_delete_does_not_fetch_the_edges_it_removes(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, many: bool
) -> None:
    """A well connected entity has thousands of edges, each with a vector of its own."""
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("hub", "leaf"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id="edge",
                source_id="hub",
                target_id="leaf",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    fetched: list[dict[str, object]] = []
    execute = graph_entities._execute_graph_transaction

    async def recording(*args: Any, **params: Any) -> list[dict[str, object]]:
        rows = await execute(*args, **params)
        fetched.extend(rows)
        return rows

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    removed = await (entities.delete_many(["hub"]) if many else entities.delete("hub"))

    assert removed == ({"hub"} if many else True)
    assert fetched == [{"deleted": ["hub"], "kept": None}]
    assert await client.execute_query("SELECT uuid FROM relates_to;") == []


async def test_a_delete_at_a_revision_takes_all_or_nothing(client: SurrealGraphClient) -> None:
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("task", "note"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await entities.update("task", {"content": "changed since"})

    with pytest.raises(RevisionConflictError) as refused:
        await entities.delete_many(["note", "task"], at_revision=("task", 1))

    assert refused.value.details["actual_revision"] == 2
    assert await stored(client, "entity") == {"task", "note"}
    assert await entities.delete_many(["note", "gone"], at_revision=("gone", 1)) == {"note"}
    assert await entities.delete_many(["task"], at_revision=("task", 2)) == {"task"}


@pytest.mark.parametrize("replaced", [False, True], ids=["changed", "saved again"])
async def test_a_delete_of_rows_as_read_takes_all_or_nothing(
    client: SurrealGraphClient, replaced: bool
) -> None:
    """An entry that is saved again has the id and the revision of the old one."""
    entities = EntityManager(client, group_id=GROUP)

    async def save(uuid: str) -> dict[str, object]:
        row = Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE)
        await entities.create_direct(row, generate_embedding=False)
        return observed_row(await entities.get(uuid))

    as_read = {uuid: await save(uuid) for uuid in ("note", "other", "gone")}
    await entities.delete("gone")
    await RelationshipManager(client, group_id=GROUP).create(
        Relationship(
            id="link",
            source_id="note",
            target_id="other",
            relationship_type=RelationshipType.RELATED_TO,
        )
    )
    if replaced:
        await entities.delete("other")
        now = await save("other")
        assert now["revision"] == as_read["other"]["revision"]
    else:
        await entities.update("other", {"content": "changed since"})
        now = observed_row(await entities.get("other"))
    links = await stored(client, "relates_to")

    assert await entities.delete_many([*as_read], as_read=[*as_read.values()]) == set()

    assert await stored(client, "entity") == {"note", "other"}
    assert await stored(client, "relates_to") == links
    as_read["other"] = now
    assert await entities.delete_many([*as_read], as_read=[*as_read.values()]) == {"note", "other"}
    assert await stored(client, "relates_to") == set()


def row(uuid: str, source: str | None = None, **fields: Any) -> dict[str, Any]:
    drawn = {"source_entity_id": source, "projection_kind": "mention"} if source else {}
    common = {"entity_type": "topic", "name": uuid, "group_id": GROUP}
    return {"uuid": uuid, **common, "attributes": drawn, **fields}


async def put(
    client: SurrealGraphClient,
    rows: list[dict[str, Any]],
    links: list[tuple[str, str, str, dict[str, Any]]],
) -> None:
    await client.execute_query("INSERT INTO entity $rows;", rows=rows)
    await client.execute_query(
        """
        FOR $link IN $links {
            LET $source = (SELECT VALUE id FROM entity WHERE uuid = $link[0])[0];
            LET $target = (SELECT VALUE id FROM entity WHERE uuid = $link[2])[0];
            RELATE $source->relates_to->$target CONTENT {
                uuid: string::join('>', $link[0], $link[1], $link[2]), name: $link[1], fact: '',
                source_id: $link[0], target_id: $link[2], group_id: $group, attributes: $link[3]
            };
        };
        """,
        links=[list(link) for link in links],
        group=GROUP,
    )


async def test_what_was_made_from_an_entry_goes_along(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memory is a task here as well, to have everything in one transaction."""
    entities = EntityManager(client, group_id=GROUP)
    mentioned, linked = {"auto_projected": True}, {}
    goes = [
        row("memory"),
        row("a note"),
        row("another lesson"),
        row("lesson"),
        row("a name", "memory"),
        row("an edited name", "memory", modified_by="ada"),
        row("a name of the lesson", "lesson"),
        row("a passage of the lesson", "lesson"),
        row("a name of a deleted memory", "gone"),
        row("a name with a link by hand", "memory"),
    ]
    stays = [
        row("other"),
        row("an edited lesson", modified_by="ada"),
        row("a lesson in use"),
        row("a lesson that the one in use links to"),
        row("a lesson that the edited one links to"),
        row("a lesson that its own name links to"),
        row("a name that links to its lesson", "a lesson that its own name links to"),
        row("a lesson that a name links to"),
        row("a name that another memory mentions", "memory"),
        row("a name of another memory", "other"),
        row("a name of an edited lesson", "an edited lesson"),
        row("a name that a lesson in use mentions", "memory"),
        row("a name of a deleted memory with a link by hand", "gone"),
        row("a row that only says so", attributes={"source_entity_id": "memory"}),
        row("a name in another organization", "memory", group_id="elsewhere"),
    ]
    await client.execute_query("CREATE entity CONTENT $row;", row=row("gone"))
    await entities.delete("gone")
    links = [
        ("memory", "MENTIONS", "a name", mentioned),
        ("memory", "MENTIONS", "a name of another memory", mentioned),
        ("memory", "MENTIONS", "a name of a deleted memory", mentioned),
        ("memory", "MENTIONS", "a name that another memory mentions", mentioned),
        ("other", "MENTIONS", "a name that another memory mentions", mentioned),
        ("other", "MENTIONS", "a name with a link by hand", linked),
        ("memory", "RELATED_TO", "a name of a deleted memory with a link by hand", linked),
        *(("other", f"RELATED_TO {i}", "a name", mentioned) for i in range(8)),
        ("lesson", "MENTIONS", "a name", mentioned),
        ("a lesson in use", "MENTIONS", "a name that a lesson in use mentions", mentioned),
        ("other", "DERIVED_FROM", "a lesson in use", linked),
        ("other", "RELATED_TO", "lesson", {"auto_linked": True}),
        ("a passage of the lesson", "PART_OF", "lesson", mentioned),
        ("memory", "USES_PROCEDURE", "lesson", linked),
        ("lesson", "RELATED_TO", "other", linked),
        ("lesson", "RELATED_TO", "another lesson", linked),
        ("another lesson", "RELATED_TO", "lesson", linked),
        ("a note", "RELATED_TO", "lesson", linked),
        ("a lesson in use", "RELATED_TO", "a lesson that the one in use links to", linked),
        ("an edited lesson", "RELATED_TO", "a lesson that the edited one links to", linked),
        (
            *("a name that links to its lesson", "RELATED_TO"),
            *("a lesson that its own name links to", linked),
        ),
        ("a name of the lesson", "RELATED_TO", "a lesson that a name links to", linked),
    ]
    await put(client, [*goes, *stays], links)
    assert len(await stored(client, "relates_to")) == len(links)

    lessons = [
        *("lesson", "another lesson", "an edited lesson", "a lesson in use"),
        *("a lesson that the one in use links to", "a lesson that the edited one links to"),
        *("a lesson that its own name links to", "a lesson that a name links to"),
        "a lesson that is not stored",
    ]
    execute = graph_entities._execute_graph_transaction
    receipts: list[list[str]] = []

    async def recording(client: Any, query: str, **params: Any) -> Any:
        answer = await execute(client, query, **params)
        receipts.append(answer[0]["deleted"])
        return answer

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    deleted = await entities.delete_many(["memory", "a note"], made_from="memory", lessons=lessons)

    assert receipts == [receipts[0], []]
    names = {row["uuid"] for row in goes}
    assert deleted == names
    assert await stored(client, "entity") == {row["uuid"] for row in stays}
    assert await stored(client, "relates_to") == {
        f"{source}>{kind}>{target}"
        for source, kind, target, _ in links
        if names.isdisjoint((source, target))
    }


@pytest.mark.parametrize("ours", ["first", "second"])
async def test_a_name_goes_when_its_entries_are_deleted_at_the_same_time(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, ours: str
) -> None:
    """The other delete is stored right after ours, which still saw the other entry."""
    [theirs] = {"first", "second"} - {ours}
    names = ["a name", "another name", "a name that a third entry mentions"]
    links = [
        (entry, "MENTIONS", name, {"auto_projected": True})
        for entry in ("first", "second")
        for name in names
    ]
    links.append(("third", "MENTIONS", names[2], {"auto_projected": True}))
    rows = [row("first"), row("second"), row("third"), *(row(name, "first") for name in names)]
    await put(client, rows, links)
    execute = graph_entities._execute_graph_transaction
    kept: list[set[str]] = []

    async def deleting_after_the_first(client: Any, query: str, **params: Any) -> Any:
        if len(kept) == 1:
            await client.execute_query("DELETE entity WHERE uuid = $uuid;", uuid=theirs)
        answer = await execute(client, query, **params)
        kept.append(await stored(client, "entity"))
        return answer

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", deleting_after_the_first)

    deleted = await EntityManager(client, group_id=GROUP).delete_many([ours], made_from=ours)

    assert kept == [{theirs, "third", *names}, {"third", names[2]}]
    assert deleted == {ours, *names[:2]}
    assert await stored(client, "relates_to") == {f"third>MENTIONS>{names[2]}"}


@pytest.mark.parametrize("saved_again", [False, True])
async def test_a_name_that_is_drawn_meanwhile_goes_with_its_entry(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, saved_again: bool
) -> None:
    """A job stores it while the delete commits, and links to a name that went with the entry.

    An entry that is saved again keeps its own.
    """
    await put(client, [row("memory")], [])
    await client.execute_query(
        "DEFINE TABLE OVERWRITE relates_to SCHEMAFULL TYPE RELATION IN entity OUT entity;"
    )
    links = {"a late name", "a name that went"}
    execute = graph_entities._execute_graph_transaction

    async def drawing_after_it(client: Any, query: str, **params: Any) -> Any:
        answer = await execute(client, query, **params)
        monkeypatch.setattr(graph_entities, "_execute_graph_transaction", execute)
        await put(client, [row("a late name", "memory")], [])
        if saved_again:
            await put(client, [row("memory")], [])
        for name in ("a late name", "a name that went"):
            await client.execute_query(
                """
                INSERT RELATION INTO relates_to {
                    in: (SELECT VALUE id FROM entity WHERE uuid = 'memory')[0] ?? entity:gone,
                    out: (SELECT VALUE id FROM entity WHERE uuid = $name)[0] ?? entity:went,
                    uuid: $name, name: 'MENTIONS', fact: '', source_id: 'memory',
                    target_id: $name, group_id: $group, attributes: { auto_projected: true }
                };
                """,
                name=name,
                group=GROUP,
            )
        assert await stored(client, "relates_to") == links
        return answer

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", drawing_after_it)

    deleted = await EntityManager(client, group_id=GROUP).delete_many(
        ["memory"], made_from="memory"
    )

    assert deleted == ({"memory"} if saved_again else {"memory", "a late name"})
    assert await stored(client, "entity") == ({"memory", "a late name"} if saved_again else set())
    assert await stored(client, "relates_to") == (links if saved_again else set())


def lesson() -> Entity:
    return Entity(id="lesson", entity_type=EntityType.EPISODE, name="Lesson", content="Look.")


@pytest.mark.parametrize("memory", ["stored", "without its state", "deleted", "saved again"])
async def test_what_is_made_from_an_entry_is_stored_while_that_row_is(
    client: SurrealGraphClient, memory: str
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    await put(client, [row("memory")], [])
    read = await entities.get("memory")
    if memory == "without its state":
        await client.execute_query("DELETE source_states;")
    elif memory != "stored":
        await entities.delete("memory")
    if memory == "saved again":
        await put(client, [row("memory")], [])
    before = await stored(client, "entity")

    if memory in ("deleted", "saved again"):
        with pytest.raises(EntityNotFoundError):
            await entities.create_direct(lesson(), made_from=read)
        assert await stored(client, "entity") == before
        return
    assert await entities.create_direct(lesson(), made_from=read) == "lesson"

    assert await stored(client, "entity") == {"memory", "lesson"}
    states = await client.execute_query(
        "SELECT source_id, generation, revision, deleted FROM source_states ORDER BY source_id;"
    )
    state = {"generation": 1, "revision": 1, "deleted": False}
    assert states == [{"source_id": each, **state} for each in ("lesson", "memory")]


async def test_a_lesson_still_needs_its_memory_after_a_lost_connection(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    await put(client, [row("memory")], [])
    read = await entities.get("memory")
    write = graph_entity_store._execute_replace_entities_with_schema_retry
    tries: list[object] = []

    async def losing_the_first(*arguments: Any) -> object:
        tries.append(arguments)
        if len(tries) == 1:
            await entities.delete("memory")
            raise SurrealConnectTimeout(url="", attempt=1, timeout_seconds=1)
        return await write(*arguments)

    monkeypatch.setattr(
        graph_entity_store, "_execute_replace_entities_with_schema_retry", losing_the_first
    )

    with pytest.raises(EntityNotFoundError):
        await entities.create_direct(lesson(), made_from=read)

    assert len(tries) == 2
    assert await stored(client, "entity") == set()


@pytest.mark.parametrize("has_state", [True, False])
@pytest.mark.parametrize("first", ["the delete", "the lesson"])
async def test_a_delete_and_a_lesson_that_is_stored_meanwhile_see_each_other(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, first: str, has_state: bool
) -> None:
    """The first one has read the rows and waits, while the other one commits.

    On a server its commit is refused then, and it runs again. The embedded
    engine has one connection, so there the other one waits.
    """
    entities = EntityManager(client, group_id=GROUP)
    await put(client, [row("memory")], [])
    read = await entities.get("memory")
    if not has_state:
        await client.execute_query("DELETE source_states;")
    end = "RETURN {deleted: $deleted" if first == "the delete" else "RETURN $written; };"

    def slowly(run: Any) -> Any:
        async def execute(self: SurrealGraphClient, query: str, **params: Any) -> Any:
            return await run(self, query.replace(end, f"sleep(1s); {end}"), **params)

        return execute

    for name in ("execute_query", "execute_query_raw"):
        monkeypatch.setattr(SurrealGraphClient, name, slowly(getattr(SurrealGraphClient, name)))

    async def deleting() -> set[str]:
        return await entities.delete_many(["memory"], made_from="memory", lessons=["lesson"])

    async def storing() -> set[str]:
        with suppress(EntityNotFoundError):
            return {await entities.create_direct(lesson(), made_from=read)}
        return set()

    work = [deleting, storing] if first == "the delete" else [storing, deleting]
    waits = asyncio.create_task(work[0]())
    await asyncio.sleep(0.5)
    assert not waits.done()
    results = await asyncio.gather(waits, work[1]())

    deleted, made = results if first == "the delete" else reversed(results)
    lesson_came_first = (first == "the lesson") is is_embedded_surreal_url(client._url)
    assert made == ({"lesson"} if lesson_came_first else set())
    assert deleted == {"memory", *made}
    assert await stored(client, "entity") == set()


def private_to(person: str) -> dict[str, str]:
    return {"memory_scope": "private", "principal_id": person}


async def test_the_private_rows_of_a_person_are_those_that_only_they_can_open(
    client: SurrealGraphClient,
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    in_project = {"memory_scope": "project", "scope_key": "docs", "project_id": "docs"}
    written: dict[str, tuple[str, dict[str, str]]] = {
        "of-ada": ("ada", private_to("ada")),
        "of-ada-in-a-project": ("ada", {**private_to("ada"), "project_id": "docs"}),
        "of-ada-by-scope-key": ("ada", {"memory_scope": "private", "scope_key": "ada"}),
        "of-the-bot": ("bot", private_to("bot")),
        "of-the-bot-for-ada": ("bot", private_to("ada")),
        "of-ada-with-two-readers": ("ada", {**private_to("ada"), "scope_key": "bot"}),
        "of-grace": ("grace", private_to("grace")),
        "of-ada-for-grace": ("ada", {**private_to("grace"), "scope_key": "ada"}),
        "of-ada-by-the-migration": (
            "ada",
            {**private_to("ada"), "scope_backfill_source": "recorded_writer"},
        ),
        "of-somebody-for-the-owner": (
            "ada",
            {**private_to("ada"), "scope_backfill_source": "organization_owner"},
        ),
        "for-nobody": ("ada", {"memory_scope": "private"}),
        "shared-by-ada": ("ada", {**in_project, "principal_id": "ada"}),
        "with-ada's-team": (
            "ada",
            {"memory_scope": "team", "scope_key": "ops", "principal_id": "ada"},
        ),
        "without-a-scope": ("ada", {"project_id": "docs", "principal_id": "ada"}),
    }
    without_a_writer: dict[str, dict[str, str]] = {
        "part-of-one-that-goes": {"source_entity_id": "of-ada"},
        "part-of-that-part": {"task_id": "part-of-one-that-goes"},
        "part-of-nothing": {},
        "part-of-one-that-is-gone": {"source_entity_id": "gone"},
        "part-of-one-that-stays": {"task_id": "without-a-scope"},
        "part-of-one-that-goes-and-one-that-stays": {
            "source_entity_id": "of-ada",
            "task_id": "without-a-scope",
        },
        "part-of-itself": {"source_entity_id": "part-of-itself"},
        "episode_of-ada": {"task_id": "of-ada"},
        "procedure_of-ada": {"task_id": "of-ada"},
        "episode-that-names-a-task": {"task_id": "of-ada"},
        "topic-that-names-a-task": {"task_id": "of-ada"},
        "topic-from-one-that-goes": {"source_entity_id": "of-ada", "task_id": "of-grace"},
    }
    rows: dict[str, tuple[str | None, dict[str, str]]] = {
        **written,
        **{
            uuid: (None, {**private_to("ada"), **named}) for uuid, named in without_a_writer.items()
        },
    }
    others = (EntityType.EPISODE, EntityType.PROCEDURE, EntityType.TOPIC)
    await entities.create_direct_bulk(
        [
            Entity(
                id=uuid,
                name="Same name",
                entity_type=next(
                    (kind for kind in others if uuid.startswith(kind)), EntityType.NOTE
                ),
                created_by=writer,
                metadata=metadata,
            )
            for uuid, (writer, metadata) in rows.items()
        ],
        generate_embeddings=False,
    )
    await entities.create_direct(
        Entity(
            id="scoped-twice",
            name="Same name",
            entity_type=EntityType.NOTE,
            created_by="ada",
            metadata={**in_project, "principal_id": "ada"},
        ),
        generate_embedding=False,
    )
    # The scope in the row's own metadata is the one that readers go by.
    await client.execute_query(
        "UPDATE entity SET memory_scope = 'private' WHERE uuid = 'scoped-twice';"
    )
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id=f"{source}>{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.RELATED_TO,
            )
            for source, target in (
                ("of-ada", "of-the-bot"),
                ("of-ada", "shared-by-ada"),
                ("of-grace", "of-ada"),
                ("of-grace", "shared-by-ada"),
            )
        ]
    )

    goes = {
        "of-ada",
        "of-ada-in-a-project",
        "of-ada-by-scope-key",
        "of-ada-by-the-migration",
        "of-the-bot",
        "part-of-one-that-goes",
        "part-of-that-part",
        "episode_of-ada",
        "procedure_of-ada",
        "topic-from-one-that-goes",
    }
    assert await entities.delete_private_rows_of({"ada", "bot"}) == (len(goes), [])

    assert await stored(client, "entity") == {*rows, "scoped-twice"} - goes
    assert await stored(client, "relates_to") == {"of-grace>shared-by-ada"}
    assert await entities.delete_private_rows_of({"ada", "bot"}) == (0, [])


async def save_five_in_a_row(entities: EntityManager) -> None:
    """Ada wrote the first, and each of the others is only known to be from the one before."""
    await entities.create_direct_bulk(
        [
            Entity(
                id=f"topic-{i}",
                name="n",
                entity_type=EntityType.TOPIC,
                created_by=None if i else "ada",
                metadata=private_to("ada") | ({"source_entity_id": f"topic-{i - 1}"} if i else {}),
            )
            for i in range(5)
        ],
        generate_embeddings=False,
    )


async def test_the_private_rows_of_a_person_go_in_several_transactions(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that stops between two of them has less to do the next time."""
    monkeypatch.setattr(graph_entities, "_DELETED_TOGETHER", 1)
    entities = EntityManager(client, group_id=GROUP)
    await save_five_in_a_row(entities)
    execute, runs = graph_entities._execute_graph_transaction, 0

    async def stopping(*args: Any, **params: Any) -> list[dict[str, Any]]:
        nonlocal runs
        runs += 1
        if runs % 2 == 0:
            raise ConnectionError
        return await execute(*args, **params)

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", stopping)

    for left in (4, 3, 2, 1):
        with pytest.raises(ConnectionError):
            await entities.delete_private_rows_of({"ada"})
        assert len(await stored(client, "entity")) == left
    assert await entities.delete_private_rows_of({"ada"}) == (1, [])
    assert await stored(client, "entity") == set()


@pytest.mark.parametrize("together", [1, 3, 200])
async def test_a_private_row_that_changed_holds_back_only_its_proof(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, together: int
) -> None:
    monkeypatch.setattr(graph_entities, "_DELETED_TOGETHER", together)
    entities = EntityManager(client, group_id=GROUP)
    await save_five_in_a_row(entities)
    await save_privately(entities, "apart", "also-apart")
    look = graph_entities.private_rows_going_with

    async def then_change_the_fourth(*args: Any, **params: Any) -> dict[str, GoingRow]:
        going = await look(*args, **params)
        await entities.update("topic-3", {"content": "changed since"})
        return going

    with monkeypatch.context() as patched:
        patched.setattr(graph_entities, "private_rows_going_with", then_change_the_fourth)
        deleted, waiting = await entities.delete_private_rows_of({"ada"})

    assert (deleted, waiting) == (3, ["topic-3", "topic-2", "topic-1", "topic-0"])
    assert await stored(client, "entity") == set(waiting)
    assert await entities.delete_private_rows_of({"ada"}) == (4, [])


async def save_privately(entities: EntityManager, *uuids: str, reader: str = "ada") -> None:
    await entities.create_direct_bulk(
        [
            Entity(
                id=uuid,
                name="n",
                entity_type=EntityType.TOPIC,
                created_by=reader,
                metadata=private_to(reader),
            )
            for uuid in uuids
        ],
        generate_embeddings=False,
    )


@pytest.mark.parametrize("indexed", [True, False])
async def test_an_id_that_is_stored_twice_goes_with_both_rows(
    client: SurrealGraphClient, indexed: bool
) -> None:
    """The index leads to one of them on the embedded engine, and a server has none then."""
    entities = EntityManager(client, group_id=GROUP)
    await save_privately(entities, "before", "twice", "after")
    if not indexed:
        await client.execute_query("REMOVE INDEX idx_entity_uuid ON TABLE entity;")
    await client.execute_query(
        "INSERT IGNORE INTO entity (SELECT * OMIT id FROM entity WHERE uuid = 'twice');"
    )

    assert await entities.delete_private_rows_of({"ada"}) == (3, [])
    assert await client.execute_query("SELECT uuid FROM entity;") == []


@pytest.mark.parametrize(("reader", "waiting"), [("ada", []), ("grace", ["twice"])])
async def test_an_id_stays_when_one_of_its_rows_is_not_theirs(
    client: SurrealGraphClient, reader: str, waiting: list[str]
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    await save_privately(entities, "alone", "twice")
    await client.execute_query("REMOVE INDEX idx_entity_uuid ON TABLE entity;")
    await client.execute_query(
        "INSERT INTO entity (SELECT *, 'grace' AS created_by OMIT id FROM entity "
        "WHERE uuid = 'twice');"
    )
    await client.execute_query(
        "UPDATE entity SET attributes.principal_id = $reader WHERE created_by = 'grace';",
        reader=reader,
    )

    assert await entities.delete_private_rows_of({"ada"}) == (1, waiting)
    assert len(await client.execute_query("SELECT uuid FROM entity;")) == 2


async def test_the_private_rows_of_many_people_are_found_by_index(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []
    execute = client.execute_query

    async def recording(query: str, **params: Any) -> object:
        asked.append((query, params))
        return await execute(query, **params)

    monkeypatch.setattr(client, "execute_query", recording)

    await EntityManager(client, group_id=GROUP).delete_private_rows_of(
        {f"person-{i}" for i in range(100)}
    )

    ((query, params),) = asked
    plan = json.dumps(await execute(f"{query.rstrip(';')} EXPLAIN;", **params))
    assert "idx_entity_memory_scope" in plan
    assert not re.search("Iterate Table|TableScan", plan)


async def test_delete_many_with_nothing_to_delete_touches_nothing(
    client: SurrealGraphClient,
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    await entities.create_direct(
        Entity(id="note-kept", name="kept", entity_type=EntityType.NOTE), generate_embedding=False
    )

    assert await entities.delete_many([]) == set()
    assert await entities.delete_many(["note-missing"]) == set()
    rows = await client.execute_query(
        "SELECT uuid FROM entity WHERE group_id = $group;", group=GROUP
    )
    assert [row["uuid"] for row in rows] == ["note-kept"]
