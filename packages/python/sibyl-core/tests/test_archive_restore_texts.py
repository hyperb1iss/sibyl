"""After a graph restore, the texts that its entries have now are no replaced ones."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal import SurrealContentClient, schema_correction_due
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
from tests.test_archive_restore_values import CLEAN, MERGE, OVERWRITE, archive_of, written
from tests.test_archive_restore_values import graph as graph
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

ENTRIES = tuple(f"entry-{index}" for index in range(3))


async def capture(org: str, words: str, **placed: str) -> str:
    memory = await remember_raw_memory(
        organization_id=org,
        principal_id="owner",
        source_id=words,
        raw_content=words,
        embedding_provider=None,
        **placed,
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
        patch.setattr(admin, "_settle_texts", AsyncMock(side_effect=KeyboardInterrupt))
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


async def test_a_save_before_the_restore_reads_the_entry_is_undone(graph, edited, monkeypatch):
    archive, first = edited
    org = graph.client.group_id
    third = await capture(org, "entry-0 later")
    plan = source_archive_store.plan_source_restore

    async def saved_before(*args, **how):
        await graph.entity_manager.update("entry-0", {"metadata": {"raw_memory_id": third}})
        await replace_texts(org, {first[0]: third})
        return await plan(*args, **how)

    monkeypatch.setattr(source_archive_store, "plan_source_restore", saved_before)

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert result.success, result.errors
    assert await marked(org, first) == []


@pytest.mark.parametrize("fails", ["corrections", "texts", "both"])
async def test_corrections_and_texts_are_settled_in_turn_and_each_for_itself(
    graph, edited, monkeypatch, fails
):
    archive, first = edited
    org = graph.client.group_id
    asked = []

    def settling(what, work):
        async def settle(*args, **how):
            asked.append(what)
            if fails in {what, "both"}:
                raise ConnectionError("the socket closed")
            return await work(*args, **how)

        return settle

    for module, name, what in (
        (schema_correction_due, "mark_corrected_captures", "corrections"),
        (content_raw_persistence, "mark_texts_replaced", "texts"),
    ):
        monkeypatch.setattr(module, name, settling(what, getattr(module, name)))

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert asked == ["corrections", "texts"]
    told = [error.split()[5:7] for error in result.errors]
    about = {"corrections": ["corrections", "that"], "texts": ["earlier", "texts"]}
    assert told == [words for what, words in about.items() if fails in {what, "both"}]
    assert len(await marked(org, first)) == (0 if fails == "corrections" else 3)


@pytest.mark.parametrize("project", ["alpha", "beta"])
async def test_only_an_entry_for_the_readers_of_a_text_recalls_it(graph, content_store, project):
    """Two entries could name one raw memory once, so it isn't always the entry's own."""
    org = graph.client.group_id
    text = await capture(org, "before", memory_scope="project", scope_key="alpha")
    later = await capture(org, "after", memory_scope="project", scope_key="alpha")
    placed = {"memory_scope": "project", "scope_key": project, "project_id": project}
    await graph.entity_manager.create_direct(
        Entity(
            id="entry",
            entity_type=EntityType.DECISION,
            name="entry",
            content="before",
            metadata={"raw_memory_id": text, **placed},
        )
    )
    archive = await archive_of(graph)
    await replace_texts(org, {text: later})

    result = await restore_backup(archive, organization_id=org, **CLEAN)

    assert result.success, result.errors
    assert await marked(org, [text]) == ([] if project == "alpha" else ["before"])


@pytest.mark.parametrize("deleted", [False, True])
async def test_a_new_graph_leaves_a_text_back_whose_later_one_was_deleted(graph, edited, deleted):
    archive, first = edited
    org = graph.client.group_id
    if deleted:
        async with content_client.surreal_content_client() as content:
            await content.execute_query(
                "UPDATE raw_captures SET deleted_at = time::now() "
                "WHERE raw_content = 'entry-0 after';"
            )
    for table in ("entity", "source_states"):
        await graph.client.execute_query(f"DELETE {table} RETURN NONE;")

    result = await restore_backup(archive, organization_id=org, **OVERWRITE)

    assert result.success, result.errors
    assert result.entities_restored == archive.entity_count
    assert await marked(org, first) == (["entry-0 before"] if deleted else [])


async def test_texts_are_recalled_in_batches(graph, edited, monkeypatch):
    monkeypatch.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 2)
    archive, first = edited
    sent = record_requests(monkeypatch, graph.client)

    result = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)

    assert result.success, result.errors
    asked = [params["entries_0"] for query, params in sent if "raw_memory_id AS text" in query]
    # Before the restore and after it. The two projects have no text, so nobody asks for them.
    assert [len(batch) for batch in asked] == [2, 1, 2, 1]
    assert sorted(entry for batch in asked for entry in batch) == sorted(ENTRIES * 2)
    assert await marked(graph.client.group_id, first) == []


async def test_a_backup_without_texts_asks_for_none(graph, content_store, monkeypatch):
    archive = await archive_of(graph)
    sent = record_requests(monkeypatch, graph.client)
    asked = AsyncMock()
    for name in ("raw_memories_from_rows", "mark_texts_replaced"):
        monkeypatch.setattr(content_raw_persistence, name, asked)

    result = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)

    assert result.success, result.errors
    assert [query for query, _params in sent if "raw_memory_id AS text" in query] == []
    asked.assert_not_called()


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
