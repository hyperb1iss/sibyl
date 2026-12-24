"""A graph view renders current source state after relationship discovery."""

from functools import partial

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_view_availability
from sibyl_core.services.graph_visibility import graph_row_read_allowed
from sibyl_core.services.memory_correction import apply_memory_correction
from tests.test_capture_corrections import captured_note
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime


async def test_view_rechecks_source_after_relationship_validation(
    runtime, content_store, monkeypatch
):
    memory, parent = await captured_note(runtime, monkeypatch)
    ordinary = Entity(
        id="snapshot-ordinary",
        name="Resource",
        entity_type=EntityType.NOTE,
        created_by="user_a",
    )
    await runtime.entity_manager.create_direct(ordinary, generate_embedding=False)
    visible = partial(
        graph_row_read_allowed,
        principal_id="user_a",
        accessible_projects=set(),
        allowed_memory_scope_keys=None,
    )
    view = partial(
        graph_view_availability.available_graph_view,
        runtime.client.group_id,
        [parent.id, ordinary.id],
        {},
        runtime=runtime,
        source_visible=visible,
    )
    baseline, _ = await view()
    assert set(baseline) == {parent.id, ordinary.id}
    validate = graph_view_availability.available_graph_relationships
    applied = False

    async def retire_during_relationship_validation(*args, **kwargs):
        nonlocal applied
        correction = await apply_memory_correction(
            organization_id=runtime.client.group_id,
            source_id=memory.id,
            principal_id="user_a",
            action="delete",
        )
        assert correction.applied and correction.propagation_complete
        applied = True
        return await validate(*args, **kwargs)

    monkeypatch.setattr(
        graph_view_availability,
        "available_graph_relationships",
        retire_during_relationship_validation,
    )
    current, edges = await view()
    assert applied
    assert set(current) == {ordinary.id}
    assert edges == {}
