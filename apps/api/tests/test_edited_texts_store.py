"""Names and facts follow the text of an entry that no memory is behind.

An entry that is added over MCP or posted has its text only on its row, so nothing
but the row says that it was edited. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.api.routes import entity_mutations
from sibyl.jobs import memory_extraction, queue
from sibyl.jobs.entities import project_memory_batch
from sibyl_core.memory_pipeline.source_lifecycle import TEXT_CHANGED_AT_KEY
from sibyl_core.models.memory_extraction import (
    ExtractedMemoryEntity,
    MemoryBatchEntityExtractionResult,
    SourceMemoryExtraction,
)
from sibyl_core.services import memory_lineage, source_archive_store
from sibyl_core.services.memory_lineage import redraw_shared_names
from tests.test_clean_keeps_what_stays_store import (
    backup as backup,  # noqa: PLC0414
    command as command,  # noqa: PLC0414
)
from tests.test_edits_reach_the_memory_store import (
    LAMP,
    RunsAtOnce,
    edit,
    jobs as jobs,  # noqa: PLC0414
)
from tests.test_every_read_agrees_store import read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import (
    BOUGHT,
    NEW,
    OLD,
    Save,
    drawn_from,
    neighbours,
    opens,
    save as save,  # noqa: PLC0414
    ways_to_find,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_shared_names_store import Remembers, asked as asked, named_in  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

WITHOUT_IT = "The gate opens with a key."

type Write = Callable[..., Awaitable[str]]


@pytest.fixture(params=["add", "post", "bulk"])
def write(request: pytest.FixtureRequest, ways: SimpleNamespace) -> Write:
    """Store an entry without a memory. Under a title that is taken, it edits that one."""

    async def stored(name: str, title: str, text: str) -> str:
        said = {"content": text, "entity_type": "episode"}
        placed = {**said, "name": title, "metadata": {"project_id": ways.shared}}
        if request.param == "add":
            given = {**said, "title": title, "project": ways.shared, "sync": True}
            status, answer = await ways.member(name).use("add", given)
            assert status == 200, answer
        else:
            bulk = {"entities": [{**placed, "skip_conflicts": True}]}
            path, body = (
                ("/entities/bulk", bulk)
                if request.param == "bulk"
                else ("/entities?sync=true", placed)
            )
            answer = await ways.member(name).ask("POST", path, json=body)
            assert answer.status_code in {200, 201}, answer.text
        [row] = await ways.graph.client.execute_query(
            "SELECT uuid, attributes.raw_memory_id AS memory FROM entity "
            "WHERE name = $title AND entity_type = 'episode';",
            title=title,
        )
        assert not row.get("memory")
        return str(row["uuid"])

    return stored


@pytest.mark.parametrize("change", ["edit", "save again"])
async def test_names_and_facts_follow_the_text(
    ways: SimpleNamespace, write: Write, change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, BOUGHT.format(OLD))
    before = await drawn_from(ways, entry)
    assert BOUGHT.format(OLD) in before.values()
    assert {"search", "pack"} <= await ways_to_find(ways, "grace", LAMP, OLD)

    if change == "edit":
        await edit(ways, entry, content=BOUGHT.format(NEW))
    else:
        assert await write("ada", title, BOUGHT.format(NEW)) == entry

    now = await drawn_from(ways, entry)
    assert BOUGHT.format(NEW) in now.values()
    assert OLD not in str(now)
    for name in ("ada", "grace"):
        assert await ways_to_find(ways, name, LAMP, OLD) == set()
        assert {"search", "pack"} <= await ways_to_find(ways, name, LAMP, NEW)
        assert OLD not in await neighbours(ways, name, entry)
        for each in before.keys() | now.keys():
            assert OLD not in (await opens(ways, name, each) or "")
        assert all([await opens(ways, name, each) for each in now])


over_mcp = pytest.mark.parametrize("write", ["add"], indirect=True)


@over_mcp
async def test_a_new_title_is_the_one_that_names_quote(ways: SimpleNamespace, write: Write) -> None:
    title = uuid4().hex
    entry = await write("ada", f"Shed {title}", BOUGHT.format(OLD))
    shop = await named_in(ways, entry)
    assert "Shed" in (await opens(ways, "grace", shop) or "")

    await edit(ways, entry, name=f"Barn {title}")

    said = await opens(ways, "grace", shop) or ""
    assert "Barn" in said
    assert "Shed" not in said


@over_mcp
async def test_an_edit_of_anything_else_draws_nothing(
    ways: SimpleNamespace, write: Write, asked: list[list[str]]
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    before = await drawn_from(ways, entry)
    asked.clear()

    answer = await edit(ways, entry, tags=["shopping"], content=f" {BOUGHT.format(OLD)} ")

    assert TEXT_CHANGED_AT_KEY not in answer["metadata"]
    assert asked == []
    assert await drawn_from(ways, entry) == before
    assert all([await opens(ways, "grace", each) for each in before])


@over_mcp
@pytest.mark.parametrize("change", ["edit", "save again"])
async def test_a_name_goes_on_in_the_words_of_another_entry(
    ways: SimpleNamespace, write: Write, change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, BOUGHT.format(OLD))
    shop = await named_in(ways, entry)
    other = await write("grace", f"Shop {title}", BOUGHT.format(NEW))
    assert shop in await drawn_from(ways, other)
    assert OLD in (await opens(ways, "grace", shop) or "")

    if change == "edit":
        await edit(ways, entry, content=WITHOUT_IT)
    else:
        await write("ada", title, WITHOUT_IT)

    said = await opens(ways, "grace", shop) or ""
    assert NEW in said
    assert OLD not in said
    assert shop not in await drawn_from(ways, entry)
    assert shop in await drawn_from(ways, other)


@over_mcp
async def test_a_job_that_read_the_text_before_the_edit_shows_nothing_of_it(
    ways: SimpleNamespace, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", WITHOUT_IT)
    await edit(ways, entry, content=BOUGHT.format(OLD))
    read_before = await ways.graph.entity_manager.get(entry)
    await edit(ways, entry, content=BOUGHT.format(NEW))
    now = await drawn_from(ways, entry)

    late: dict[str, Any] = read_before.model_dump(mode="json", exclude={"embedding"})
    await project_memory_batch({}, [late], ways.id)

    assert await drawn_from(ways, entry) == now
    assert await ways_to_find(ways, "grace", LAMP, OLD) == set()
    assert all([await opens(ways, "grace", each) for each in now])


@over_mcp
async def test_names_from_a_model_that_read_the_text_before_the_edit_stay_away(
    ways: SimpleNamespace, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    queued = await ways.graph.entity_manager.get(entry)

    async def extract_many(prompts: list[str], **_: Any) -> list[Any]:
        assert OLD in str(prompts)
        await edit(ways, entry, content=BOUGHT.format(NEW))
        found = ExtractedMemoryEntity(
            name="Quasarwombat Lighting",
            summary=f"Makes the {OLD} lamp",
            confidence=0.9,
            evidence=BOUGHT.format(OLD),
        )
        source = SourceMemoryExtraction(source_id=entry, entities=[found])
        return [MemoryBatchEntityExtractionResult(sources=[source])]

    monkeypatch.setattr(
        memory_extraction,
        "memory_batch_entity_extractor",
        lambda **_: SimpleNamespace(extract_many=extract_many),
    )
    done = await memory_extraction.extract_memory_entities(
        {}, [queued.model_dump(mode="json", exclude={"embedding"})], ways.id
    )

    assert (done["errors"], done["projected_entities"]) == ([], 1)
    [made] = await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE name = 'Quasarwombat Lighting';"
    )
    for name in ("ada", "grace"):
        assert await opens(ways, name, made) is None
        assert await ways_to_find(ways, name, f"Quasarwombat Lighting {LAMP}", OLD) == set()
    assert OLD not in str(await drawn_from(ways, entry))


async def rows_drawn_from(ways: SimpleNamespace, entry: str) -> set[str]:
    rows = await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE attributes.source_entity_id = $entry "
        "AND attributes.projection_kind != NONE;",
        entry=entry,
    )
    return {*rows}


@over_mcp
@pytest.mark.parametrize("change", ["edit", "save again", "edit with a memory"])
async def test_an_edit_takes_the_place_of_what_was_drawn_before(
    ways: SimpleNamespace, write: Write, change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    if change == "edit with a memory":
        given = {"title": title, "content": BOUGHT.format(OLD), "kind": "episode"}
        status, _ = await ways.member("ada").use("remember", {**given, "project": ways.shared})
        assert status == 200
        [entry] = await ways.graph.client.execute_query(
            "SELECT VALUE uuid FROM entity WHERE name = $title AND entity_type = 'episode';",
            title=title,
        )
    else:
        entry = await write("ada", title, BOUGHT.format(OLD))
    first = await drawn_from(ways, entry)

    for text in (f"{BOUGHT.format(NEW)} Quill Traders sold it.", WITHOUT_IT, BOUGHT.format(OLD)):
        if change == "save again":
            await write("ada", title, text)
        else:
            await edit(ways, entry, content=text)
        now = await drawn_from(ways, entry)
        assert await rows_drawn_from(ways, entry) == now.keys()
        assert all([await opens(ways, "grace", each) for each in now])
    assert now == first


@over_mcp
@pytest.mark.parametrize("change", ["edit", "save again"])
async def test_a_link_that_somebody_made_to_a_name_outlives_an_edit(
    ways: SimpleNamespace, write: Write, change: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, BOUGHT.format(OLD))
    shop = await named_in(ways, entry)
    order = await write("grace", f"Order {title}", WITHOUT_IT)
    linked = {"expected_revision": 1, "related_to": [shop]}
    answer = await ways.member("grace").ask("POST", f"/entities/{order}/links", json=linked)
    assert answer.status_code == 200, answer.text

    async def write_anew(text: str) -> None:
        if change == "save again":
            await write("ada", title, text)
        else:
            await edit(ways, entry, content=text)

    await write_anew(BOUGHT.format(NEW))
    assert shop in await neighbours(ways, "grace", order)

    # Nobody is shown the name while no text has it, and then it is the same one.
    await write_anew(WITHOUT_IT)
    assert await opens(ways, "grace", shop) is None
    await write_anew(BOUGHT.format(OLD))
    assert shop in await neighbours(ways, "grace", order)


@over_mcp
async def test_a_name_that_was_written_again_meanwhile_stays(
    ways: SimpleNamespace, write: Write
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    manager = ways.graph.entity_manager
    drawn = await manager.get_many([*await drawn_from(ways, entry)])
    assert len(drawn) > 1
    await ways.graph.client.execute_query(
        "UPDATE entity SET revision += 1 WHERE uuid = $uuid;", uuid=drawn[0].id
    )

    gone = await manager.delete_outdated(entry, drawn)

    assert gone == {row.id for row in drawn[1:]}


@over_mcp
async def test_what_quotes_the_text_of_today_is_never_deleted(
    ways: SimpleNamespace, write: Write
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    rows = await rows_drawn_from(ways, entry)
    assert rows

    assert await redraw_shared_names(ways.graph.client, ways.id, [entry])

    assert await rows_drawn_from(ways, entry) == rows


@over_mcp
async def test_an_entry_that_was_never_edited_takes_a_name_over(
    ways: SimpleNamespace, write: Write
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, WITHOUT_IT)
    await edit(ways, entry, content=BOUGHT.format(OLD))
    shop = await named_in(ways, entry)
    other = await write("grace", f"Shop {title}", BOUGHT.format(NEW))
    assert shop in await drawn_from(ways, other)

    await edit(ways, entry, content=WITHOUT_IT)

    said = await opens(ways, "grace", shop) or ""
    assert NEW in said
    assert OLD not in said


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A model that finds one name in every text, and the entries that it was asked about."""
    asked_about: list[str] = []

    async def extract_many(prompts: list[str], **_: Any) -> list[Any]:
        [prompt] = prompts
        [source] = re.findall(r"episode_[0-9a-f]+", prompt)[:1]
        asked_about.append(source)
        found = ExtractedMemoryEntity(
            name="Quasarwombat Lighting", summary=f"Said by {source}", confidence=0.9
        )
        read = SourceMemoryExtraction(source_id=source, entities=[found])
        return [MemoryBatchEntityExtractionResult(sources=[read])]

    class Asks(RunsAtOnce):
        async def health(self) -> dict[str, int]:
            return {"queue_depth": 0}

        async def enqueue_memory_extraction(
            self, sources: list[dict[str, Any]], group_id: str, **options: Any
        ) -> str:
            for source, own in zip(sources, options.pop("created_source_ids"), strict=True):
                done = await memory_extraction.extract_memory_entities(
                    {}, [source], group_id, created_source_ids=[own], **options
                )
                assert not done["errors"], done
            return "a job"

    monkeypatch.setattr(memory_extraction, "get_queue", Asks)
    monkeypatch.setattr(memory_extraction.settings, "auto_extract_entities", True)
    monkeypatch.setattr(
        memory_extraction,
        "memory_batch_entity_extractor",
        lambda **_: SimpleNamespace(extract_many=extract_many),
    )
    return asked_about


