"""A backup brings an entry back with its text, and searches find it by that text.

A memory that is saved again under its title gets another text, and the first
one is marked as replaced. A restore takes the mark away only when the entry
has that text again. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.services import content_client
from sibyl_core.services.bookkeeping import TEXT_REPLACED_AT, TEXT_REPLACED_BY
from sibyl_core.services.surreal_content import get_raw_memory
from sibyl_core.services.unfinished_corrections import finish_corrections
from sibyl_core.tools import admin
from tests.test_interrupted_corrections_store import failing
from tests.test_replaced_texts_store import (
    ASKED_FOR_THE_OLD,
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

# How the content and the graph are restored for each way to import.
CLEAN = {"clean": True, "skip_existing": False}
OVERWRITE = {"clean": False, "skip_existing": False}
MERGE = {"clean": False, "skip_existing": True}

# How a memory was saved makes no difference to a restore.
pytestmark = pytest.mark.parametrize("save", ["mcp"], indirect=True)


@pytest.fixture
def backups(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setattr(admin, "get_graph_runtime", AsyncMock(return_value=ways.graph))

    async def with_the_store(work: Any, *args: Any, **how: Any) -> Any:
        """Export and restore close the client that they get, which here is everybody's."""
        client = await content_client.get_shared_surreal_content_client()
        with monkeypatch.context() as patch:
            patch.setattr(client, "close", AsyncMock())
            patch.setattr(content_archive, "build_surreal_content_client", lambda: client)
            return await work(*args, **how)

    async def take() -> tuple[Any, Any]:
        content = await with_the_store(content_archive.export_content_archive_payload, ways.id)
        graph = await admin.create_backup(organization_id=ways.id)
        assert graph.success, graph.message
        return content, graph.backup_data

    async def restore(backup: tuple[Any, Any], mode: dict[str, bool]) -> Any:
        content, graph = deepcopy(backup)
        stays, left_alone = None, frozenset()
        if mode["clean"]:
            stays = await admin.what_stays(deepcopy(graph), organization_id=ways.id)
            left_alone = stays.captures
        done = await with_the_store(
            content_archive.restore_content_archive_payload,
            content,
            clean=mode["clean"],
            left_alone=left_alone,
        )
        assert done.success, done.errors
        result = await admin.restore_backup(graph, organization_id=ways.id, stays=stays, **mode)
        assert result.success, result.errors
        return result

    return SimpleNamespace(take=take, restore=restore)


async def lose_the_graph(ways: SimpleNamespace) -> None:
    for table in ("entity", "relates_to", "episode", "mentions", "source_states"):
        await ways.graph.client.execute_query(f"DELETE {table} RETURN NONE;")


async def mark_of(ways: SimpleNamespace, text: str) -> tuple[object, object]:
    memory = await get_raw_memory(organization_id=ways.id, memory_id=text)
    assert memory is not None
    return memory.metadata.get(TEXT_REPLACED_AT), memory.metadata.get(TEXT_REPLACED_BY)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
