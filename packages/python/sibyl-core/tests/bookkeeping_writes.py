"""The real writes that move a stored row without editing it."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sibyl_core.backends.surreal.content_schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM as GRAPH_EMBEDDING_DIM
from sibyl_core.memory_pipeline.rehearsal import store_probe_receipt
from sibyl_core.memory_pipeline.structure import (
    PROBE_LAST_REPLAY_METADATA_KEY,
    PROBE_REHEARSAL_METADATA_KEY,
)
from sibyl_core.services.content_raw_persistence import mark_texts_replaced
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.usage import (
    MemoryUsageItemKind,
    MemoryUsageStamp,
    _stamp_graph_entities,
    _stamp_raw_captures,
)


def _stamp(kind: MemoryUsageItemKind, item_id: str) -> MemoryUsageStamp:
    now = datetime.now(UTC)
    return MemoryUsageStamp(kind, item_id, 3, 2, now, now, 1)


async def recall_entity(client: Any, entity_id: str) -> None:
    await _stamp_graph_entities(
        client,
        organization_id=client.group_id,
        stamps=[_stamp(MemoryUsageItemKind.GRAPH_ENTITY, entity_id)],
    )


async def project_activity(client: Any, entity_id: str) -> None:
    await EntityManager(client, group_id=client.group_id).write_bookkeeping(
        entity_id,
        {
            "total_tasks": 3,
            "completed_tasks": 1,
            "in_progress_tasks": 1,
            "last_activity_at": datetime.now(UTC).isoformat(),
        },
    )


async def probe_receipts(client: Any, entity_id: str) -> None:
    revision = (await EntityManager(client, group_id=client.group_id).get(entity_id)).revision
    for key in (PROBE_REHEARSAL_METADATA_KEY, PROBE_LAST_REPLAY_METADATA_KEY):
        assert await store_probe_receipt(
            client,
            entity_id,
            {"retrievable": 1},
            key=key,
            group_id=client.group_id,
            revision=revision,
        )


async def entity_vector(client: Any, entity_id: str) -> None:
    """What the embedding sweep and the backfill set, without their fences."""
    await client.execute_query(
        "UPDATE entity SET name_embedding=$vector, attributes.embedding_metadata=$stamp "
        "WHERE uuid=$uuid;",
        uuid=entity_id,
        vector=[0.5] * GRAPH_EMBEDDING_DIM,
        stamp={"model": "arrived"},
    )


async def facts_due(client: Any, entity_id: str) -> None:
    """What an entry carries from its new text until the queue has the job for its facts."""
    await client.execute_query(
        "UPDATE entity SET attributes.facts_due = 2 WHERE uuid=$uuid;", uuid=entity_id
    )


ENTITY_BOOKKEEPING_WRITES: list[Callable[[Any, str], Awaitable[None]]] = [
    recall_entity,
    project_activity,
    probe_receipts,
    entity_vector,
    facts_due,
]


async def recall_capture(client: Any, organization_id: str, capture_id: str) -> None:
    [stamp] = await _stamp_raw_captures(
        client,
        organization_id=organization_id,
        stamps=[_stamp(MemoryUsageItemKind.RAW_CAPTURE, capture_id)],
    )
    assert stamp.retrieval_count == 3


async def capture_vector(client: Any, organization_id: str, capture_id: str) -> None:
    await client.execute_query(
        "UPDATE raw_captures SET embedding=$vector, metadata.embedding_metadata=$stamp "
        "WHERE uuid=$uuid AND organization_id=$org;",
        uuid=capture_id,
        org=organization_id,
        vector=[0.5] * EMBEDDING_DIM,
        stamp={"model": "arrived"},
    )


async def another_text(_client: Any, organization_id: str, capture_id: str) -> None:
    """What the entry that was made from a capture leaves on it when it gets another one.

    The mark names a later text by the same author. The capture itself is one.
    """
    await mark_texts_replaced(
        organization_id, {capture_id: capture_id}, current=(), before=datetime.now(UTC)
    )


async def correction_due(client: Any, organization_id: str, capture_id: str) -> None:
    """What an upgrade puts on every corrected memory, and the minute job takes away."""
    await client.execute_query(
        "UPDATE raw_captures SET correction_due_at=$now WHERE uuid=$uuid AND organization_id=$org;",
        uuid=capture_id,
        org=organization_id,
        now=datetime.now(UTC),
    )


CAPTURE_BOOKKEEPING_WRITES: list[Callable[[Any, str, str], Awaitable[None]]] = [
    recall_capture,
    capture_vector,
    another_text,
    correction_due,
]
