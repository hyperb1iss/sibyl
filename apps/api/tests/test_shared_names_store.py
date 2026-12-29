"""A name stays while another memory mentions it.

Several memories can mention one person, shop or tool. The graph has one row
for all of them, in the words of the first. Runs on the embedded engine and,
with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.jobs import queue
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import memory_lineage
from tests.test_edits_reach_the_memory_store import (
    RunsAtOnce,
    jobs as jobs,  # noqa: PLC0414
    over_mcp,
)
from tests.test_every_read_agrees_store import read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import (
    BOUGHT,
    NEW,
    OLD,
    Save,
    correct,
    drawn_from,
    opens,
    save as save,  # noqa: PLC0414
    text_of,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

pytestmark = over_mcp
NAME = "Zephyr Hardware"
WITHOUT_IT = "The gate opens with a key."
# The pack isn't one of these: what it has room for decides whether it has a name.
READS = {
    "open",
    "list",
    "list by kind",
    "list by word",
    "explore",
    "search",
    "plain search",
    "search by kind",
    "nodes",
    "map",
    "beside a memory",
    "explore from a memory",
    "expand",
    "mcp search",
    "mcp explore",
    "mcp explore from a memory",
}


class Remembers(RunsAtOnce):
    """The queue that runs a job at once, and the memories that each job was for."""

    def __init__(self) -> None:
        self.asked: list[list[str]] = []

    async def enqueue_memory_projection(
        self, sources: list[dict[str, Any]], group_id: str, **options: Any
    ) -> str:
        self.asked.append([source["id"] for source in sources])
        return await super().enqueue_memory_projection(sources, group_id, **options)


@pytest.fixture
def asked(jobs: None, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    remembers = Remembers()
    monkeypatch.setattr(queue, "get_queue", lambda: remembers)
    return remembers.asked


async def change_it(ways: SimpleNamespace, save: Save, change: str, entry: str) -> None:
    """Make a memory leave, or say something without the shop."""
    if change == "save":
        title = (await ways.graph.entity_manager.get(entry)).name
        assert await save("ada", title, WITHOUT_IT, kind="episode") == entry
    elif change == "remove the entry":
        answer = await ways.member("grace").ask("DELETE", f"/entities/{entry}")
        assert answer.status_code == 204, answer.text
    else:
        more = {"revised_content": WITHOUT_IT} if change == "revise" else {}
        await correct(ways, await text_of(ways, entry), change, **more)


async def named_in(ways: SimpleNamespace, entry: str) -> str:
    """The row of the shop, which a memory's entry has a link to."""
    [shop] = [
        each for each, fact in (await drawn_from(ways, entry)).items() if "mentions Z" in fact
    ]
    return shop


async def reads(ways: SimpleNamespace, who: str, shop: str, *near: str) -> dict[str, str]:
    """Every answer that has the shop, with the words of the answer."""
    caller, words = ways.member(who), {"query": NAME, "limit": 50}
    kind = shop.rpartition("_")[0]
    beside = [{"mode": "related", "entity_id": each, "limit": 50} for each in near]
    asked = [
        ("open", "GET", f"/entities/{shop}", {}),
        ("list", "GET", "/entities", {"params": {"page_size": 200}}),
        ("list by kind", "GET", "/entities", {"params": {"page_size": 200, "entity_type": kind}}),
        ("list by word", "GET", "/entities", {"params": {"page_size": 200, "search": "zephyr"}}),
        ("explore", "POST", "/search/explore", {"json": {"mode": "list", "types": [kind]}}),
        ("search", "POST", "/search", {"json": words}),
        ("plain search", "POST", "/search", {"json": {**words, "use_enhanced": False}}),
        ("search by kind", "POST", "/search", {"json": {**words, "types": [kind]}}),
        ("pack", "POST", "/context/pack", {"json": {"goal": NAME, "limit": 50}}),
        ("nodes", "GET", "/graph/nodes", {}),
        ("map", "GET", "/graph/full", {}),
        *(("beside a memory", "GET", f"/entities/{each}", {}) for each in near),
        *(("explore from a memory", "POST", "/search/explore", {"json": body}) for body in beside),
        *(("expand", "POST", "/search/expand", {"json": {"entity_ids": [each]}}) for each in near),
    ]
    answers = {}
    for way, method, path, body in asked:
        answer = await caller.ask(method, path, **body)
        assert answer.status_code in (200, 403, 404), (way, answer.text)
        if answer.status_code == 200 and shop in answer.text:
            answers[way] = answer.text
    for way, tool, body in (
        ("search", "search", {**words, "all_projects": True}),
        ("explore", "explore", {"mode": "list", "types": [kind], "limit": 200}),
        *(("explore from a memory", "explore", body) for body in beside),
    ):
        _status, text = await caller.use(tool, body)
        if shop in text:
            answers[f"mcp {way}"] = text
    return answers