@over_mcp
async def test_a_model_is_asked_again_after_an_edit(
    ways: SimpleNamespace, write: Write, model: list[str]
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, BOUGHT.format(OLD))
    other = await write("grace", f"Shop {title}", BOUGHT.format(NEW))
    for each in (entry, other):
        stored = (await ways.graph.entity_manager.get(each)).model_dump(mode="json")
        await memory_extraction.enqueue_memory_extraction_batches([stored], ways.id)
    assert model == [entry, other]
    [made] = await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE name = 'Quasarwombat Lighting';"
    )
    model.clear()

    await edit(ways, entry, name=f"Barn {title}")

    assert {*model} == {entry, other}
    assert await opens(ways, "grace", made)
    for each in (entry, other):
        assert made in await drawn_from(ways, each)


@over_mcp
async def test_a_new_description_is_a_new_text(ways: SimpleNamespace, write: Write) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", WITHOUT_IT)
    for text in (OLD, NEW):
        await edit(ways, entry, description=BOUGHT.format(text))
        assert BOUGHT.format(text) in (await drawn_from(ways, entry)).values()

    assert OLD not in str(await drawn_from(ways, entry))
    assert await ways_to_find(ways, "grace", LAMP, OLD) == set()


@over_mcp
@pytest.mark.parametrize("failed_once", [False, True])
async def test_a_new_title_stands_on_the_passages_of_the_text(
    ways: SimpleNamespace, write: Write, monkeypatch: pytest.MonkeyPatch, failed_once: bool
) -> None:
    aside = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))
    title = uuid4().hex
    entry = await write("ada", f"Shed {title}", f"{aside}\n\n{BOUGHT.format(OLD)}")
    passages = await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE entity_type = 'passage' AND content CONTAINS $word;",
        word=OLD,
    )
    assert passages
    if failed_once:
        with monkeypatch.context() as patched:
            gone = AsyncMock(side_effect=ConnectionError("the server went away"))
            patched.setattr(entity_mutations, "reproject_entity_passages", gone)
            refused = await ways.member("ada").ask(
                "PATCH", f"/entities/{entry}", json={"name": f"Barn {title}"}
            )
        assert refused.status_code == 500

    await edit(ways, entry, name=f"Barn {title}")

    asked_for = {"query": LAMP, "limit": 50}
    found = await ways.member("grace").ask("POST", "/search", json=asked_for)
    assert {*passages} <= {result["id"] for result in found.json()["results"]}
    for passage in passages:
        said = await opens(ways, "grace", passage) or ""
        assert f"Barn {title}" in said
        assert f"Shed {title}" not in said


