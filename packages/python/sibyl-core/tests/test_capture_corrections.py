"""Operator corrections cover the same capture projections readers use."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import (
    Entity,
    EntityType,
    Relationship,
    RelationshipType,
)
from sibyl_core.services.graph_read_availability import available_graph_entities
from sibyl_core.services.memory_correction import (
    apply_memory_correction,
    preview_memory_correction,
)
from sibyl_core.services.surreal_content import (
    get_raw_memory,
    raw_memory_recallable,
    remember_raw_memory,
    save_raw_memory,
)
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime


async def captured_note(runtime, monkeypatch, *, older_metadata=None):
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(return_value=runtime),
    )
    memory = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="user_a",
        source_id="capture-source",
        raw_content="The deployment requires the violet approval.",
        embedding_provider=None,
    )
    if older_metadata:
        # As a memory from an earlier version can hold it. No write takes these keys.
        memory = await save_raw_memory(
            replace(memory, metadata={**memory.metadata, **older_metadata}),
            embedding_provider=None,
        )
    note = Entity(
        id="capture-note",
        name="Deployment approval",
        content=memory.raw_content,
        entity_type=EntityType.NOTE,
        metadata={
            "raw_memory_id": memory.id,
            "raw_source_id": memory.source_id,
            "memory_scope": "private",
            "principal_id": "user_a",
        },
    )
    await runtime.entity_manager.create_direct(note, generate_embedding=False)
    return memory, note


@pytest.mark.parametrize("action", ["delete", "hide", "wrong"])
async def test_capture_correction_preview_finds_direct_note(
    runtime, content_store, monkeypatch, action
):
    memory, note = await captured_note(runtime, monkeypatch)
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action=action,
    )
    assert preview.allowed
    assert note.id in preview.affected_derived_ids


@pytest.mark.parametrize("action", ["delete", "hide", "wrong"])
async def test_capture_correction_removes_direct_note_from_public_reads(
    runtime, content_store, monkeypatch, action
):
    memory, note = await captured_note(runtime, monkeypatch)
    assert note.id in await available_graph_entities(
        runtime.client.group_id, [note.id], runtime=runtime
    )
    result = await apply_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action=action,
        reason="Withdraw this capture.",
    )
    assert result.applied and result.propagation_complete
    assert note.id not in await available_graph_entities(
        runtime.client.group_id, [note.id], runtime=runtime
    )


async def test_capture_preview_traverses_transitive_projection_without_writes(
    runtime, content_store, monkeypatch
):
    memory, note = await captured_note(runtime, monkeypatch)
    child = Entity(
        id="child-span",
        name="Child",
        entity_type=EntityType.NOTE,
        metadata={
            "projection_kind": "span",
            "parent_entity_id": note.id,
            "memory_scope": "private",
            "principal_id": "user_a",
        },
    )
    grandchild = Entity(
        id="grandchild-fact",
        name="Fact",
        entity_type=EntityType.NOTE,
        metadata={
            "projection_kind": "fact",
            "source_entity_id": child.id,
            "memory_scope": "private",
            "principal_id": "user_a",
        },
    )
    private = Entity(
        id="private-child",
        name="Foreign child",
        entity_type=EntityType.NOTE,
        metadata={
            "projection_kind": "span",
            "parent_entity_id": note.id,
            "memory_scope": "private",
            "principal_id": "other-user",
        },
    )
    for entity in (child, grandchild, private):
        await runtime.entity_manager.create_direct(entity, generate_embedding=False)
    original = await runtime.entity_manager.get_many([note.id, child.id, grandchild.id, private.id])
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action="delete",
    )
    assert set(preview.affected_derived_ids) == {note.id, child.id, grandchild.id}
    assert preview.metadata["derived_lookup_complete"] is True
    current = await runtime.entity_manager.get_many([note.id, child.id, grandchild.id, private.id])
    assert [row.model_dump() for row in current] == [row.model_dump() for row in original]


async def test_preview_lookup_failure_reports_incomplete_impact(
    runtime, content_store, monkeypatch
):
    memory, _note = await captured_note(runtime, monkeypatch)
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(side_effect=RuntimeError("graph unavailable")),
    )
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action="delete",
    )
    assert preview.allowed
    assert preview.affected_derived_ids == []
    assert preview.metadata["derived_lookup_complete"] is False


async def test_preview_includes_readable_raw_descendants(runtime, content_store, monkeypatch):
    memory, _note = await captured_note(runtime, monkeypatch)
    child = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="user_a",
        source_id="derived-capture",
        raw_content="Derived text",
        metadata={"raw_source_ids": [memory.id]},
        embedding_provider=None,
    )
    foreign = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="foreign-user",
        source_id="private-derived-capture",
        raw_content="Foreign text",
        metadata={"raw_source_ids": [memory.id]},
        embedding_provider=None,
    )
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action="delete",
    )
    assert set(preview.affected_source_ids) == {memory.id, child.id}
    assert foreign.id not in preview.affected_source_ids
    assert preview.metadata["derived_lookup_complete"] is True


async def test_preview_reports_failed_descendant_row_load(runtime, content_store, monkeypatch):
    memory, note = await captured_note(runtime, monkeypatch)
    original_get = runtime.entity_manager.get

    async def unreadable_row(entity_id):
        if entity_id == note.id:
            raise RuntimeError("row read failed")
        return await original_get(entity_id)

    monkeypatch.setattr(runtime.entity_manager, "get", unreadable_row)
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action="delete",
    )
    assert preview.affected_derived_ids == []
    assert preview.metadata["derived_lookup_complete"] is False


async def test_preview_discloses_readable_refusal_without_traversing_claimed_lineage(
    runtime, content_store, monkeypatch
):
    memory, note = await captured_note(
        runtime, monkeypatch, older_metadata={"derived_ids": ["readonly-target"]}
    )
    target = Entity(
        id="readonly-target",
        name="Read-only target",
        entity_type=EntityType.NOTE,
        metadata={"memory_scope": "project", "scope_key": "project_b", "project_id": "project_b"},
    )
    child = Entity(
        id="unrelated-child",
        name="Unrelated descendant",
        entity_type=EntityType.NOTE,
        metadata={
            "projection_kind": "fact",
            "source_entity_id": target.id,
            "memory_scope": "project",
            "scope_key": "project_b",
            "project_id": "project_b",
        },
    )
    for entity in (target, child):
        await runtime.entity_manager.create_direct(entity, generate_embedding=False)
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        accessible_projects=["project_b"],
        writable_projects=[],
        action="delete",
    )
    assert set(preview.affected_derived_ids) == {note.id, target.id}
    assert child.id not in preview.affected_derived_ids


async def test_preview_retains_readable_declared_ids_when_provenance_lookup_fails(
    runtime, content_store, monkeypatch
):
    memory, note = await captured_note(
        runtime, monkeypatch, older_metadata={"derived_ids": ["capture-note", "foreign-note"]}
    )
    foreign = Entity(
        id="foreign-note",
        name="Foreign note",
        entity_type=EntityType.NOTE,
        metadata={"memory_scope": "private", "principal_id": "other-user"},
    )
    await runtime.entity_manager.create_direct(foreign, generate_embedding=False)
    original = await runtime.entity_manager.get(note.id)
    original_query = runtime.client.execute_query

    async def failing_provenance(query, **params):
        if "attributes.raw_memory_id" in query:
            raise RuntimeError("provenance unavailable")
        return await original_query(query, **params)

    monkeypatch.setattr(runtime.client, "execute_query", failing_provenance)
    preview = await preview_memory_correction(
        organization_id=runtime.client.group_id,
        source_id=memory.id,
        principal_id="user_a",
        action="delete",
    )
    assert preview.affected_derived_ids == [note.id]
    assert preview.metadata["derived_lookup_complete"] is False
    assert (await runtime.entity_manager.get(note.id)).model_dump() == original.model_dump()


@pytest.mark.parametrize(
    "before", [(), ("revise",), ("hide", "restore"), ("revise", "hide", "restore")]
)
async def test_a_restore_with_nothing_hidden_changes_nothing(
    runtime, content_store, monkeypatch, before
):
    memory, note = await captured_note(runtime, monkeypatch)
    call = {
        "organization_id": runtime.client.group_id,
        "source_id": memory.id,
        "principal_id": "user_a",
    }
    for action in before:
        text = {"revised_content": "The deployment requires both."} if action == "revise" else {}
        assert (await apply_memory_correction(**call, action=action, **text)).applied
    stored = await get_raw_memory(organization_id=runtime.client.group_id, memory_id=memory.id)
    entry = await runtime.entity_manager.get(note.id)

    preview = await preview_memory_correction(**call, action="restore")
    result = await apply_memory_correction(**call, action="restore")

    assert (preview.allowed, preview.reason) == (False, "nothing_to_restore")
    assert (result.applied, result.preview.reason) == (False, "nothing_to_restore")
    assert stored == await get_raw_memory(
        organization_id=runtime.client.group_id, memory_id=memory.id
    )
    assert entry == await runtime.entity_manager.get(note.id)


async def test_a_restore_is_offered_while_an_entry_cannot_be_read(
    runtime, content_store, monkeypatch
):
    memory, note = await captured_note(runtime, monkeypatch)
    asked = {
        "organization_id": runtime.client.group_id,
        "source_id": memory.id,
        "principal_id": "user_a",
    }
    for action in ("hide", "restore"):
        assert (await apply_memory_correction(**asked, action=action)).applied
    get, failed = runtime.entity_manager.get, []

    async def fails_once(entity_id):
        if failed:
            return await get(entity_id)
        failed.append(entity_id)
        raise OSError("not now")

    with monkeypatch.context() as broken:
        broken.setattr(runtime.entity_manager, "get", fails_once)
        unread = await preview_memory_correction(**asked, action="restore")

    assert failed == [note.id]
    assert (unread.allowed, unread.metadata["derived_lookup_complete"]) == (True, False)
    read = await preview_memory_correction(**asked, action="restore")
    assert read.reason == "nothing_to_restore"


async def test_a_memory_takes_no_results_from_its_metadata(content_store):
    memory = await remember_raw_memory(
        organization_id="org",
        principal_id="user_a",
        source_id="somebody-says-so",
        raw_content="The deployment requires the violet approval.",
        metadata={
            "derived_ids": ["an entry"],
            "promoted_entity_id": "an entry",
            "promoted_ids": ["an entry"],
            "relationship_ids": ["a link"],
            "kept": "yes",
        },
        embedding_provider=None,
    )
    stored = await get_raw_memory(organization_id="org", memory_id=memory.id)

    assert stored.metadata["kept"] == "yes"
    assert "an entry" not in str(stored.metadata)
    assert "a link" not in str(stored.metadata)


@pytest.mark.parametrize("left", ["entry", "link", "memory"])
async def test_a_second_restore_brings_back_what_the_first_one_missed(
    runtime, content_store, monkeypatch, left
):
    memory, note = await captured_note(runtime, monkeypatch)
    call = {
        "organization_id": runtime.client.group_id,
        "source_id": memory.id,
        "principal_id": "user_a",
    }
    made_from_it = await remember_raw_memory(
        organization_id=runtime.client.group_id,
        principal_id="user_a",
        source_id="derived-capture",
        raw_content="Violet means yes.",
        metadata={"raw_source_ids": [memory.id]},
        embedding_provider=None,
    )
    assert (await apply_memory_correction(**call, action="hide")).applied
    execute = runtime.client.execute_query

    async def fails_to_delete(query, **values):
        if query.strip().startswith("DELETE"):
            raise RuntimeError("not now")
        return await execute(query, **values)

    if left == "link":
        # An older version of the server made one of these for each replacement.
        await runtime.entity_manager.create_direct(
            Entity(id="newer", name="Newer", entity_type=EntityType.NOTE),
            generate_embedding=False,
        )
        await runtime.relationship_manager.create(
            Relationship(
                id="old-link",
                source_id="newer",
                target_id=note.id,
                relationship_type=RelationshipType.SUPERSEDES,
                metadata={
                    "native_write_path": "memory_correction",
                    "correction_root_id": memory.id,
                },
            )
        )
    with monkeypatch.context() as broken:
        if left == "link":
            broken.setattr(runtime.client, "execute_query", fails_to_delete)
        elif left == "memory":
            broken.setattr(
                "sibyl_core.services.memory_lineage.save_raw_memory",
                AsyncMock(side_effect=RuntimeError("not now")),
            )
        else:
            broken.setattr(
                runtime.entity_manager, "update", AsyncMock(side_effect=RuntimeError("not now"))
            )
        first = await apply_memory_correction(**call, action="restore")
    assert first.applied and first.partially_applied
    assert first.summary.endswith("entries made from it may still be hidden")

    second = await apply_memory_correction(**call, action="restore")

    assert second.applied and not second.partially_applied
    assert graph_metadata_recallable((await runtime.entity_manager.get(note.id)).metadata)
    current = await get_raw_memory(
        organization_id=runtime.client.group_id, memory_id=made_from_it.id
    )
    assert current is not None
    assert raw_memory_recallable(current)
    third = await apply_memory_correction(**call, action="restore")
    assert third.preview.reason == "nothing_to_restore"