async def test_a_memory_that_was_saved_again_is_found_by_its_text_from_the_backup(
    ways: SimpleNamespace, save: Save, backups: SimpleNamespace, mode: dict[str, bool]
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    backup = await backups.take()
    before = {name: await ways_to_find(ways, name, title, OLD) for name in ("ada", "grace")}
    assert {"pack", "search", "raw recall", "mcp context"} <= before["grace"]
    assert await save("ada", title, NEW_TEXT) == entry
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()

    result = await backups.restore(backup, mode)

    assert result.entities_restored
    assert await text_of(ways, entry) == first
    assert await mark_of(ways, first) == (None, None)
    for name, found in before.items():
        assert await ways_to_find(ways, name, title, OLD) == found
        assert await ways_to_find(ways, name, ASKED_FOR_THE_OLD, OLD) == found
    if mode is CLEAN:
        assert await ways_to_find(ways, "grace", title, NEW) == set()

    again = await backups.restore(backup, mode)

    assert again.entities_restored == 0
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == before["grace"]


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize(
    "since", ["entry deleted", "title used again", "text deleted", "text redacted", "entry moved"]
)
async def test_a_restore_keeps_the_mark_when_the_entry_does_not_get_the_text_back(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    since: str,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    backup = await backups.take()
    assert await save("ada", title, NEW_TEXT) == entry
    second = await text_of(ways, entry)
    if since in {"entry deleted", "title used again"}:
        await ways.graph.entity_manager.delete(entry)
        if since == "title used again":
            assert await save("ada", title, "The gate opens with a third code.") == entry
    elif since == "entry moved":
        place = {"project_id": ways.secret, "scope_key": ways.secret}
        await ways.graph.entity_manager.update(entry, {"metadata": place})
    else:
        await correct(ways, second, "delete" if since == "text deleted" else "redact")
    mark = await mark_of(ways, first)
    assert mark[1] == second

    for _run in range(2):
        await backups.restore(backup, mode)

        assert await mark_of(ways, first) == mark
        for name in ("ada", "grace"):
            assert await ways_to_find(ways, name, ASKED_FOR_THE_OLD, OLD) == set()


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize(
    ("action", "named"),
    [("delete", True), ("hide", True), ("hide", False)],
    ids=["delete", "hide", "hide-unnamed"],
)
async def test_an_interrupted_correction_closes_its_entry_after_a_restore_too(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    action: str,
    named: bool,
) -> None:
    """The entry doesn't know of it yet, and with an earlier text it would never learn of it.

    The mark of the earlier text names the later one only if one person wrote both.
    """
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    backup = await backups.take()
    assert await save("ada", title, NEW_TEXT) == entry
    second = await text_of(ways, entry)
    if not named:
        await ways.content.execute_query(
            "UPDATE raw_captures SET metadata.text_replaced_by = NONE "
            "WHERE metadata.text_replaced_by = $second;",
            second=second,
        )
    with failing("the graph is down"):
        await correct(ways, second, action)

    async def closed() -> bool:
        assert await text_of(ways, entry) == second
        assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()
        row = await ways.graph.entity_manager.get(entry)
        return not graph_metadata_recallable(row.metadata)

    for _run in range(2):
        await backups.restore(backup, mode)
        assert not await closed()

    await finish_corrections(ways.id, ways.graph)
    assert await closed()

    await backups.restore(backup, mode)
    assert await closed()
    assert await get_raw_memory(organization_id=ways.id, memory_id=second) is not None


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize(
    ("action", "later"),
    [("hide", 1), ("mark_wrong", 2), ("delete", 2), (None, 2)],
    ids=["hide", "mark_wrong", "delete", "uncorrected"],
)
async def test_a_new_graph_gets_an_entry_back_unless_its_later_text_is_withheld(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    action: str | None,
    later: int,
) -> None:
    """Only the texts know of the correction then. ``later`` says how many came after the first."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    backup = await backups.take()
    before = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    for text in ("The gate opens with a third code.", NEW_TEXT)[-later:]:
        assert await save("ada", title, text) == entry
    last = await text_of(ways, entry)
    if action:
        await correct(ways, last, action)
    await lose_the_graph(ways)

    for _run in range(2):
        result = await backups.restore(backup, mode)

        held = [row["reason"] for row in result.integrity_conflicts if row["source_id"] == entry]
        page = await ways.member("grace").ask("GET", f"/entities/{entry}")
        found = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
        left = await get_raw_memory(organization_id=ways.id, memory_id=last)
        if action:
            assert (held, page.status_code, found) == (["retained_source_revocation"], 404, set())
            assert (await mark_of(ways, first))[0]
            assert left is not None
        else:
            assert (page.status_code, found) == (200, before)
            assert await mark_of(ways, first) == (None, None)
            assert (left is None) is (mode is CLEAN)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize("hidden", ["before the backup", "since the backup"])
async def test_a_new_graph_gets_a_hidden_entry_back_so_that_it_can_be_shown_again(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    hidden: str,
) -> None:
    """Here the text of the entry itself is hidden, and no later one."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    text = await text_of(ways, entry)
    if hidden == "before the backup":
        await correct(ways, text, "hide")
    backup = await backups.take()
    if hidden == "since the backup":
        await correct(ways, text, "hide")
    await lose_the_graph(ways)

    result = await backups.restore(backup, mode)
    await finish_corrections(ways.id, ways.graph)

    assert result.integrity_conflicts == []
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()
    row = await ways.graph.entity_manager.get(entry)
    assert not graph_metadata_recallable(row.metadata)

    await correct(ways, text, "restore")

    page = await ways.member("grace").ask("GET", f"/entities/{entry}")
    assert page.status_code == 200
    assert {"pack", "search"} <= await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
async def test_a_new_entry_with_a_deleted_ones_title_goes_with_clean_and_stays_without(
    ways: SimpleNamespace, save: Save, backups: SimpleNamespace, mode: dict[str, bool]
) -> None:
    """Its text is newer than the backup, so with --clean nothing may be left of the entry."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    backup = await backups.take()
    gone = await ways.member("grace").ask("DELETE", f"/entities/{entry}")
    assert gone.status_code == 204, gone.text
    assert await save("ada", title, NEW_TEXT) == entry
    text = await text_of(ways, entry)
    before = await ways_to_find(ways, "grace", title, NEW)
    assert {"pack", "search", "raw recall"} <= before

    for _run in range(2):
        result = await backups.restore(backup, mode)

        stays = mode is not CLEAN
        assert [row["reason"] for row in result.integrity_conflicts] == ["retained_tombstone"]
        assert await ways_to_find(ways, "grace", title, NEW) == (before if stays else set())
        rows = await ways.graph.client.execute_query(
            "SELECT VALUE uuid FROM entity WHERE uuid = $entry;", entry=entry
        )
        assert rows == ([entry] if stays else [])
        page = await ways.member("grace").ask("GET", f"/entities/{entry}")
        assert page.status_code == (200 if stays else 404)
        kept = await get_raw_memory(organization_id=ways.id, memory_id=text)
        assert (kept is not None) is stays

    assert await save("ada", title, NEW_TEXT) == entry
    assert await ways_to_find(ways, "grace", title, NEW) == before


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize(
    ("corrected", "action"), [("first", "hide"), ("second", "hide"), ("second", "delete")]
)
async def test_an_entry_stays_with_its_text_when_an_earlier_one_was_corrected(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    corrected: str,
    action: str,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    texts = {"first": await text_of(ways, entry)}
    backup = await backups.take()
    assert await save("ada", title, "The gate opens with a third code.") == entry
    texts["second"] = await text_of(ways, entry)
    assert await save("ada", title, NEW_TEXT) == entry
    last = await text_of(ways, entry)
    before = await ways_to_find(ways, "grace", title, NEW)
    assert {"pack", "search", "raw recall"} <= before
    await correct(ways, texts[corrected], action)

    for _run in range(2):
        result = await backups.restore(backup, mode)
        await finish_corrections(ways.id, ways.graph)

        # It can be read, so the report doesn't call it hidden.
        assert [row["reason"] for row in result.integrity_conflicts] == [
            "existing_source_preserved"
        ]
        assert await text_of(ways, entry) == last
        page = await ways.member("grace").ask("GET", f"/entities/{entry}")
        assert page.status_code == 200
        assert await ways_to_find(ways, "grace", title, NEW) == before
        assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()


def long(word: str, parts: int) -> str:
    """A text that is cut into about one passage for each part."""
    return "\n\n".join(f"Part {part}. " + f"We say {word} here. " * 50 for part in range(parts))


async def passages_of(ways: SimpleNamespace, entry: str) -> dict[str, str]:
    """What the passages of an entry say. Each is linked to it."""
    found = await ways.graph.client.execute_query(
        "SELECT uuid, content FROM entity WHERE attributes.parent_entity_id = $entry;", entry=entry
    )
    links = await ways.graph.relationship_manager.get_for_entity(entry, direction="incoming")
    passages = {str(row["uuid"]): str(row["content"]) for row in found}
    assert passages.keys() <= {link.source_id for link in links}
    return passages


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize(
    "edited", ["fewer passages", "fewer, then as many", "on the web", "revise"]
)
async def test_a_long_entry_comes_back_with_all_its_passages(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    edited: str,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, long(OLD, 9))
    before = await passages_of(ways, entry)
    assert len(before) > 7
    found = await ways_to_find(ways, "grace", title, OLD)
    assert {"pack", "search", "raw recall"} <= found
    backup = await backups.take()
    if edited == "on the web":
        body = {"content": long(NEW, 9)}
        answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)
        assert answer.status_code == 200, answer.text
    elif edited == "revise":
        await correct(ways, await text_of(ways, entry), "revise", revised_content=long(NEW, 9))
    else:
        for parts in (7, 9) if "then" in edited else (7,):
            assert await save("ada", title, long(NEW, parts)) == entry
    assert not any(OLD in text for text in (await passages_of(ways, entry)).values())

    await backups.restore(backup, mode)

    assert await passages_of(ways, entry) == before
    # Without --clean the memory of the entry keeps an edit that was made in it.
    if mode is CLEAN or "fewer" in edited:
        assert await ways_to_find(ways, "grace", title, OLD) == found
    assert (await backups.restore(backup, mode)).entities_restored == 0
    assert await passages_of(ways, entry) == before


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize("corrected", ["first", "last"])
async def test_the_passages_of_an_entry_that_is_held_back_do_not_change_either(
    ways: SimpleNamespace,
    save: Save,
    backups: SimpleNamespace,
    mode: dict[str, bool],
    corrected: str,
) -> None:
    """The entry stays with its last text, or stays out of a new graph if that is withheld."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, long(OLD, 9))
    first = await text_of(ways, entry)
    backup = await backups.take()
    assert await save("ada", title, long(NEW, 7)) == entry
    before = await passages_of(ways, entry)
    await correct(ways, first if corrected == "first" else await text_of(ways, entry), "hide")
    if corrected == "last":
        before = {}
        await lose_the_graph(ways)

    for _run in range(2):
        await backups.restore(backup, mode)

        assert await passages_of(ways, entry) == before