@over_mcp
async def test_nobody_can_say_when_a_text_was_changed(ways: SimpleNamespace, write: Write) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))

    await edit(ways, entry, metadata={TEXT_CHANGED_AT_KEY: "yesterday"})

    assert TEXT_CHANGED_AT_KEY not in (await ways.graph.entity_manager.get(entry)).metadata
    assert await ways_to_find(ways, "grace", LAMP, OLD)


@over_mcp
async def test_an_edit_succeeds_without_the_queue(
    ways: SimpleNamespace, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))

    class Away(Remembers):
        async def enqueue_memory_projection(self, *_arguments: Any, **_named: Any) -> str:
            raise ConnectionError("the queue is away")

    monkeypatch.setattr(queue, "get_queue", Away)
    answer = await edit(ways, entry, content=BOUGHT.format(NEW))

    assert answer["content"] == BOUGHT.format(NEW)
    assert await ways_to_find(ways, "grace", LAMP, OLD) == set()
    assert {"search", "pack"} <= await ways_to_find(ways, "grace", LAMP, NEW)


@over_mcp
@pytest.mark.parametrize("how", ["clean", "overwrite"])
async def test_a_text_that_a_restore_puts_back_has_its_names_and_facts_again(
    ways: SimpleNamespace, write: Write, backup: SimpleNamespace, how: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, BOUGHT.format(OLD))
    other = await write("ada", f"Yearly {title}", "The inventory took Marlowe Anders two days.")
    before, others = await drawn_from(ways, entry), await drawn_from(ways, other)
    assert BOUGHT.format(OLD) in before.values()
    assert others
    await backup.take()
    await edit(ways, entry, content=BOUGHT.format(NEW))
    # Somebody deletes these by hand, and the text that they are from stays.
    for each in others:
        assert await ways.graph.entity_manager.delete(each)

    for _run in range(2):
        await (backup.restore() if how == "clean" else backup.overwrite())

        now = await drawn_from(ways, entry)
        assert before.items() <= now.items()
        assert all([await opens(ways, "grace", each) for each in before])
        around = await neighbours(ways, "grace", entry)
        assert OLD in around
        assert NEW not in around
        assert {"search", "pack"} <= await ways_to_find(ways, "grace", LAMP, OLD)
        assert await ways_to_find(ways, "grace", LAMP, NEW) == set()
        assert await drawn_from(ways, other) == {}


