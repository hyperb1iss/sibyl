"""What is drawn from a shared copy is drawn again after an edit, whatever comes in between.

An edit closes the passages, names and facts that were drawn from a copy before,
and marks the copy. The mark goes when they are drawn again, by the edit itself or
later by the lifecycle repair. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl.api.routes import entity_mutations
from sibyl.jobs import lifecycle_repair
from sibyl.persistence import content_archive
from sibyl_core.auth.memory_policy import SERVER_OWNED_METADATA_KEYS
from sibyl_core.models.entities import EntityType
from sibyl_core.services import edited_copies, revised_entries
from sibyl_core.services.bookkeeping import FACTS_DUE, UNREQUESTED_ENTITY_FIELDS
from sibyl_core.services.edited_copies import reopen_edited_copies
from sibyl_core.services.revised_entries import redraw_copy
from tests.test_edited_copies_store import (
    BOUGHT,
    EDITS,
    OLD_TEXT,
    READERS,
    ask,
    by_another_hand,
    capture,
    copy as copy,  # noqa: PLC0414
    desk as desk,  # noqa: PLC0414
    draw,
    drawn,
    edit,
    edited,
    found,
    opens,
    promote,
    readers,
    share,
    shown_of,
    through_a_backup,
)
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import NEW, OLD, correct
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

NEW_WORDS = EDITS["all of them"]
LONGEST = 2**10 * 60


async def mark(desk: SimpleNamespace, copy: str) -> Any:
    return (await desk.graph.entity_manager.get(copy)).metadata.get(FACTS_DUE)


async def waits(desk: SimpleNamespace, copy: str, **due: float) -> None:
    """Let the time pass that a copy waits after a try that didn't work out."""
    await desk.graph.client.execute_query(
        "UPDATE entity SET attributes.facts_due = $due WHERE uuid = $copy;",
        copy=copy,
        due={"tries": 0, "after": 0, **due},
    )


