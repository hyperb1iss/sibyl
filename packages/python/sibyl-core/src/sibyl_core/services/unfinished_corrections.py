"""Finish the corrections that were interrupted after their memory was saved.

A correction saves the memory, and then takes the change to every row that was
made from it. The save marks the memory (schema_correction_due), and the mark
goes once every row has the change. The minute job does the second part again
for each memory that is still marked. Doing it twice changes nothing, so it can
run beside the correction itself. Each run takes away only the mark that it
started from, because a later correction sets its own.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

import structlog

from sibyl_core.backends.surreal.schema_correction_due import CORRECTION_DUE_INDEX
from sibyl_core.projection.repair import LifecycleRepairResult
from sibyl_core.services import content_client
from sibyl_core.services.bookkeeping import CORRECTION_DUE_AT
from sibyl_core.services.content_models import RawMemory, raw_memory_from_record
from sibyl_core.services.graph_cache_invalidation import invalidate_graph_caches
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.memory_lineage import entry_ids_of_memory, propagate_source_correction
from sibyl_core.services.memory_policy import _metadata_dict_values

log = structlog.get_logger()

# One takes about twenty short queries, so a pass over these ends well within the minute.
CORRECTIONS_PER_PASS = 200
_NEXT_TRY = timedelta(minutes=10)
_MARKED = (
    f"FROM raw_captures WITH INDEX {CORRECTION_DUE_INDEX} "
    f"WHERE {CORRECTION_DUE_AT} > d'1970-01-01T00:00:00Z' AND {CORRECTION_DUE_AT} <= time::now()"
)
MARKED_ORGANIZATIONS_STATEMENT = f"SELECT organization_id {_MARKED} GROUP BY organization_id;"
_MARKED_CAPTURES_STATEMENT = (
    f"SELECT * OMIT embedding {_MARKED} AND organization_id = $organization_id "
    f"ORDER BY {CORRECTION_DUE_AT} LIMIT $limit;"
)


async def mark_again(organization_id: str, memory_id: str) -> None:
    """Have the last correction of a memory, if there is one, taken to its rows once more."""
    async with content_client.surreal_content_client() as client:
        await content_client.select_many(
            client,
            "UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $uuid) "
            f"SET {CORRECTION_DUE_AT} = $now WHERE organization_id = $org "
            "AND metadata.correction_history[0] != NONE RETURN NONE;",
            uuid=memory_id,
            org=organization_id,
            now=datetime.now(UTC),
        )


async def settle_mark(
    organization_id: str, memory_id: str, due_at: datetime, *, again_at: datetime | None = None
) -> None:
    """Take a memory's mark away, or move it to a later time, if it is still this one."""
    try:
        async with content_client.surreal_content_client() as client:
            await content_client.select_many(
                client,
                "UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $uuid) "
                f"SET {CORRECTION_DUE_AT} = $again_at ?? NONE WHERE organization_id = $org "
                f"AND {CORRECTION_DUE_AT} = $due_at RETURN NONE;",
                uuid=memory_id,
                org=organization_id,
                due_at=due_at,
                again_at=again_at,
            )
    except Exception as exc:
        # The mark stays as it is, so the next pass looks at this memory again.
        log.warning(
            "correction_mark_not_settled", source_id=memory_id, error_type=type(exc).__name__
        )


async def _reach_every_row(runtime: GraphRuntime | None, memory: RawMemory) -> bool:
    entries: list[str] = []
    if runtime is not None:
        entries = await entry_ids_of_memory(
            runtime, organization_id=memory.organization_id, raw_memory_id=memory.id
        )
    correction = _metadata_dict_values(memory.metadata, "correction_history")[-1]
    reached = await propagate_source_correction(
        runtime,
        memory=memory,
        principal_id=str(correction.get("created_by_user_id") or memory.principal_id),
        accessible_projects=None,
        projected_entity_ids=entries,
    )
    return reached.complete


async def finish_corrections(
    organization_id: str, runtime: GraphRuntime | None = None
) -> LifecycleRepairResult:
    """Take the marked corrections to every row, those first that waited longest.

    Without a graph the drafts get the change, which are in the same store as
    the memories, and the marks stay. One that fails makes room for the others.
    """
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            _MARKED_CAPTURES_STATEMENT,
            organization_id=organization_id,
            limit=CORRECTIONS_PER_PASS,
        )
    finished = 0
    for row in rows:
        memory_id, due_at = str(row["uuid"]), cast("datetime", row[CORRECTION_DUE_AT])
        try:
            done = await _reach_every_row(runtime, raw_memory_from_record(row))
            error = None if done or runtime is None else "Incomplete"
        except Exception as exc:
            done, error = False, type(exc).__name__
        if done:
            finished += 1
            await settle_mark(organization_id, memory_id, due_at)
        elif error:
            log.warning("correction_not_finished", source_id=memory_id, error_type=error)
            again_at = datetime.now(UTC) + _NEXT_TRY
            await settle_mark(organization_id, memory_id, due_at, again_at=again_at)
    if rows:
        # What a graph reader may show depends on the captures as well.
        invalidate_graph_caches(organization_id)
    return LifecycleRepairResult(
        checked=len(rows), recovered=finished, pending=len(rows) - finished
    )
