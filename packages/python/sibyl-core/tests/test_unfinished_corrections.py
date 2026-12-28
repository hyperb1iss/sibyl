"""The marks of corrections that still have rows to reach."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_NAME
from sibyl_core.backends.surreal.schema_correction_due import (
    CORRECTION_DUE_INDEX,
    mark_corrected_captures,
)
from sibyl_core.backends.surreal.schema_version import schema_version_record_id
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client, revised_entries, unfinished_corrections
from sibyl_core.services.content_raw_persistence import get_raw_memory, save_raw_memory
from sibyl_core.services.lifecycle_probe import probe_content_work

CORRECTED = {"correction_history": [{"action": "hide"}]}


@pytest.fixture
async def store(monkeypatch: pytest.MonkeyPatch):
    client = SurrealContentClient(url="memory://")
    monkeypatch.setattr(
        content_client, "get_shared_surreal_content_client", AsyncMock(return_value=client)
    )
    await bootstrap_content_schema(client, reset=True)

    async def capture(uuid: str, organization: str = "a", **fields: object) -> None:
        row = {"uuid": uuid, "organization_id": organization, "title": uuid, "raw_content": uuid}
        await client.execute_query("CREATE raw_captures CONTENT $row;", row=row | fields)

    async def marks() -> dict[str, datetime]:
        rows = await client.execute_query(
            "SELECT uuid, correction_due_at FROM raw_captures WHERE correction_due_at != NONE;"
        )
        return {row["uuid"]: row["correction_due_at"] for row in rows}

    yield SimpleNamespace(client=client, capture=capture, marks=marks)
    await client.close()


async def test_an_upgrade_marks_every_memory_that_was_corrected(store: SimpleNamespace) -> None:
    for statement in (
        f"REMOVE INDEX {CORRECTION_DUE_INDEX} ON raw_captures;",
        "REMOVE FIELD correction_due_at ON raw_captures;",
    ):
        await store.client.execute_query(statement)
    await store.client.execute_query(
        "UPDATE type::record($record) SET version = 63;",
        record=schema_version_record_id(CONTENT_SCHEMA_NAME),
    )
    await store.capture("never")
    await store.capture("never either", metadata={"correction_history": []})
    for number in range(3):
        await store.capture(f"corrected {number}", "ab"[number % 2], metadata=CORRECTED)
    before = await store.client.execute_query("SELECT * FROM raw_captures ORDER BY uuid;")

    await bootstrap_content_schema(store.client)

    assert set(await store.marks()) == {f"corrected {number}" for number in range(3)}
    after = await store.client.execute_query("SELECT * FROM raw_captures ORDER BY uuid;")
    assert [{**row, "correction_due_at": None} for row in after] == [
        {**row, "correction_due_at": None} for row in before
    ]
    work = await probe_content_work(store.client, stamps={}, verify_interval=60.0)
    assert work.corrections_marked == {"a", "b"}
    assert not work.idle("a", planes=[])
    assert work.idle("c", planes=[])


async def test_a_restore_marks_its_own_organizations(
    store: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More of them than one statement updates."""
    monkeypatch.setattr("sibyl_core.backends.surreal.schema_correction_due._BATCH_SIZE", 2)
    for number in range(5):
        await store.capture(f"mine {number}", metadata=CORRECTED)
    await store.capture("another's", "b", metadata=CORRECTED)

    await mark_corrected_captures(store.client.execute_query, ["a"])

    assert set(await store.marks()) == {f"mine {number}" for number in range(5)}


@pytest.mark.parametrize("again_at", [None, datetime.now(UTC) + timedelta(minutes=10)])
async def test_only_the_mark_that_was_read_is_settled(
    store: SimpleNamespace, again_at: datetime | None
) -> None:
    await store.capture("one", metadata=CORRECTED)
    await mark_corrected_captures(store.client.execute_query)
    (read,) = (await store.marks()).values()
    # Another correction of the same memory was saved since.
    await mark_corrected_captures(store.client.execute_query)
    (newer,) = (await store.marks()).values()
    assert newer != read

    await unfinished_corrections.settle_mark("a", "one", read, again_at=again_at)
    assert await store.marks() == {"one": newer}
    await unfinished_corrections.settle_mark("b", "one", newer, again_at=again_at)
    assert await store.marks() == {"one": newer}

    await unfinished_corrections.settle_mark("a", "one", newer, again_at=again_at)
    assert await store.marks() == ({"one": again_at} if again_at else {})
    work = await probe_content_work(store.client, stamps={}, verify_interval=60.0)
    assert work.corrections_marked == set(), "nothing to do now"


@pytest.mark.parametrize("corrected", [True, False])
async def test_a_new_review_state_marks_a_corrected_memory(
    store: SimpleNamespace, corrected: bool
) -> None:
    await store.capture("a note", metadata=CORRECTED if corrected else {}, review_state="pending")
    memory = await get_raw_memory(organization_id="a", memory_id="a note")
    assert memory is not None
    await save_raw_memory(memory, embedding_provider=None)
    assert await store.marks() == {}

    await save_raw_memory(replace(memory, review_state="archived"), embedding_provider=None)

    marks = await store.marks()
    assert set(marks) == ({"a note"} if corrected else set())
    for due_at in marks.values():
        await unfinished_corrections.settle_mark("a", "a note", due_at)
    assert await store.marks() == {}


async def test_the_facts_of_many_entries_are_asked_for_in_several_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = AsyncMock()
    monkeypatch.setattr(revised_entries, "get_queue_port", lambda: queue)
    entries = [
        Entity(id=f"episode_{number}", entity_type=EntityType.EPISODE, name="Trip")
        for number in range(60)
    ]

    assert await revised_entries.queue_projection("org", entries)

    asked = [
        call.kwargs["sources_data"] for call in queue.enqueue_memory_projection.await_args_list
    ]
    assert [len(sources) for sources in asked] == [25, 25, 10]
    assert [source["id"] for sources in asked for source in sources] == [
        entry.id for entry in entries
    ]