# A memory that expires is marked stale.
CHANGES = ("delete", "redact", "mark_wrong", "mark_stale", "revise", "save", "remove the entry")


@pytest.mark.parametrize("change", CHANGES)
async def test_a_name_stays_in_the_words_of_another_memory(
    ways: SimpleNamespace, save: Save, asked: list[list[str]], change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    shop = await named_in(ways, first)
    assert shop == await named_in(ways, other)
    before = await reads(ways, "grace", shop, first, other)
    assert READS - before.keys() == set()
    assert OLD in before["open"]
    asked.clear()

    await change_it(ways, save, change, first)

    after = await reads(ways, "grace", shop, other)
    assert READS - after.keys() == set()
    assert NEW in after["open"]
    assert OLD not in after["open"]
    assert NEW in (await opens(ways, "ada", shop) or "")
    # The job that draws the name again doesn't ask for another one.
    assert asked.count([other]) == 1
    # A revise has the names of the new text drawn as well.
    assert [each for each in asked if each != [other]] == [[first]] * (change == "revise")


@pytest.mark.parametrize("change", CHANGES)
async def test_a_name_that_no_other_memory_mentions_goes(
    ways: SimpleNamespace, save: Save, asked: list[list[str]], change: str
) -> None:
    first = await save("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, first)
    asked.clear()

    await change_it(ways, save, change, first)

    # A revise has the names of the new text drawn.
    assert asked == [[first]] * (change == "revise")
    assert await reads(ways, "grace", shop, first) == {}


@pytest.mark.parametrize("stored_by", ["this version", "an older version"])
async def test_the_map_connects_a_memory_with_its_names(
    ways: SimpleNamespace, save: Save, stored_by: str
) -> None:
    note = await save("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD), kind="episode")
    names = set(await drawn_from(ways, note))
    assert len(names) >= 2
    if stored_by == "an older version":
        await ways.graph.client.execute_query(
            "UPDATE relates_to SET attributes.lifecycle_reconciliation_pending = $hold;",
            hold={f"parent:{note}": True},
        )

    async def connected(who: str) -> list[set[str]]:
        caller = ways.member(who)
        whole = (await caller.ask("GET", "/graph/full")).json()["edges"]
        listed = (await caller.ask("GET", "/graph/edges")).json()
        around = await caller.ask("POST", "/graph/subgraph", json={"entity_id": note, "depth": 1})
        near = around.json()["edges"] if around.status_code == 200 else []
        return [
            {edge["target"] for edge in edges if edge["source"] == note} & names
            for edges in (whole, listed, near)
        ]

    assert await connected("grace") == [names] * 3
    assert await connected("vic") == [set()] * 3

    await correct(ways, await text_of(ways, note), "hide")

    assert await connected("grace") == [set()] * 3


@pytest.mark.parametrize("change", CHANGES)
async def test_a_restored_memory_has_its_name_again(
    ways: SimpleNamespace, save: Save, asked: list[list[str]], change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    other = await save("ada", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    shop = await named_in(ways, first)
    await change_it(ways, save, "mark_wrong", first)
    assert NEW in (await opens(ways, "grace", shop) or "")
    await change_it(ways, save, change, other)
    assert await opens(ways, "grace", shop) is None
    asked.clear()

    await correct(ways, await text_of(ways, first), "restore")

    after = await reads(ways, "grace", shop, first)
    assert READS - after.keys() == set()
    for opened in (after["open"], await opens(ways, "ada", shop) or ""):
        assert OLD in opened
        assert NEW not in opened
    assert asked == [[first]]


@pytest.mark.parametrize("place", ["private", "another project"])
async def test_a_name_is_never_drawn_from_a_memory_of_other_readers(
    ways: SimpleNamespace, save: Save, asked: list[list[str]], place: str
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, first)
    where = {"scope": "private"} if place == "private" else {"project": ways.secret}
    hers = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode", **where)
    assert shop not in await drawn_from(ways, hers)
    # An entry can be moved after its links were drawn.
    [link] = [
        each
        for each in await ways.graph.relationship_manager.get_for_entity(first)
        if each.target_id == shop
    ]
    moved = link.model_copy(update={"id": f"rel_{uuid4().hex}", "source_id": hers})
    await ways.graph.relationship_manager.create(moved)
    asked.clear()

    await change_it(ways, save, "delete", first)

    assert asked == []
    for name in ("ada", "grace"):
        assert await reads(ways, name, shop) == {}


@pytest.mark.parametrize("action", ["delete", "redact"])
@pytest.mark.parametrize("asks", ["before it", "as it writes"])
async def test_a_late_job_leaves_the_name_of_another_memory_alone(
    ways: SimpleNamespace,
    save: Save,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    asks: str,
) -> None:
    title = f"Gate {uuid4().hex}"
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    gone = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, gone)
    assert shop == await named_in(ways, other)
    late = [(await ways.graph.entity_manager.get(gone)).model_dump(mode="json")]
    if asks == "before it":
        await change_it(ways, save, action, gone)
    else:
        from sibyl_core.projection import memory as projection

        write = projection._write_projection_entities

        async def correct_first(*arguments: Any, **named: Any) -> Any:
            await change_it(ways, save, action, gone)
            return await write(*arguments, **named)

        monkeypatch.setattr(projection, "_write_projection_entities", correct_first)

    await RunsAtOnce().enqueue_memory_projection(late, ways.id)

    for name in ("ada", "grace"):
        opened = await opens(ways, name, shop) or ""
        assert NEW in opened
        assert OLD not in opened


async def test_a_late_job_leaves_a_name_to_the_memory_that_can_come_back(
    ways: SimpleNamespace, save: Save, asked: list[list[str]]
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(NEW), kind="episode")
    gone = await save("ada", f"Shop {title}", BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, first)
    late = [(await ways.graph.entity_manager.get(gone)).model_dump(mode="json")]
    await correct(ways, await text_of(ways, gone), "redact")
    await correct(ways, await text_of(ways, first), "mark_wrong")

    await RunsAtOnce().enqueue_memory_projection(late, ways.id)
    assert await opens(ways, "grace", shop) is None
    stored = await ways.graph.entity_manager.get(shop)
    assert stored.metadata["source_entity_id"] == first
    asked.clear()

    await correct(ways, await text_of(ways, first), "restore")
    assert NEW in (await opens(ways, "grace", shop) or "")
    # Its name is open again with it, so nobody looks for another memory.
    assert asked == [[first]]


@pytest.mark.parametrize("change", ["delete", "mark_wrong", "revise", "save", "remove the entry"])
async def test_a_change_succeeds_without_the_queue(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    shop = await named_in(ways, first)

    class Down:
        def __getattr__(self, name: str) -> Any:
            raise ConnectionError("the queue is away")

    monkeypatch.setattr(queue, "get_queue", Down)

    await change_it(ways, save, change, first)

    assert OLD not in (await opens(ways, "ada", first) or "")
    assert await opens(ways, "grace", shop) is None
    if change == "mark_wrong":
        await correct(ways, await text_of(ways, first), "restore")
        assert OLD in (await opens(ways, "ada", first) or "")


@pytest.mark.parametrize("change", ["delete", "remove the entry"])
async def test_a_change_succeeds_when_its_names_cannot_be_looked_up(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    first = await save("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, first)

    async def fails(*_arguments: Any, **_named: Any) -> Any:
        raise ConnectionError("the store is away")

    monkeypatch.setattr(memory_lineage, "available_capture_projection_rows", fails)

    await change_it(ways, save, change, first)

    assert await opens(ways, "ada", first) is None
    assert await opens(ways, "grace", shop) is None


async def many(
    ways: SimpleNamespace, kind: EntityType, names: list[str], **metadata: Any
) -> list[str]:
    rows = [
        Entity(
            id=f"{kind.value}_{uuid4().hex}",
            entity_type=kind,
            name=name,
            content=name,
            organization_id=ways.id,
            metadata={"memory_scope": "project", "scope_key": ways.shared, **metadata},
        )
        for name in names
    ]
    await ways.graph.entity_manager.create_direct_bulk(rows, generate_embeddings=False)
    return [row.id for row in rows]


async def mention(ways: SimpleNamespace, *pairs: tuple[str, str]) -> None:
    """Store a link from each memory to a name, the newest last."""
    group, now = uuid4().hex, datetime.now(UTC)
    links = [
        Relationship(
            id=f"rel_{group}_{number:03}",
            source_id=memory,
            target_id=name,
            relationship_type=RelationshipType.MENTIONS,
            metadata={"auto_projected": True, "fact": "It mentions a name."},
            created_at=now + timedelta(seconds=number),
        )
        for number, (memory, name) in enumerate(pairs)
    ]
    await ways.graph.relationship_manager.create_direct_bulk(links, generate_embeddings=False)


async def test_a_name_comes_from_the_newest_memory(
    ways: SimpleNamespace, save: Save, asked: list[list[str]]
) -> None:
    first = await save("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD), kind="episode")
    shop = await named_in(ways, first)
    notes = await many(ways, EntityType.EPISODE, ["Note 1", "Note 2", "Note 3"])
    await mention(ways, *((note, shop) for note in notes))
    asked.clear()

    await change_it(ways, save, "delete", first)

    assert asked == [[notes[-1]]]


@pytest.mark.parametrize("why", ["purged", "archived"])
async def test_a_name_comes_from_an_older_memory_when_the_newest_are_gone(
    ways: SimpleNamespace, save: Save, asked: list[list[str]], why: str
) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    shop = await named_in(ways, first)
    notes = [f"Note {number}" for number in range(memory_lineage._MEMORIES_ASKED * 6)]
    blockers = {"a capture": {"revision": 2, "blocking": True}}
    corrected = await many(ways, EntityType.EPISODE, notes, correction_blockers=blockers)
    gone = {"raw_memory_id": str(uuid4())} if why == "purged" else {"review_state": "archived"}
    hidden = await many(ways, EntityType.EPISODE, notes, **gone)
    await mention(ways, *((memory, shop) for memory in [*corrected, *hidden]))
    asked.clear()

    await change_it(ways, save, "delete", first)

    assert asked == [[other]]
    assert NEW in (await opens(ways, "ada", shop) or "")


async def test_a_change_queues_a_job_for_every_25_memories_that_it_needs(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await save("ada", f"Gate {uuid4().hex}", WITHOUT_IT, kind="episode")
    jobs: list[list[str]] = []

    class Notes(RunsAtOnce):
        async def enqueue_memory_projection(
            self, sources: list[dict[str, Any]], group_id: str, **_options: Any
        ) -> str:
            jobs.append([source["id"] for source in sources])
            return "a job"

    monkeypatch.setattr(queue, "get_queue", Notes)
    count = 30
    drawn = {"category": "memory_projection", "projection_kind": "mention"}
    names = await many(
        ways,
        EntityType.TOPIC,
        [f"Name {number}" for number in range(count)],
        source_entity_id=first,
        **drawn,
    )
    memories = await many(ways, EntityType.EPISODE, [f"Note {number}" for number in range(count)])

    await mention(ways, (memories[0], names[0]), (memories[1], names[0]), (memories[0], names[1]))
    await change_it(ways, save, "delete", first)
    # The first memory mentions both names, so it is enough.
    assert jobs == [[memories[0]]]

    # Now every memory mentions the first name, and each has another one of its own.
    await mention(ways, *((memory, names[0]) for memory in memories))
    await mention(ways, *zip(memories[1:], names[1:], strict=True))
    await memory_lineage.redraw_shared_names(ways.graph.client, ways.id, [first])
    asked = [memory for job in jobs[1:] for memory in job]
    assert [len(job) for job in jobs[1:]] == [25, 4]
    # One of the first two memories is enough for the name that both mention.
    assert set(memories[2:]) < set(asked)
    assert len(set(asked)) == len(asked)


async def test_links_take_no_place_of_a_memory_in_a_pack(ways: SimpleNamespace, save: Save) -> None:
    text = f"{BOUGHT.format(OLD)} That was order"
    for number in range(16):
        await save("ada", f"Gate note {number}", f"{text} {number}.", kind="episode")

    async def packed() -> int:
        body = {"goal": NAME, "intent": "build"}
        answer = await ways.member("grace").ask("POST", "/context/pack", json=body)
        names = [item["name"] for part in answer.json()["sections"] for item in part["items"]]
        return sum("Gate note" in name for name in names)

    beside_links = await packed()
    await ways.graph.client.execute_query("DELETE relates_to;")

    assert beside_links == await packed() > 0
