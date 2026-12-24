"""A new row keeps the fields its writer gave it, and refuses ones it cannot read.

These run the real `add()` against embedded Surreal and read the row back,
because the defaults that used to win only showed once the row was stored.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

import sibyl_core.tools.add as add_module
from sibyl_core.errors import ValidationError
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph import (
    EntityManager,
    GraphRuntime,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.tools.add import add

GROUP = "given-fields-org"
PROJECT = "project_storefront"


@pytest.fixture
async def runtime(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[GraphRuntime]:
    client = SurrealGraphClient(group_id=GROUP, url="memory://")
    await client.connect()
    try:
        await prepare_graph_schema(client)
        graph = GraphRuntime(
            client=client,
            entity_manager=EntityManager(client, group_id=GROUP),
            relationship_manager=RelationshipManager(client, group_id=GROUP),
        )

        async def runtime_factory(_group_id: str, **_kwargs: Any) -> GraphRuntime:
            return graph

        async def no_auto_links(**_kwargs: Any) -> list[tuple[str, float]]:
            return []

        monkeypatch.setattr(add_module, "get_graph_runtime", runtime_factory)
        monkeypatch.setattr(add_module, "_auto_discover_links", no_auto_links)
        yield graph
    finally:
        await client.close()


async def _add(entity_type: str, *, metadata: dict[str, Any] | None = None, **fields: Any) -> Any:
    result = await add(
        "Open the pool once",
        "One pool per request ran us out of connections.",
        entity_type=entity_type,
        metadata={"organization_id": GROUP, **(metadata or {})},
        project=None if entity_type == "project" else PROJECT,
        principal_id="user-alice",
        sync=True,
        generate_embeddings=False,
        check_conflicts=False,
        **fields,
    )
    assert result.success, result.message
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_type", ["decision", "pattern", "procedure", "project", "task"])
async def test_a_row_keeps_both_its_description_and_its_content(
    runtime: GraphRuntime, entity_type: str
) -> None:
    created = await _add(entity_type, description="How the pool is opened")

    row = await runtime.entity_manager.get(created.id)

    assert row.description == "How the pool is opened"
    assert row.content == "One pool per request ran us out of connections."


@pytest.mark.asyncio
async def test_a_project_keeps_the_tech_stack_in_its_metadata(runtime: GraphRuntime) -> None:
    created = await _add(
        "project", languages=["python"], metadata={"tech_stack": ["fastapi", "surrealdb"]}
    )

    row = await runtime.entity_manager.get(created.id)

    assert row.metadata["tech_stack"] == ["fastapi", "surrealdb"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_type", "status", "priority"),
    [("task", "doing", "high"), ("epic", "in_progress", "low"), ("project", "on_hold", None)],
)
async def test_a_work_item_starts_in_the_status_it_was_given(
    runtime: GraphRuntime, entity_type: str, status: str, priority: str | None
) -> None:
    created = await _add(
        entity_type,
        metadata={"status": status, "complexity": "simple"}
        | ({"priority": priority} if priority else {}),
    )

    row = await runtime.entity_manager.get(created.id)

    assert row.metadata["status"] == status
    assert row.metadata["complexity"] == "simple"
    assert row.metadata.get("priority") == priority


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_type", "fields", "field", "named"),
    [
        ("decison", {}, "entity_type", "decision"),
        ("task", {"metadata": {"status": "bogus"}}, "status", "doing"),
        ("epic", {"metadata": {"status": "bogus"}}, "status", "in_progress"),
        ("project", {"metadata": {"status": "bogus"}}, "status", "on_hold"),
        ("task", {"priority": "urgent"}, "priority", "critical"),
        ("epic", {"priority": "urgent"}, "priority", "critical"),
        ("task", {"metadata": {"complexity": "huge"}}, "complexity", "complex"),
        ("task", {"due_date": "next friday"}, "due_date", "ISO date"),
        ("epic", {"due_date": "next friday"}, "due_date", "ISO date"),
    ],
)
async def test_a_value_add_cannot_read_stores_nothing(
    runtime: GraphRuntime, entity_type: str, fields: dict[str, Any], field: str, named: str
) -> None:
    with pytest.raises(ValidationError, match=named) as refused:
        await _add(entity_type, **fields)

    assert refused.value.details == {"field": field}
    for stored_type in (EntityType.EPISODE, EntityType.TASK, EntityType.EPIC, EntityType.PROJECT):
        assert await runtime.entity_manager.list_by_type(stored_type) == []
