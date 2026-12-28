"""After an upgrade, entries follow the memories that an earlier version revised.

That version left a memory with its new text, and an entry with the old one that
nobody is shown. The upgrade marks every corrected memory, and the minute job
does the rest. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from sibyl_core.backends.surreal.schema_correction_due import mark_corrected_captures
from sibyl_core.services import memory_lineage
from tests.test_corrected_memory_store import (
    assert_found,
    edited,
    private_entry,
    private_text,
    revised,
    rows_with,
    saved,
    shared,
)
from tests.test_interrupted_corrections_store import (
    corrected,
    drawn,
    everything,
    failing,
    failures,
    marked,
    minute as minute,  # noqa: PLC0414
    remembered,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    correct,
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
)

LONG = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(5))


@pytest.fixture
def earlier(minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The world, with a way to revise as an earlier version did, and the upgrade from it."""

    async def revise(capture: str, text: str = "It is {word} now.", by: str = "ada") -> str:
        with monkeypatch.context() as older:
            older.setattr(memory_lineage, "follow_revised_text", AsyncMock(return_value=[]))
            return await revised(minute.member(by), capture, text)

    async def upgrade() -> None:
        await mark_corrected_captures(minute.content.execute_query)
        assert await marked(minute)
        with capture_logs() as logs:
            assert (await minute.tick())["failed_organizations"] == 0
        assert failures(logs) == []
        assert await marked(minute) == set()

    minute.revise, minute.upgrade = revise, upgrade
    return minute


async def test_entries_get_the_new_text_and_shared_copies_stay_hidden(
    earlier: SimpleNamespace,
) -> None:
    ada = earlier.member("ada")
    entry, capture, old = await saved(earlier, "ada")
    new = await earlier.revise(capture, by="grace")
    hers = f"heliotrope{uuid4().hex[:8]}"
    note = await private_text(ada, f"The code is {hers}.")
    noted = await private_entry(ada, note, f"The code is {hers}.")
    newer = await earlier.revise(note)
    promised = await private_text(ada, "The code is tamarind.")
    assert (await shared(ada, promised))["applied"]
    kept = await earlier.revise(promised)
    await assert_found(earlier, entry, new=new, old=old, by=())

    await earlier.upgrade()

    await assert_found(earlier, entry, new=new, old=old)
    await assert_found(earlier, noted, new=newer, old=hers, by=("ada",))
    assert await rows_with(earlier, "tamarind"), "the shared copy is left as it is"
    assert await rows_with(earlier, kept) == set()
    after = await everything(earlier)
    await earlier.upgrade()
    assert await everything(earlier) == after


@pytest.mark.parametrize("editor", ["ada", "grace"])
async def test_an_edited_entry_stays_as_it_is_and_hidden(
    earlier: SimpleNamespace, editor: str
) -> None:
    """Nothing else has the words of the edit."""
    entry, capture, _ = await saved(earlier, "ada")
    words = await edited(earlier.member(editor), entry)
    new = await earlier.revise(capture)
    await earlier.tick()
    before = await everything(earlier)

    await earlier.upgrade()

    assert await everything(earlier) == before
    await assert_found(earlier, entry, new=new, old=words, by=())


async def test_a_memory_that_was_taken_away_stays_away(earlier: SimpleNamespace) -> None:
    entry, capture, old = await saved(earlier, "ada", content=f"{LONG}\n\nThe code is tamarind.")
    new = await earlier.revise(capture, f"{LONG}\n\nIt is {{word}} now.")
    await correct(earlier.member("ada"), capture, "hide")

    await earlier.upgrade()

    await assert_found(earlier, entry, new=new, old=old, by=())
    after = await everything(earlier)
    await earlier.upgrade()
    assert await everything(earlier) == after


async def test_a_text_that_is_too_long_for_an_entry_does_not_keep_the_others_back(
    earlier: SimpleNamespace,
) -> None:
    hidden, much, before = await saved(earlier, "ada")
    word = await earlier.revise(much, "It is {word} now. " + "We deploy on Fridays. " * 2500)
    entry, capture, old = await saved(earlier, "ada")
    new = await earlier.revise(capture)

    await earlier.upgrade()

    assert await rows_with(earlier, word) == set()
    await assert_found(earlier, hidden, new=word, old=before, by=())
    await assert_found(earlier, entry, new=new, old=old)


async def test_an_entry_gets_the_passages_and_facts_that_it_is_missing(
    earlier: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The text was written, and then the process that made the rest from it was stopped."""
    capture = await remembered(earlier, earlier.shared)
    with monkeypatch.context() as older:
        for step in ("make_passages", "queue_facts"):
            older.setattr(memory_lineage, step, AsyncMock(return_value=True))
        assert await corrected(earlier, capture, "revise") is True
    await earlier.graph.client.execute_query(
        "UPDATE entity SET attributes.facts_due = NONE WHERE attributes.facts_due != NONE;"
    )
    assert await rows_with(earlier, "Lisbon") == {"episode"}
    assert drawn(earlier) == []

    await mark_corrected_captures(earlier.content.execute_query)
    with failing("the queue refuses"):
        await earlier.tick()
    assert await marked(earlier) == {capture}
    await earlier.upgrade()

    assert await rows_with(earlier, "Lisbon") == {"episode", "passage"}
    assert drawn(earlier) == ["Lisbon"]
    after = await everything(earlier)
    await earlier.upgrade()
    assert await everything(earlier) == after
    assert drawn(earlier) == ["Lisbon"]
