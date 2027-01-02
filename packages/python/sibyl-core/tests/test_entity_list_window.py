"""Entity list windows push archived and private-scope exclusions into SurrealQL."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph import SurrealGraphClient
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_runtime import prepare_graph_schema

GROUP_ID = "org-list"


class _RecordingClient:
    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def execute_query(self, query: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((query, params))
        return []


def _manager() -> tuple[EntityManager, _RecordingClient]:
    client = _RecordingClient()
    return EntityManager(client, group_id=GROUP_ID), client  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_list_all_window_is_one_statement_with_the_readers_private_rule() -> None:
    manager, client = _manager()

    rows = await manager.list_all(
        limit=21,
        offset=40,
        include_archived=False,
        include_content=False,
        exact_window=True,
        private_memory_owner="user-1",
    )

    assert rows == []
    assert len(client.queries) == 1
    query, params = client.queries[0]
    assert "LIMIT $limit START $offset" in query
    assert params["limit"] == 21
    assert params["offset"] == 40
    assert params["private_memory_owner"] == "user-1"
    assert "string::lowercase(<string>(status ?? attributes.status ?? '')) != 'archived'" in query
    assert "(attributes.memory_scope ?? memory_scope) = 'private'" in query
    assert "(attributes.principal_id ?: attributes.scope_key) != $private_memory_owner" in query
    assert "OMIT content" in query


@pytest.mark.asyncio
async def test_list_by_type_window_can_drop_every_private_row() -> None:
    manager, client = _manager()

    await manager.list_by_type(
        EntityType.NOTE,
        limit=21,
        offset=0,
        include_archived=False,
        exact_window=True,
        exclude_private_memory=True,
    )

    assert len(client.queries) == 1
    query, params = client.queries[0]
    assert "(attributes.memory_scope ?? memory_scope) != 'private'" in query
    assert "private_memory_owner" not in params
    assert "(status IS NONE OR status = '' OR status != 'archived')" in query
    assert params["entity_type"] == "note"


@pytest.mark.asyncio
async def test_list_all_without_scope_kwargs_keeps_the_plain_statement() -> None:
    manager, client = _manager()

    await manager.list_all(limit=5, offset=0, include_archived=True, exact_window=True)

    query, params = client.queries[0]
    assert "memory_scope" not in query
    assert "archived" not in query
    assert params == {"group_id": GROUP_ID, "limit": 5, "offset": 0}


@pytest.mark.asyncio
async def test_a_window_without_some_kinds_is_full_of_the_others() -> None:
    client = SurrealGraphClient(group_id=GROUP_ID, url="memory://")
    try:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=GROUP_ID)
        kinds = [EntityType.DECISION, EntityType.NOTE, EntityType.TASK, EntityType.PROJECT]
        for minute, kind in enumerate(kinds):
            saved = datetime(2027, 1, 1, 0, minute, tzinfo=UTC)
            entity = Entity(
                id=kind.value, name=kind.value, entity_type=kind, created_at=saved, updated_at=saved
            )
            await manager.create_direct(entity, generate_embedding=False)

        for archived in (True, False):
            found = await manager.list_all(
                limit=2,
                include_archived=archived,
                exact_window=not archived,
                exclude_types=[EntityType.TASK, EntityType.PROJECT],
            )
            assert [entity.id for entity in found] == ["note", "decision"]
    finally:
        await client.close()