@pytest.fixture
def minute(desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One run of the scheduled job, and of what it puts into the queue."""
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=[desk.id]))

    async def run() -> dict[str, int]:
        done = await lifecycle_repair.repair_lifecycle_all_orgs({})
        assert done["failed_organizations"] == 0
        await desk.jobs.run()
        return done

    return run


async def assert_all_is_drawn(desk: SimpleNamespace, copy: str, before: set[str]) -> None:
    assert await mark(desk, copy) is None
    pieces = await drawn(desk, copy)
    shown = await shown_of(desk, "grace", pieces)
    assert len(shown) == len(pieces) >= len(before) - 1
    assert OLD not in str(shown)
    assert any('"entity_type":"event"' in each and NEW in each for each in shown)
    assert sum(f"The {NEW} lamp · passage" in each for each in shown) > 1
    assert copy in await found(desk, "grace", NEW)


def _the_server_stops(patch: pytest.MonkeyPatch, desk: SimpleNamespace) -> None:
    for module in (entity_mutations, edited_copies):
        patch.setattr(module, "redraw_copy", AsyncMock(return_value=False))


def _the_server_stops_halfway(patch: pytest.MonkeyPatch, desk: SimpleNamespace) -> None:
    # What was drawn before is gone by then, and nothing new is there.
    patch.setattr(revised_entries, "make_passages", AsyncMock(return_value=False))


def _the_passages_fail(patch: pytest.MonkeyPatch, desk: SimpleNamespace) -> None:
    failing = AsyncMock(side_effect=ConnectionError("The database is away."))
    patch.setattr(revised_entries, "reproject_entity_passages", failing)


def _the_queue_refuses(patch: pytest.MonkeyPatch, desk: SimpleNamespace) -> None:
    failing = AsyncMock(side_effect=ConnectionError("The queue is away."))
    patch.setattr(desk.jobs, "enqueue_memory_projection", failing)


FAULTS = [_the_server_stops, _the_server_stops_halfway, _the_passages_fail, _the_queue_refuses]


@pytest.mark.parametrize("fault", FAULTS)
async def test_what_an_edit_could_not_draw_is_drawn_later(
    desk: SimpleNamespace, copy: str, minute: Any, monkeypatch: pytest.MonkeyPatch, fault: Any
) -> None:
    await reopen_edited_copies(desk.graph)
    before = await drawn(desk, copy)
    with monkeypatch.context() as patch:
        fault(patch, desk)
        # The edit itself is stored.
        await edited(desk, copy, "grace", **NEW_WORDS)
    assert await mark(desk, copy)
    assert await readers(desk, copy) == READERS
    assert OLD not in str(await shown_of(desk, "grace", before))

    if fault is not _the_server_stops:
        await waits(desk, copy)
    await minute()

    await assert_all_is_drawn(desk, copy, before)


@pytest.mark.parametrize("fault", FAULTS)
async def test_the_same_edit_again_draws_what_is_due(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch, fault: Any
) -> None:
    before = await drawn(desk, copy)
    with monkeypatch.context() as patch:
        fault(patch, desk)
        await edited(desk, copy, "grace", **NEW_WORDS)

    await edited(desk, copy, "grace", **NEW_WORDS)

    await desk.jobs.run()
    await assert_all_is_drawn(desk, copy, before)


@pytest.mark.parametrize("fault", FAULTS)
async def test_what_the_repair_could_not_draw_is_drawn_later(
    desk: SimpleNamespace, copy: str, minute: Any, monkeypatch: pytest.MonkeyPatch, fault: Any
) -> None:
    before = await drawn(desk, copy)
    await by_another_hand(desk, copy, **NEW_WORDS)
    with monkeypatch.context() as patch:
        fault(patch, desk)
        assert (await minute())["recovered"] == 1
    assert await readers(desk, copy) == READERS

    if fault is not _the_server_stops:
        await waits(desk, copy)
    await minute()

    await assert_all_is_drawn(desk, copy, before)


async def test_a_copy_that_never_works_out_is_tried_less_and_less(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = AsyncMock(return_value=False)
    monkeypatch.setattr(revised_entries, "make_passages", failing)
    await reopen_edited_copies(desk.graph)
    await edited(desk, copy, "grace", **NEW_WORDS)

    for tried, wait in ((1, 60), (2, 120), (3, 240), (15, LONGEST)):
        due = await mark(desk, copy)
        assert due["after"] == pytest.approx(time.time() + wait, abs=50)
        # Until then it isn't even looked at.
        assert (await reopen_edited_copies(desk.graph)).pending == 0
        assert failing.await_count == min(tried, 4)
        await waits(desk, copy, tries=due["tries"] if tried < 3 else 13)
        assert (await reopen_edited_copies(desk.graph)).pending == 1


@pytest.mark.parametrize(
    ("odd", "tries"),
    [
        ("x", 0),
        (True, 0),
        ({}, 0),
        ({"tries": "x", "after": 0}, 0),
        ({"tries": None, "after": 0}, 0),
        ({"tries": 1.5, "after": 0}, 0),
        ({"tries": True, "after": 0}, 0),
        ({"tries": -5, "after": 0}, 0),
        ({"tries": 10**6, "after": 0}, 10),
    ],
)
async def test_a_mark_that_says_something_odd_waits_like_any_other(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch, odd: Any, tries: int
) -> None:
    await reopen_edited_copies(desk.graph)
    await desk.graph.client.execute_query(
        "UPDATE entity SET attributes.facts_due = $odd WHERE uuid = $copy;", odd=odd, copy=copy
    )
    # Whatever fails first, the wait is written by then.
    failing = AsyncMock(side_effect=ConnectionError("The database is away."))
    monkeypatch.setattr(revised_entries, "graph_derivation_current", failing)

    assert (await reopen_edited_copies(desk.graph)).pending == 1

    due = await mark(desk, copy)
    assert due["tries"] == tries
    assert due["after"] == pytest.approx(time.time() + 60 * 2**tries, abs=50)
    assert (await reopen_edited_copies(desk.graph)).pending == 0


async def test_copies_that_never_work_out_do_not_keep_the_others_waiting(
    desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edited_copies, "_PAGE", 2)
    copies = sorted([await share(desk, await capture(desk, f"Lamp {n}.")) for n in range(5)])
    for each in copies:
        await desk.graph.entity_manager.update(each, {"name": f"The {NEW} lamp"})
    draw = revised_entries.make_passages

    async def unless_first(runtime: Any, entity: Any) -> bool:
        return entity.id not in copies[:3] and await draw(runtime, entity)

    monkeypatch.setattr(revised_entries, "make_passages", unless_first)

    pending = [(await reopen_edited_copies(desk.graph)).pending for _run in range(4)]

    assert pending == [2, 1, 0, 0]
    assert [await mark(desk, each) is None for each in copies] == [False] * 3 + [True] * 2


async def test_nothing_is_drawn_from_a_copy_whose_original_was_corrected(
    desk: SimpleNamespace, copy: str, minute: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await reopen_edited_copies(desk.graph)
    with monkeypatch.context() as patch:
        _the_server_stops(patch, desk)
        await edited(desk, copy, "grace", **NEW_WORDS)
    await correct(desk, desk.memory, "hide")
    pieces = await drawn(desk, copy)

    await minute()

    # What nobody is shown was not drawn, and the next try waits.
    assert (await mark(desk, copy))["tries"] == 0
    assert await drawn(desk, copy) == pieces
    assert await shown_of(desk, "grace", pieces) == []


async def test_a_copy_waits_while_its_author_is_away(
    desk: SimpleNamespace, copy: str, minute: Any
) -> None:
    await reopen_edited_copies(desk.graph)
    before = await drawn(desk, copy)
    await desk.graph.entity_manager.update(copy, NEW_WORDS)
    query = desk.auth.execute_query
    [member] = await query(
        "SELECT * OMIT id FROM organization_members WHERE user_id = $ada;", ada=desk.ada
    )
    await query("DELETE organization_members WHERE user_id = $ada;", ada=desk.ada)
    await minute()
    assert await readers(desk, copy) == ()
    # It waits, and nothing is drawn or taken away meanwhile.
    assert (await mark(desk, copy))["tries"] == 0
    assert await drawn(desk, copy) == before

    await query("CREATE organization_members CONTENT $member;", member=member)
    await waits(desk, copy)
    await minute()

    assert await readers(desk, copy) == READERS
    await assert_all_is_drawn(desk, copy, before)


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("server", ["the same", "another"])
async def test_a_backup_of_a_copy_that_waits_is_finished_where_it_goes(
    desk: SimpleNamespace,
    copy: str,
    minute: Any,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    clean: bool,
    waiting: bool,
) -> None:
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: desk.content)
    monkeypatch.setattr(desk.content, "close", AsyncMock())
    await reopen_edited_copies(desk.graph)
    before = await drawn(desk, copy)
    await desk.graph.entity_manager.update(copy, NEW_WORDS)
    if waiting:
        await waits(desk, copy, tries=3, after=time.time() + 480)

    # What was drawn from the old words is closed, and stays so. The copy is open.
    assert await through_a_backup(desk, server=server, clean=clean) == before
    assert await readers(desk, copy) == READERS
    due = await mark(desk, copy)
    assert due
    if waiting:
        assert due["tries"] == 3
        await waits(desk, copy, tries=3)
    await minute()
    await assert_all_is_drawn(desk, copy, before)


@pytest.fixture(params=[{"reflection_source": True}, {"operational_source_id": "a run"}], ids=str)
async def promoted(desk: SimpleNamespace, request: pytest.FixtureRequest) -> str:
    """A copy of a memory that a reflection was made from, or a run."""
    said = {"title": "The lamp", "raw_content": OLD_TEXT, "metadata": request.param}
    memory = await ask(desk, "ada", "POST", "/memory/raw", json=said)
    return await promote(desk, memory.json()["id"])


async def test_every_promoted_copy_is_drawn_again(
    desk: SimpleNamespace, promoted: str, minute: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await draw(desk, promoted)
    before = await drawn(desk, promoted)
    # As after an edit on 1.10.0.
    await by_another_hand(desk, promoted, name="Another lamp")
    assert await readers(desk, promoted) == ()
    await minute()
    assert await readers(desk, promoted) == READERS

    with monkeypatch.context() as patch:
        _the_server_stops(patch, desk)
        await edited(desk, promoted, "grace", **NEW_WORDS)
    assert await mark(desk, promoted)
    await minute()

    await assert_all_is_drawn(desk, promoted, before)


async def test_a_promoted_copy_has_no_field_that_only_the_server_writes(
    desk: SimpleNamespace,
) -> None:
    """Whatever the metadata of its memory says. One that names other sources is refused."""
    fields = dict.fromkeys(SERVER_OWNED_METADATA_KEYS | UNREQUESTED_ENTITY_FIELDS, "as asked")
    del fields["raw_source_ids"]
    said = {"title": "The lamp", "raw_content": BOUGHT.format(OLD), "metadata": fields}
    memory = await ask(desk, "ada", "POST", "/memory/raw", json=said)

    copy = await promote(desk, memory.json()["id"])

    row = await desk.graph.entity_manager.get(copy)
    assert [name for name in fields if row.metadata.get(name) == "as asked"] == []
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("kind", ["topic", "passage"])
async def test_what_was_drawn_from_a_copy_has_no_mark_of_its_own(
    desk: SimpleNamespace, copy: str, kind: str
) -> None:
    """Nothing is drawn from it, as if it were a copy."""
    piece = min(each for each in await drawn(desk, copy) if each.startswith(kind))

    await desk.graph.entity_manager.update(piece, EDITS["name"])

    assert NEW in (await opens(desk, "grace", piece) or "")
    assert await mark(desk, piece) is None


async def test_a_copy_can_be_renamed_and_archived_at_once(desk: SimpleNamespace, copy: str) -> None:
    await reopen_edited_copies(desk.graph)
    before = await drawn(desk, copy)
    archived = {"metadata": {"lifecycle_state": "archived"}}

    await edited(desk, copy, "ada", **NEW_WORDS, **archived)

    # Nothing is drawn or taken away while it is archived.
    assert await drawn(desk, copy) == before
    assert await shown_of(desk, "grace", before) == []
    assert copy not in await found(desk, "grace", NEW)
    # It waits, and a try that is due makes it wait twice as long.
    assert (await mark(desk, copy))["tries"] == 0
    await waits(desk, copy)
    assert (await reopen_edited_copies(desk.graph)).pending == 1
    assert (await mark(desk, copy))["tries"] == 1
    assert (await reopen_edited_copies(desk.graph)).pending == 0

    recalled = {"metadata": {"lifecycle_state": "active"}}
    await desk.graph.entity_manager.update(copy, recalled)
    await waits(desk, copy)
    assert (await reopen_edited_copies(desk.graph)).pending == 0

    await desk.jobs.run()
    await assert_all_is_drawn(desk, copy, before)
    assert await readers(desk, copy) == READERS


async def test_a_copy_can_be_archived_with_the_words_that_it_has(
    desk: SimpleNamespace, copy: str
) -> None:
    row = await desk.graph.entity_manager.get(copy)
    archived = {"metadata": {"lifecycle_state": "archived"}}

    await edited(desk, copy, "ada", name=row.name, content=row.content, **archived)

    assert await mark(desk, copy) is None


async def test_an_entry_that_is_no_copy_gets_its_vector_with_a_mark_too(
    desk: SimpleNamespace,
) -> None:
    metadata = {**desk.in_project, FACTS_DUE: 1, "embedding_metadata": {"model": "offline"}}
    entry = await add(desk, EntityType.DECISION, f"The {OLD} lamp", metadata=metadata)

    answer = await edit(desk, entry, "ada", name=f"The {NEW} lamp")

    assert answer.status_code == 200, answer.text
    assert [[each["id"] for each in queued] for queued in desk.jobs.vectors] == [[entry]]


async def test_two_servers_draw_a_copy_once(desk: SimpleNamespace, copy: str) -> None:
    await desk.graph.entity_manager.update(copy, NEW_WORDS)
    row = await desk.graph.entity_manager.get(copy)

    assert await asyncio.gather(*(redraw_copy(desk.graph, row) for _server in range(2)))

    assert len(desk.jobs.due) == 1


async def test_an_edit_while_a_copy_is_drawn_is_drawn_too(
    desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD)))
    await reopen_edited_copies(desk.graph)
    draw = revised_entries.make_passages

    async def then_somebody_edits(runtime: Any, entity: Any) -> bool:
        monkeypatch.setattr(revised_entries, "make_passages", draw)
        made = await draw(runtime, entity)
        words = BOUGHT.format("saffron")
        await desk.graph.entity_manager.update(copy, {"content": words, "description": words})
        return made

    monkeypatch.setattr(revised_entries, "make_passages", then_somebody_edits)
    await edit(desk, copy, "grace", content=BOUGHT.format(NEW))
    assert isinstance(await mark(desk, copy), int)

    await reopen_edited_copies(desk.graph)

    await desk.jobs.run()
    assert await mark(desk, copy) is None
    shown = str(await shown_of(desk, "grace", await drawn(desk, copy)))
    assert "saffron" in shown
    assert NEW not in shown
