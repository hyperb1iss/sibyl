"""An entry that a restore leaves alone keeps what it is made from, and what was made from it.

It stays as it is when it was moved or hidden since the backup. Its raw memory
can be newer than the backup, and without it nobody could read the entry. Runs
the command itself, on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1,
on a live server.
"""

from __future__ import annotations

import asyncio
import tarfile
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from sibyl.cli import db, migrate
from sibyl.persistence import content_archive
from sibyl_core.memory_pipeline.source_lifecycle import CORRECTION_BLOCKERS_KEY
from sibyl_core.models.entities import EntityType
from sibyl_core.services import content_client, graph_client, source_archive_store
from sibyl_core.services.content_raw_persistence import remember_raw_memory
from sibyl_core.services.surreal_content import get_raw_memory
from sibyl_core.services.unfinished_corrections import finish_corrections
from sibyl_core.tools import admin
from tests.test_every_read_agrees_store import add
from tests.test_replaced_texts_store import (
    ASKED_FOR_THE_OLD,
    BOUGHT,
    NEW,
    NEW_TEXT,
    OLD,
    OLD_TEXT,
    Save,
    app as app,  # noqa: PLC0414
    correct,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    read as read,  # noqa: PLC0414
    save as save,  # noqa: PLC0414
    text_of,
    ways as ways,  # noqa: PLC0414
    ways_to_find,
    world as world,  # noqa: PLC0414
)
from tests.test_restored_texts_store import long

# How a memory was saved makes no difference to a restore.
pytestmark = pytest.mark.parametrize("save", ["mcp"], indirect=True)

PEOPLE = ("ada", "grace", "vic")

type Command = Callable[..., Awaitable[str]]


@pytest.fixture
async def command(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Command:
    """Run `sibyld migrate` or `sibyld db` on the stores of the test, and get what it says."""
    here = asyncio.get_running_loop()

    def run_async(work: Callable[..., Any]) -> Callable[..., Any]:
        # The connections of the test belong to its loop.
        @wraps(work)
        def wait(*args: Any, **how: Any) -> Any:
            return asyncio.run_coroutine_threadsafe(work(*args, **how), here).result()

        return wait

    for module in (migrate, db):
        monkeypatch.setattr(module, "run_async", run_async)
    monkeypatch.setattr(migrate, "_bootstrap_surreal_runtimes", lambda: None)
    closed = [AsyncMock(), AsyncMock()]
    monkeypatch.setattr(graph_client, "close_graph_clients", closed[0])
    monkeypatch.setattr(content_client, "close_shared_surreal_content_client", closed[1])
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: ways.content)
    monkeypatch.setattr(ways.content, "close", AsyncMock())

    async def run(*arguments: str, group: Any = migrate, fails: bool = False) -> str:
        done = await asyncio.to_thread(CliRunner().invoke, group.app, [*arguments])
        assert (done.exit_code != 0) is fails, (done.output, done.exception)
        # In a real process each step has a loop of its own, and opens its own connections.
        asks = "--clean" in arguments and "--skip-content" not in arguments
        assert [each.await_count for each in closed] == ([1, 1] if asks else [0, 0])
        for each in closed:
            each.reset_mock()
        return done.output

    return run


@pytest.fixture
def backup(command: Command, ways: SimpleNamespace, tmp_path: Path) -> SimpleNamespace:
    """What a person does: make a backup, and restore it later with --clean."""
    kind = ("--source-type", "surreal-archive", "--target-mode", "surreal")

    async def take(name: str = "backup", *, content_of_all: bool = False) -> None:
        path = str(tmp_path / f"{name}.tar.gz")
        which = ("--skip-graph",) if content_of_all else ("--org-id", ways.id)
        await command("export", *which, "--skip-auth", "--output", path)

    async def restore(
        name: str = "backup", *more: str, clean: bool = True, fails: bool = False
    ) -> str:
        flags = ("--yes", "--clean", *more) if clean else ("--yes", *more)
        path = str(tmp_path / f"{name}.tar.gz")
        return await command("import", path, *kind, *flags, fails=fails)

    async def overwrite(name: str = "backup", *, fails: bool = False) -> None:
        """Restore only the graph, over the entries that are there."""
        with tarfile.open(tmp_path / f"{name}.tar.gz") as archive:
            [graph] = [each for each in archive.getmembers() if each.name.endswith("graph.json")]
            archive.extract(graph, tmp_path, filter="data")
        path = str(tmp_path / graph.name)
        how = ("--org-id", ways.id, "--yes", "--overwrite")
        await command("restore", path, *how, group=db, fails=fails)

    return SimpleNamespace(take=take, restore=restore, overwrite=overwrite)


