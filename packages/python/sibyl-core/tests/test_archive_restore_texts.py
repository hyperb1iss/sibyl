"""After a graph restore, the texts that its entries have now are no replaced ones."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.migrate import graph_companion_restore
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client, content_raw_persistence, source_archive_store
from sibyl_core.services.bookkeeping import TEXT_REPLACED_AT
from sibyl_core.services.content_raw_persistence import (
    get_raw_memory,
    mark_texts_replaced,
    remember_raw_memory,
)
from sibyl_core.tools import admin
from sibyl_core.tools.admin import restore_backup
from tests.test_archive_restore_batching import record_requests
from tests.test_archive_restore_values import CLEAN, MERGE, archive_of, written
from tests.test_archive_restore_values import graph as graph
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

ENTRIES = tuple(f"entry-{index}" for index in range(3))


async def capture(org: str, words: str) -> str:
    memory = await remember_raw_memory(
        organization_id=org,
        principal_id="owner",
        source_id=words,
        raw_content=words,
        embedding_provider=None,
    )
    return memory.id


async def replace_texts(org: str, replaced: dict[str, str]) -> None:
    await mark_texts_replaced(org, replaced, current=replaced.values(), before=datetime.now(UTC))


async def marked(org: str, texts: list[str]) -> list[str]:
    found = [await get_raw_memory(organization_id=org, memory_id=text) for text in texts]
    return [
        memory.raw_content for memory in found if memory and memory.metadata.get(TEXT_REPLACED_AT)
    ]


@pytest.fixture
async def edited(graph, content_store):
    """Three entries that got another text since the backup, and the backup."""
    org = graph.client.group_id
    first = [await capture(org, f"{entry} before") for entry in ENTRIES]
    await graph.entity_manager.create_direct_bulk(
        [
            Entity(
                id=entry,
                entity_type=EntityType.DECISION,
                name=entry,
                content=f"{entry} before",
                metadata={"raw_memory_id": text},
            )
            for entry, text in zip(ENTRIES, first, strict=True)
        ]
    )
    archive = await archive_of(graph)
    second = [await capture(org, f"{entry} after") for entry in ENTRIES]
    for entry, text in zip(ENTRIES, second, strict=True):
        await graph.entity_manager.update(
            entry, {"content": f"{entry} after", "metadata": {"raw_memory_id": text}}
        )
    await replace_texts(org, dict(zip(first, second, strict=True)))
    assert len(await marked(org, first)) == 3
    return archive, first


async def test_a_second_run_recalls_the_texts_that_a_stopped_one_did_not(
    graph, edited, monkeypatch
):
    archive, first = edited
    org = graph.client.group_id
    with monkeypatch.context() as patch:
        # The process ends when the graph is restored.
        patch.setattr(admin, "_recall_current_texts", AsyncMock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            await restore_backup(archive, organization_id=org, **CLEAN)
    assert len(await marked(org, first)) == 3
    sent = record_requests(monkeypatch, graph.client)

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert result.success, result.errors
    assert (result.entities_restored, written(sent)) == (0, [])
    assert await marked(org, first) == []


@pytest.mark.parametrize("partway", [False, True])
async def test_a_restore_says_when_the_texts_could_not_be_recalled(
    graph, edited, monkeypatch, partway
):
    archive, first = edited
    org = graph.client.group_id
    with monkeypatch.context() as patch:
        closed = AsyncMock(side_effect=ConnectionError("the socket closed"))
        patch.setattr(content_raw_persistence, "mark_texts_replaced", closed)
        if partway:
            patch.setattr(graph_companion_restore, "apply_companions", closed)
        result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert not result.success
    *stopped, told = result.errors
    assert "running the same restore again changes that" in told
    if partway:
        assert ["stopped partway" in error for error in stopped] == [True]
    else:
        assert stopped == []
        assert told.startswith("the graph was restored, but earlier texts")
        assert result.entities_restored == 3
    assert len(await marked(org, first)) == 3

    again = await restore_backup(archive, organization_id=org, **CLEAN)

    assert again.success, again.errors
    assert await marked(org, first) == []


async def test_a_restore_that_stops_partway_recalls_the_texts_that_it_wrote(
    graph, edited, monkeypatch
):
    archive, first = edited
    org = graph.client.group_id
    monkeypatch.setattr(
        graph_companion_restore, "apply_companions", AsyncMock(side_effect=RuntimeError("no"))
    )

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert [error.split(" ", 2)[:2] for error in result.errors] == [["restore", "refused"]]
    assert await marked(org, first) == []


async def test_what_happens_to_an_entry_during_the_restore_counts(graph, edited, monkeypatch):
    """One is deleted when it was just restored, and one gets another text."""
    archive, first = edited
    org = graph.client.group_id
    third = await capture(org, "entry-1 later")
    reopen = admin._reopen_graph_embedding_plane

    async def meanwhile(*args):
        await reopen(*args)
        await graph.entity_manager.delete("entry-0")
        await replace_texts(org, {first[1]: third})

    monkeypatch.setattr(admin, "_reopen_graph_embedding_plane", meanwhile)

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert result.success, result.errors
    assert await marked(org, first) == ["entry-0 before", "entry-1 before"]


async def test_a_merge_leaves_the_marks_of_entries_with_a_newer_text(graph, edited):
    archive, first = edited

    result = await restore_backup(archive, organization_id=graph.client.group_id, **MERGE)

    assert result.success, result.errors
    assert len(await marked(graph.client.group_id, first)) == 3


async def test_texts_are_recalled_in_batches(graph, edited, monkeypatch):
    monkeypatch.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 2)
    archive, first = edited
    sent = record_requests(monkeypatch, graph.client)

    result = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)

    assert result.success, result.errors
    asked = [params["entries"] for query, params in sent if "raw_memory_id AS text" in query]
    # The two projects of the graph have no text, so nobody asks for them.
    assert sorted(map(len, asked)) == [1, 2]
    assert sorted(entry for batch in asked for entry in batch) == list(ENTRIES)
    assert await marked(graph.client.group_id, first) == []


async def test_a_backup_without_texts_asks_the_content_store_nothing(graph, monkeypatch):
    archive = await archive_of(graph)
    session = Mock(side_effect=ConnectionError)
    monkeypatch.setattr(content_client, "surreal_content_client", session)

    result = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)

    assert result.success, result.errors
    session.assert_not_called()


async def test_a_content_store_without_a_schema_has_no_texts(graph, edited, monkeypatch):
    """As when a graph is restored into a new database."""
    archive, _first = edited
    client = SurrealContentClient(url="memory://")

    @asynccontextmanager
    async def empty():
        yield client

    monkeypatch.setattr(content_client, "surreal_content_client", empty)
    try:
        result = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)
    finally:
        await client.close()

    assert result.success, result.errors
    assert result.entities_restored == 3