either_restore = pytest.mark.parametrize("how", ["clean", "overwrite"])


async def restored(backup: SimpleNamespace, how: str, *, fails: bool = False) -> None:
    await (backup.restore(fails=fails) if how == "clean" else backup.overwrite(fails=fails))


@over_mcp
@either_restore
async def test_names_and_facts_come_back_after_an_edit_that_was_taken_back(
    ways: SimpleNamespace, write: Write, backup: SimpleNamespace, how: str
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    before = await drawn_from(ways, entry)
    await backup.take()
    for word in (NEW, OLD):
        await edit(ways, entry, content=BOUGHT.format(word))

    await restored(backup, how)

    assert before.items() <= (await drawn_from(ways, entry)).items()
    assert all([await opens(ways, "grace", each) for each in before])


@pytest.mark.parametrize("save", ["mcp"], indirect=True)
@either_restore
async def test_names_and_facts_of_a_memory_come_back_the_same_way(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, how: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    before = await drawn_from(ways, entry)
    assert before
    await backup.take()
    for word in (NEW, OLD):
        assert await save("ada", title, BOUGHT.format(word), kind="episode") == entry

    await restored(backup, how)

    assert all([await opens(ways, "grace", each) for each in before])


@contextmanager
def stopping_after(monkeypatch: pytest.MonkeyPatch, written: set[str]) -> Iterator[None]:
    """A restore writes one row after the other, and stops when it has written one of these."""
    apply = source_archive_store.apply_source_restore

    async def stops(execute_query: Any, plan: Any) -> None:
        places = [n for n, batch in enumerate(plan.batches) if batch.units[0]["source"] in written]
        if places:
            plan.batches = plan.batches[: places[0] + 1]
        await apply(execute_query, plan)
        if places:
            raise ConnectionError("the server went away")

    with monkeypatch.context() as patched:
        patched.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 1)
        patched.setattr(source_archive_store, "apply_source_restore", stops)
        yield


@over_mcp
@either_restore
@pytest.mark.parametrize("last", ["a fact", "the entry"])
async def test_a_restore_that_stopped_is_finished_by_the_next(
    ways: SimpleNamespace,
    write: Write,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    last: str,
) -> None:
    entry = await write("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD))
    before = await drawn_from(ways, entry)
    await backup.take()
    await edit(ways, entry, content=WITHOUT_IT)

    with stopping_after(monkeypatch, {entry} if last == "the entry" else {*before}):
        await restored(backup, how, fails=True)

    await restored(backup, how)

    assert before.items() <= (await drawn_from(ways, entry)).items()
    assert all([await opens(ways, "grace", each) for each in before])
    assert LAMP in await neighbours(ways, "grace", entry)


@over_mcp
@either_restore
@pytest.mark.parametrize("stopped", [False, True])
async def test_a_name_comes_back_to_the_entries_of_two_people(
    ways: SimpleNamespace,
    write: Write,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    stopped: bool,
) -> None:
    """It quotes the first of them in the backup, and the other one since that was edited."""
    title = uuid4().hex
    first = await write("ada", f"One {title}", BOUGHT.format(OLD))
    second = await write("grace", f"Two {title}", BOUGHT.format(NEW))
    shop = await named_in(ways, first)
    await backup.take()
    await edit(ways, first, content=WITHOUT_IT)
    await edit(ways, second, by="grace", content=f"{BOUGHT.format(NEW)} It cost ten coins.")
    assert NEW in (await opens(ways, "ada", shop) or "")
    if stopped:
        with stopping_after(monkeypatch, {first, second}):
            await restored(backup, how, fails=True)

    for _run in range(2):
        await restored(backup, how)

        assert OLD in (await opens(ways, "grace", shop) or "")
        assert shop in await drawn_from(ways, first)
        assert shop in await drawn_from(ways, second)


@over_mcp
@either_restore
@pytest.mark.parametrize("moved", ["the first", "the second"])
async def test_a_name_quotes_the_entry_that_all_its_readers_can_open(
    ways: SimpleNamespace, write: Write, backup: SimpleNamespace, how: str, moved: str
) -> None:
    """Of two entries with this name, one went to a project that only Grace is in."""
    title = uuid4().hex
    first = await write("ada", f"One {title}", BOUGHT.format(OLD))
    second = await write("grace", f"Two {title}", BOUGHT.format(NEW))
    shop = await named_in(ways, first)
    await backup.take()
    leaves, stays, word = (first, second, NEW) if moved == "the first" else (second, first, OLD)
    text = f"{BOUGHT.format(OLD)} It cost ten coins." if moved == "the first" else WITHOUT_IT
    await edit(ways, first, content=text)
    await edit(ways, leaves, by="grace", metadata={"project_id": ways.secret})

    for _run in range(2):
        await restored(backup, how)

        for name in ("ada", "grace"):
            assert word in (await opens(ways, name, shop) or "")
            assert await opens(ways, name, stays)
        assert (await ways.member("ada").ask("GET", f"/entities/{leaves}")).status_code == 403


@over_mcp
async def test_every_name_is_drawn_again_when_many_edits_are_undone(
    ways: SimpleNamespace, write: Write, backup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two entries at a time, with more names between them than one change has drawn again."""
    monkeypatch.setattr(memory_lineage, "_NAMES_REDRAWN", 8)
    monkeypatch.setattr(memory_lineage, "_ENTRIES_REDRAWN", 2, raising=False)
    towns = ("Amber", "Birch", "Cedar", "Dahlia", "Ember", "Fjord")
    met = " ".join(f"We met {town} Traders." for town in towns)
    entries = [await write("ada", f"{uuid4().hex} {n}", met) for n in range(3)]
    await backup.take()
    shops = []
    for shop, entry in zip(("Hazel", "Iris", "Juniper"), entries, strict=True):
        await edit(ways, entry, content=f"I bought a lamp from {shop} Hardware yesterday.")
        sold = f"I sold a lamp to {shop} Hardware yesterday."
        newer = await write("grace", f"{uuid4().hex} {shop}", sold)
        shops += (await drawn_from(ways, entry)).keys() & (await drawn_from(ways, newer)).keys()
    assert len({*shops}) >= len(entries)

    await backup.overwrite()

    assert all([await opens(ways, "grace", shop) for shop in shops])


@over_mcp
@pytest.mark.parametrize("change", ["edit", "save again"])
@pytest.mark.parametrize("stopped", [False, True])
async def test_a_newer_entry_keeps_a_name_when_the_edit_that_had_it_is_undone(
    ways: SimpleNamespace,
    write: Write,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    stopped: bool,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("ada", title, WITHOUT_IT)
    before = await drawn_from(ways, entry)
    await backup.take()
    if change == "edit":
        await edit(ways, entry, content=BOUGHT.format(OLD))
    else:
        assert await write("ada", title, BOUGHT.format(OLD)) == entry
    newer = await write("grace", f"Shop {title}", BOUGHT.format(NEW))
    shop = await named_in(ways, newer)
    assert OLD in (await opens(ways, "grace", shop) or "")
    if stopped:
        with monkeypatch.context() as patched:
            gone = AsyncMock(side_effect=ConnectionError("the server went away"))
            patched.setattr(memory_lineage, "project_memory_entities", gone)
            await backup.overwrite(fails=True)

    await backup.overwrite()

    said = await opens(ways, "grace", shop) or ""
    assert NEW in said
    assert OLD not in said
    assert shop in await drawn_from(ways, newer)
    assert await drawn_from(ways, entry) == before
    assert OLD not in await neighbours(ways, "grace", entry)


@over_mcp
@pytest.mark.parametrize("change", ["edit", "save again"])
@pytest.mark.parametrize("says_that_it_is_shown", [False, True])
async def test_what_somebody_hid_stays_hidden_after_an_edit(
    ways: SimpleNamespace, write: Write, change: str, says_that_it_is_shown: bool
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await write("grace", title, BOUGHT.format(OLD))
    drawn = await drawn_from(ways, entry)
    if says_that_it_is_shown:
        await edit(ways, entry, by="grace", metadata={"excluded_from_recall": False})
    for each in drawn:
        await edit(ways, each, by="grace", metadata={"excluded_from_recall": True})

    for word in (NEW, OLD):
        if change == "edit":
            await edit(ways, entry, content=BOUGHT.format(word))
        else:
            assert await write("grace", title, BOUGHT.format(word)) == entry

        assert BOUGHT.format(word) in (await drawn_from(ways, entry)).values()
        assert not any([await opens(ways, "grace", each) for each in drawn])