async def found(ways: SimpleNamespace, question: str, word: str) -> dict[str, set[str]]:
    """Who gets this word when they ask that, and in which ways."""
    each = {name: await ways_to_find(ways, name, question, word) for name in PEOPLE}
    return {name: by for name, by in each.items() if by}


async def text_now(ways: SimpleNamespace, memory: str) -> str | None:
    stored = await get_raw_memory(organization_id=ways.id, memory_id=memory)
    return stored.raw_content if stored else None


async def patched(ways: SimpleNamespace, entry: str, **metadata: Any) -> None:
    body = {"metadata": metadata}
    answer = await ways.member("grace").ask("PATCH", f"/entities/{entry}", json=body)
    assert answer.status_code == 200, answer.text


async def saved_since(
    ways: SimpleNamespace, save: Save, backup: Any, since: str
) -> SimpleNamespace:
    """An entry of the backup that says something else by now."""
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    first = await text_of(ways, entry)
    await backup.take()
    if since == "revised":
        await correct(ways, first, "revise", by="grace", revised_content=NEW_TEXT)
    else:
        for text in ("The gate opens with a third code.", NEW_TEXT)[since == "saved again" :]:
            assert await save("grace", title, text) == entry
    last = await text_of(ways, entry)
    return SimpleNamespace(title=title, entry=entry, first=first, last=last)


@pytest.mark.parametrize("since", ["saved again", "saved again twice", "revised"])
@pytest.mark.parametrize("then", ["moved", "moved and closed", "hidden", "left out of recall"])
async def test_an_entry_that_stays_is_read_as_before(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, since: str, then: str
) -> None:
    memory = await saved_since(ways, save, backup, since)
    if then.startswith("moved"):
        await patched(ways, memory.entry, project_id=ways.secret)
        if then == "moved and closed":
            await ways.auth.execute_query(
                "DELETE project_members WHERE project_id IN "
                "(SELECT VALUE uuid FROM projects WHERE graph_project_id = $project);",
                project=ways.secret,
            )
    elif then == "left out of recall":
        await patched(ways, memory.entry, excluded_from_recall=True)
    else:
        # The mark of an earlier text doesn't always name the later one.
        await ways.content.execute_query(
            "UPDATE raw_captures SET metadata.text_replaced_by = NONE "
            "WHERE metadata.text_replaced_by = $last;",
            last=memory.last,
        )
        before = await found(ways, memory.title, NEW)
        await correct(ways, memory.last, "hide", by="grace")
    if then != "hidden":
        before = await found(ways, memory.title, NEW)
    assert before.keys() == {"ada", "grace"}

    for _run in range(2):
        told = await backup.restore()

        assert "retained source" in told
        assert await text_of(ways, memory.entry) == memory.last
        assert await text_now(ways, memory.last) == NEW_TEXT
        assert await found(ways, ASKED_FOR_THE_OLD, OLD) == {}
        if then == "hidden":
            assert await found(ways, memory.title, NEW) == {}
        else:
            assert await found(ways, memory.title, NEW) == before

    if then == "hidden":
        await correct(ways, memory.last, "restore", by="grace")
        assert await found(ways, memory.title, NEW) == before


async def say(ways: SimpleNamespace, words: str, **made_from: int) -> str:
    memory = await remember_raw_memory(
        organization_id=ways.id,
        principal_id=ways.grace,
        source_id=words,
        title=words,
        raw_content=words,
        memory_scope="project",
        scope_key=ways.shared,
        accessible_projects=[ways.shared],
        metadata=sources(made_from),
        embedding_provider=None,
    )
    return memory.id


def sources(made_from: dict[str, int]) -> dict[str, Any]:
    return {"raw_source_ids": [*made_from], "source_bindings": made_from} if made_from else {}


async def note_on(ways: SimpleNamespace, title: str, made_from: dict[str, int]) -> str:
    fields = {"content": "One drill.", "metadata": {**ways.in_project, **sources(made_from)}}
    return await add(ways, EntityType.EPISODE, title, **fields)


async def made_again(
    ways: SimpleNamespace, note: str, made_from: dict[str, int], word: str = NEW
) -> None:
    fields = {"content": f"Two drills, both {word}.", "metadata": sources(made_from)}
    await ways.graph.entity_manager.update(note, fields)


async def test_a_note_that_stays_keeps_every_memory_behind_it(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    first = await say(ways, "The first drill.")
    note = await note_on(ways, "What the drills showed", {first: 1})
    edited = await note_on(ways, "Yearly inventory", {first: 1})
    await backup.take()
    await ways.graph.entity_manager.update(edited, {"content": "One drill, and tea."})
    diary = await say(ways, "A page of the diary.")
    second = await say(ways, "The second drill.", **{diary: 1})
    other = await say(ways, "Something else.")
    await made_again(ways, note, {first: 1, second: 1})
    await patched(ways, note, project_id=ways.secret)
    before = await found(ways, "What the drills showed", NEW)
    assert {"pack", "search", "mcp context"} <= before["grace"]

    await backup.restore()

    assert await found(ways, "What the drills showed", NEW) == before
    for each in (first, second, diary):
        assert await text_now(ways, each)
    # No entry needs this one, so it goes like everything that is newer than the backup.
    assert await text_now(ways, other) is None
    # That the two share a memory is no reason to keep an edit of this one.
    assert (await ways.graph.entity_manager.get(edited)).content == "One drill."


async def test_a_revised_memory_stays_for_every_entry_that_is_made_from_it(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    text = await text_of(ways, entry)
    drill = await say(ways, "The first drill.")
    note = await note_on(ways, "What the drills showed", {drill: 1})
    other = await save("grace", f"Other {title}", "It hangs on a hook.")
    await backup.take()
    await correct(ways, text, "revise", by="grace", revised_content=NEW_TEXT)
    hook = await text_of(ways, other)
    await correct(ways, hook, "revise", by="grace", revised_content="It hangs on a nail.")
    revised = await get_raw_memory(organization_id=ways.id, memory_id=text)
    assert revised is not None
    # Not the word of the revised entry, because a search for the note may find that too.
    await made_again(ways, note, {drill: 1, text: revised.revision}, OLD)
    await patched(ways, note, project_id=ways.secret)
    questions = ((title, NEW), ("What the drills showed", OLD))
    before = [await found(ways, *question) for question in questions]
    assert before[0].keys() == {"ada", "grace"}
    assert before[1].keys() >= {"grace"}

    for _run in range(2):
        told = await backup.restore()

        assert "existing source preserved: 1" in told
        assert [await found(ways, *question) for question in questions] == before
        # Nothing that stays is made from this one.
        assert await text_now(ways, hook) == "It hangs on a hook."
        assert (await ways.graph.entity_manager.get(other)).content == "It hangs on a hook."


async def test_an_entry_that_was_missing_gets_the_text_of_its_revised_memory(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    text = await text_of(ways, entry)
    drill = await say(ways, "The first drill.")
    note = await note_on(ways, "What the drills showed", {drill: 1})
    await backup.take()
    await correct(ways, text, "revise", by="grace", revised_content=NEW_TEXT)
    revised = await get_raw_memory(organization_id=ways.id, memory_id=text)
    assert revised is not None
    await made_again(ways, note, {drill: 1, text: revised.revision})
    await patched(ways, note, project_id=ways.secret)
    # Not deleted by anybody: the server lost it, and doesn't know that it was there.
    for table, key in (("entity", "uuid"), ("source_states", "source_id")):
        await ways.graph.client.execute_query(
            f"DELETE {table} WHERE {key} = $entry RETURN NONE;", entry=entry
        )

    for _run in range(2):
        await backup.restore()

        # The backup has its earlier text, and the memory stays revised for the note.
        assert await text_now(ways, text) == NEW_TEXT
        assert await found(ways, title, OLD) == {}
        await finish_corrections(ways.id, ways.graph)
        assert (await ways.graph.entity_manager.get(entry)).content == NEW_TEXT
        assert await opened(ways, [entry]) == [entry]


@pytest.mark.parametrize("correction", ["hide", "redact", "delete"])
async def test_a_memory_that_stays_takes_the_correction_that_the_backup_has(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, correction: str
) -> None:
    title = f"Gate {uuid4().hex}"
    text = await text_of(ways, await save("grace", title, OLD_TEXT))
    note = await note_on(ways, "What the drills showed", {text: 1})
    await backup.take("older")
    await correct(ways, text, correction, by="grace")
    await backup.take("newer")
    # The server is lost, and at first only the older backup is at hand.
    for table in ("entity", "relates_to", "episode", "mentions", "source_states"):
        await ways.graph.client.execute_query(f"DELETE {table} RETURN NONE;")
    for table in ("raw_captures", "source_states"):
        await ways.content.execute_query(
            f"DELETE {table} WHERE organization_id = $org RETURN NONE;", org=ways.id
        )
    await backup.restore("older")
    assert await found(ways, title, OLD) != {}
    # By now the note is newer than in the backup, so it stays, and needs its memory.
    for drills in (2, 3, 4):
        await ways.graph.entity_manager.update(note, {"content": f"{drills} drills."})
    await patched(ways, note, project_id=ways.secret)

    for _run in range(2):
        await backup.restore("newer")

        assert await found(ways, title, OLD) == {}


async def test_the_newer_text_of_an_entry_that_goes_back_does_not_stay(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    """A note that stays needs only the first text, which was replaced since."""
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    first = await text_of(ways, entry)
    note = await note_on(ways, "What the drills showed", {first: 1})
    await backup.take()
    assert await save("grace", title, NEW_TEXT) == entry
    newer = await text_of(ways, entry)
    await patched(ways, note, project_id=ways.secret)

    await backup.restore()

    assert await text_of(ways, entry) == first
    assert await text_now(ways, first) == OLD_TEXT
    assert await text_now(ways, newer) is None
    assert await found(ways, title, NEW) == {}


async def drawn_from(ways: SimpleNamespace, entry: str) -> list[str]:
    return await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE attributes.source_entity_id = $entry;", entry=entry
    )


async def opened(ways: SimpleNamespace, entries: list[str]) -> list[str]:
    """Those of these entries that Grace can open."""
    pages = [await ways.member("grace").ask("GET", f"/entities/{each}") for each in entries]
    assert {page.status_code for page in pages} <= {200, 404}
    return [each for each, page in zip(entries, pages, strict=True) if page.status_code == 200]


@pytest.mark.parametrize("where", ["on its page", "as a correction"])
async def test_an_edited_entry_goes_back_with_what_was_made_from_it(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, where: str
) -> None:
    """The edit closed the note and the facts, and that says nothing about who stays."""
    title = f"Shop {uuid4().hex}"
    entry = await save("grace", title, BOUGHT.format(OLD), kind="episode")
    text = await text_of(ways, entry)
    note = await note_on(ways, "What the shops sell", {text: 1})
    made = [note, *await drawn_from(ways, entry)]
    assert len(made) > 2
    before = await found(ways, title, OLD)
    assert before.keys() == {"ada", "grace"}
    assert await opened(ways, made) == made
    await backup.take()
    if where == "on its page":
        body = {"content": BOUGHT.format(NEW)}
        answer = await ways.member("grace").ask("PATCH", f"/entities/{entry}", json=body)
        assert answer.status_code == 200, answer.text
    else:
        await correct(ways, text, "revise", by="grace", revised_content=BOUGHT.format(NEW))
    assert await found(ways, title, OLD) == {}
    assert note not in await opened(ways, made)

    for _run in range(2):
        await backup.restore()

        assert await opened(ways, made) == made
        assert await found(ways, title, OLD) == before
    assert await found(ways, title, NEW) == {}


@pytest.mark.parametrize("closed", ["itself", "by its other memory", "a fact"])
async def test_a_note_that_stays_closed_does_not_keep_an_edited_entry(
    ways: SimpleNamespace,
    save: Save,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    closed: str,
) -> None:
    """It has the entry's earlier text, so it needs no later one."""
    title = f"Shop {uuid4().hex}"
    entry = await save("grace", title, BOUGHT.format(OLD), kind="episode")
    text = await text_of(ways, entry)
    drill = await say(ways, "The first drill.")
    note = await note_on(ways, "What the shops sell", {text: 1, drill: 1})
    other = await note_on(ways, "Where the shops are", {text: 1})
    made = [other, *await drawn_from(ways, entry)]
    before = await found(ways, title, OLD)
    await backup.take()
    if closed == "a fact":
        note = made.pop()
        await patched(ways, note, excluded_from_recall=True)
    elif closed == "itself":
        await patched(ways, note, excluded_from_recall=True)
    else:
        await correct(ways, drill, "hide", by="grace")
    await correct(ways, text, "revise", by="grace", revised_content=BOUGHT.format(NEW))
    assert await opened(ways, [note, *made]) == []
    if closed == "a fact":
        # It is in the new text too, so it was drawn again.
        revised = await get_raw_memory(organization_id=ways.id, memory_id=text)
        assert revised is not None
        fields = {"metadata": {**sources({text: revised.revision}), CORRECTION_BLOCKERS_KEY: {}}}
        await ways.graph.entity_manager.update(note, fields)

    for finishes in (False, True):
        with monkeypatch.context() as patch:
            if not finishes:
                patch.setattr(admin, "_settle_texts", AsyncMock(return_value=[]))
            await backup.restore()

        assert await opened(ways, [note, *made]) == made
    assert await found(ways, title, OLD) == before
    assert await found(ways, title, NEW) == {}


async def test_a_revised_memory_from_after_the_backup_stays_with_its_note(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    """The backup has no earlier text that it could go back to."""
    title = f"Shop {uuid4().hex}"
    text = await text_of(ways, await save("grace", title, BOUGHT.format(OLD), kind="episode"))
    note = await note_on(ways, "What the shops sell", {text: 1})
    await backup.take()
    drill = await say(ways, "The first drill.")
    fields = {"metadata": {**sources({text: 1, drill: 1}), "project_id": ways.secret}}
    await ways.graph.entity_manager.update(note, fields)
    await correct(ways, drill, "revise", by="grace", revised_content="The second drill.")

    for _run in range(2):
        await backup.restore()

        stays = await get_raw_memory(organization_id=ways.id, memory_id=drill)
        assert stays is not None
        assert stays.raw_content == "The second drill."


@pytest.mark.parametrize("correction", ["hide", "redact", "delete"])
async def test_what_was_made_from_a_memory_that_was_hidden_since_stays_closed(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, correction: str
) -> None:
    title = f"Shop {uuid4().hex}"
    entry = await save("grace", title, BOUGHT.format(OLD), kind="episode")
    text = await text_of(ways, entry)
    note = await note_on(ways, "What the shops sell", {text: 1})
    made = [entry, note, *await drawn_from(ways, entry)]
    await backup.take()
    await correct(ways, text, "revise", by="grace", revised_content=BOUGHT.format(NEW))
    await correct(ways, text, correction, by="grace")

    for _run in range(2):
        await backup.restore()

        assert await opened(ways, made) == []
    for word in (OLD, NEW):
        assert await found(ways, title, word) == {}


async def parts_of(ways: SimpleNamespace, entry: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The passages, facts and names that were drawn from an entry, and the links of them all."""
    rows = await ways.graph.client.execute_query(
        "SELECT uuid, name, content, attributes.correction_blockers AS closed FROM entity "
        "WHERE attributes.parent_entity_id = $entry OR attributes.source_entity_id = $entry;",
        entry=entry,
    )
    parts = {row.pop("uuid"): row for row in rows}
    links = await ways.graph.client.execute_query(
        "SELECT uuid, name, source_id, target_id FROM relates_to WHERE source_id IN $these;",
        these=[entry, *parts],
    )
    return parts, {row.pop("uuid"): row for row in links}


@pytest.mark.parametrize("way", ["clean", "overwrite"])
async def test_an_entry_that_stays_keeps_what_was_made_from_it(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, way: str
) -> None:
    title = f"Shop {uuid4().hex}"
    other = await save("grace", f"Before {title}", BOUGHT.format(OLD), kind="episode")
    entry = await save("grace", title, f"{BOUGHT.format(OLD)}\n\n{long(OLD, 3)}", kind="episode")
    beside, then = await parts_of(ways, other), await parts_of(ways, entry)
    await backup.take()
    body = {"content": f"{BOUGHT.format(NEW)}\n\n{long(NEW, 9)}"}
    answer = await ways.member("grace").ask("PATCH", f"/entities/{entry}", json=body)
    assert answer.status_code == 200, answer.text
    await patched(ways, entry, project_id=ways.secret)
    before = await parts_of(ways, entry)
    # Both have passages, facts and links that the other one doesn't have.
    assert all(old.keys() - new.keys() for old, new in zip(before, then, strict=True))
    assert then[1].keys() - before[1].keys()

    for _run in range(2):
        await (backup.restore if way == "clean" else backup.overwrite)()

        assert await parts_of(ways, entry) == before
        assert await parts_of(ways, other) == beside


async def fact_of(ways: SimpleNamespace, entry: str, kind: str) -> str:
    [fact] = [each for each in await drawn_from(ways, entry) if each.startswith(f"{kind}_")]
    return fact


async def lengthen(ways: SimpleNamespace, fact: str, word: str) -> None:
    """Edit a fact on its page into a text that is cut into passages, as any long one."""
    body = {"content": long(word, 4)}
    answer = await ways.member("grace").ask("PATCH", f"/entities/{fact}", json=body)
    assert answer.status_code == 200, answer.text


# The ID of a preference comes after that of a passage, and the ID of an event before it.
SAID = {"preference": "I prefer the {} lamp from Zephyr Hardware.", "event": BOUGHT}


@pytest.mark.parametrize("way", ["clean", "clean graph", "merge", "overwrite"])
@pytest.mark.parametrize("kind", SAID)
async def test_a_long_fact_comes_back_with_its_passages(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, kind: str, way: str
) -> None:
    entry = await save("grace", f"Shop {uuid4().hex}", SAID[kind].format(OLD), kind="episode")
    fact = await fact_of(ways, entry, kind)
    await lengthen(ways, fact, OLD)
    before = await parts_of(ways, fact)
    assert len(before[0]) > 1
    await backup.take()

    if way == "overwrite":
        await backup.overwrite()
    else:
        more = ("--skip-content",) if way == "clean graph" else ()
        await backup.restore("backup", *more, clean=way != "merge")

    assert await parts_of(ways, fact) == before


@pytest.mark.parametrize("way", ["clean", "overwrite"])
@pytest.mark.parametrize("kind", SAID)
async def test_a_fact_that_goes_back_loses_the_passages_of_its_newer_text(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, kind: str, way: str
) -> None:
    entry = await save("grace", f"Shop {uuid4().hex}", SAID[kind].format(OLD), kind="episode")
    fact = await fact_of(ways, entry, kind)
    before = await parts_of(ways, fact)
    await backup.take()
    await lengthen(ways, fact, NEW)
    assert len((await parts_of(ways, fact))[0]) > 1

    await (backup.restore if way == "clean" else backup.overwrite)()

    assert await parts_of(ways, fact) == before


async def test_an_entry_that_stays_keeps_a_newer_fact_and_its_passages(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    title = f"Shop {uuid4().hex}"
    entry = await save("grace", title, "Nothing yet.", kind="episode")
    await backup.take()
    assert await save("grace", title, BOUGHT.format(NEW), kind="episode") == entry
    fact = await fact_of(ways, entry, "event")
    await lengthen(ways, fact, NEW)
    await patched(ways, entry, project_id=ways.secret)
    before = await parts_of(ways, entry), await parts_of(ways, fact)
    assert len(before[1][0]) > 1

    for _run in range(2):
        await backup.restore()

        assert (await parts_of(ways, entry), await parts_of(ways, fact)) == before


@pytest.mark.parametrize("way", ["clean", "overwrite"])
async def test_an_entry_that_stays_keeps_the_links_that_people_made(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, way: str
) -> None:
    async def link(target: str) -> None:
        revision = (await ways.graph.entity_manager.get(note)).revision
        body = {"related_to": [target], "expected_revision": revision}
        answer = await ways.member("grace").ask("POST", f"/entities/{note}/links", json=body)
        assert answer.status_code == 200, answer.text

    async def linked() -> set[str]:
        links = await ways.graph.relationship_manager.get_for_entity(note, direction="outgoing")
        return {each.target_id for each in links}

    note = await note_on(ways, "What the shops sell", {})
    [first, second] = [await note_on(ways, f"Shop {street}", {}) for street in ("Elm", "Oak")]
    await link(first)
    await backup.take()
    for each in await ways.graph.relationship_manager.get_for_entity(note, direction="outgoing"):
        await ways.graph.relationship_manager.delete(each.id)
    newer = await note_on(ways, "Shop Birch", {})
    await link(second)
    await link(newer)
    await patched(ways, note, project_id=ways.secret)
    assert await linked() == {second, newer}

    for _run in range(2):
        await (backup.restore if way == "clean" else backup.overwrite)()

        # With --clean, what is newer than the backup goes, and the link to it.
        assert await linked() == ({second} if way == "clean" else {first, second, newer})


@pytest.mark.parametrize("whose", ["one organization", "all organizations"])
@pytest.mark.parametrize("since", ["saved again", "revised", "new"])
async def test_without_the_graph_the_memory_of_every_entry_stays(
    ways: SimpleNamespace,
    save: Save,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    since: str,
    whose: str,
) -> None:
    # The entries are read a page at a time, and there is more than one page.
    monkeypatch.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 2)
    every = whose == "all organizations"
    title = f"Gate {uuid4().hex}"
    entry = None if since == "new" else await save("grace", title, OLD_TEXT)
    # What no entry is made from.
    plain = await say(ways, "A plain capture.")
    await backup.take(content_of_all=every)
    if since == "revised":
        first = await text_of(ways, str(entry))
        await correct(ways, first, "revise", by="grace", revised_content=NEW_TEXT)
    else:
        entry = await save("grace", title, NEW_TEXT)
    later = await say(ways, "A later capture.")
    diary = await say(ways, "A page of the diary.")
    drill = await say(ways, "The first drill.", **{diary: 1})
    await note_on(ways, "What the drills showed", {drill: 1})
    before = await found(ways, title, NEW)
    assert before.keys() == {"ada", "grace"}

    for _run in range(2):
        told = await backup.restore(
            "backup", "--skip-graph", *(("--global-content-scope",) if every else ())
        )

        assert "Archive import complete" in told
        assert await found(ways, title, NEW) == before
        assert await found(ways, ASKED_FOR_THE_OLD, OLD) == {}
        assert await text_now(ways, later) is None
        for each in (plain, drill, diary):
            assert await text_now(ways, each) is not None


@pytest.mark.parametrize("way", ["clean", "overwrite"])
@pytest.mark.parametrize("since", ["saved again", "revised", "edited on its page"])
async def test_without_the_content_an_entry_has_the_text_of_its_memory(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, since: str, way: str
) -> None:
    """A restore of only the graph leaves the memories alone. The minute job does the rest."""
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    first = await found(ways, title, OLD)
    await backup.take()
    if since == "saved again":
        await save("grace", title, NEW_TEXT)
    elif since == "revised":
        text = await text_of(ways, entry)
        await correct(ways, text, "revise", by="grace", revised_content=NEW_TEXT)
    else:
        body = {"content": NEW_TEXT}
        answer = await ways.member("grace").ask("PATCH", f"/entities/{entry}", json=body)
        assert answer.status_code == 200, answer.text
    last = await found(ways, title, NEW)
    assert first.keys() == last.keys() == {"ada", "grace"}

    for _run in range(2):
        if way == "clean":
            await backup.restore("backup", "--skip-content")
        else:
            await backup.overwrite()
        await finish_corrections(ways.id, ways.graph)

        if since == "saved again":
            # The memory with the text of the backup is another one, and still there.
            assert await found(ways, title, OLD) == first
        else:
            assert await found(ways, title, NEW) == last
            assert await found(ways, ASKED_FOR_THE_OLD, OLD) == {}


async def test_the_memory_of_an_entry_that_did_not_change_goes_back_to_the_backup(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    title = f"Gate {uuid4().hex}"
    text = await text_of(ways, await save("grace", title, OLD_TEXT))
    was = await get_raw_memory(organization_id=ways.id, memory_id=text)
    await backup.take()
    await ways.content.execute_query(
        "UPDATE raw_captures SET tags = ['newer'] WHERE uuid = $text;", text=text
    )

    await backup.restore()

    now = await get_raw_memory(organization_id=ways.id, memory_id=text)
    assert was is not None
    assert now is not None
    assert now.tags == was.tags != ["newer"]


async def test_deleting_a_memory_after_the_restore_takes_its_first_text_along(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    """That goes from text to text, so the one between them has to be there too."""
    memory = await saved_since(ways, save, backup, "saved again twice")
    await patched(ways, memory.entry, project_id=ways.secret)
    await backup.restore()

    async def first_text() -> str:
        path = f"/entities/captures/{memory.first}"
        return (await ways.member("grace").ask("GET", path)).text

    assert OLD in await first_text()
    await correct(ways, memory.last, "delete", by="grace")
    assert OLD not in await first_text()


@pytest.mark.parametrize("what", ["entry", "memory"])
async def test_what_was_deleted_since_stays_deleted(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, what: str
) -> None:
    memory = await saved_since(ways, save, backup, "saved again")
    await patched(ways, memory.entry, project_id=ways.secret)
    if what == "entry":
        gone = await ways.member("owen").ask("DELETE", f"/entities/{memory.entry}")
        assert gone.status_code == 204, gone.text
    else:
        await correct(ways, memory.last, "delete", by="grace")

    for _run in range(2):
        await backup.restore()

        page = await ways.member("grace").ask("GET", f"/entities/{memory.entry}")
        assert page.status_code == 404
        for question, word in ((memory.title, NEW), (ASKED_FOR_THE_OLD, OLD)):
            assert await found(ways, question, word) == {}


async def test_both_halves_go_by_one_answer(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace
) -> None:
    """The content half hides the first text again, by which the entry would stay after all."""
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    first = await text_of(ways, entry)
    await correct(ways, first, "hide", by="grace")
    await backup.take()
    await correct(ways, first, "restore", by="grace")
    assert await save("grace", title, NEW_TEXT) == entry

    await backup.restore()

    assert await text_of(ways, entry) == first
    for word in (OLD, NEW):
        assert await found(ways, title, word) == {}
    await correct(ways, first, "restore", by="grace")
    assert {"pack", "search", "raw recall"} <= await ways_to_find(ways, "grace", title, OLD)


@pytest.mark.parametrize("stops", ["before it writes", "between content and graph"])
async def test_a_restore_that_stopped_is_finished_by_the_next_one(
    ways: SimpleNamespace,
    save: Save,
    backup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    stops: str,
) -> None:
    memory = await saved_since(ways, save, backup, "saved again")
    newer = await save("grace", f"Newer {memory.title}", "It hangs on a hook.")
    hook = await text_of(ways, newer)
    await patched(ways, memory.entry, project_id=ways.secret)
    before = await found(ways, memory.title, NEW)
    step = "what_stays" if stops == "before it writes" else "restore_backup"
    with monkeypatch.context() as patch:
        patch.setattr(admin, step, AsyncMock(side_effect=ConnectionError("the socket closed")))
        told = await backup.restore(fails=True)
    assert "the socket closed" in told
    assert await found(ways, memory.title, NEW) == before
    assert (await text_now(ways, hook) is None) is (stops != "before it writes")

    await backup.restore()

    assert await found(ways, memory.title, NEW) == before
    assert await text_now(ways, hook) is None
    assert (await ways.member("grace").ask("GET", f"/entities/{newer}")).status_code == 404


@pytest.mark.parametrize("clean", [True, False], ids=["clean", "merge"])
async def test_a_title_used_again_after_a_backup_without_it_goes_with_clean(
    ways: SimpleNamespace, save: Save, backup: SimpleNamespace, clean: bool
) -> None:
    """The backup lists the entry as deleted, so its new text and passages are newer."""
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, long(OLD, 9))
    gone = await ways.member("grace").ask("DELETE", f"/entities/{entry}")
    assert gone.status_code == 204, gone.text
    await backup.take()
    assert await save("grace", title, long(NEW, 9)) == entry
    text = await text_of(ways, entry)
    before = await found(ways, title, NEW)
    assert before.keys() == {"ada", "grace"}

    for _run in range(2):
        await backup.restore(clean=clean)

        left = await ways.graph.client.execute_query(
            "SELECT VALUE uuid FROM entity WHERE uuid = $entry "
            "OR attributes.parent_entity_id = $entry;",
            entry=entry,
        )
        assert bool(left) is not clean
        assert (await text_now(ways, text) is None) is clean
        assert await found(ways, title, NEW) == ({} if clean else before)
