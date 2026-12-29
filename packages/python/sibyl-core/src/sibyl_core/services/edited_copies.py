"""Open the shared copies whose proof is from before an edit, and draw again what
is due since an edit.

Up to 1.10.0 an edit leaves a copy's proof on the words from before, see
`proof_moves`. What such a copy was published with can be made again: its kind
and its title are part of its identity, and so is a hash of its text, which the
memory that was shared still has. If the proof holds for those and the readers
that the copy has now, then only its words were changed.
Any other copy stays closed. That holds for one whose readers were changed, too,
because nothing says whether somebody moved it or something else went wrong. Words
that somebody changed directly in the database are taken for an edit.

The scheduled lifecycle repair does this. An edit doesn't close a copy any more, so
one complete look at a graph is enough, and the graph's version record says that it
was taken.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from typing import Any

import structlog

from sibyl_core.memory_pipeline.observations import SourceKind
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.projection.repair import LifecycleRepairResult
from sibyl_core.services.bookkeeping import FACTS_DUE
from sibyl_core.services.content_raw_persistence import get_raw_memory
from sibyl_core.services.graph_common import execute_graph_transaction, normalize_graph_records
from sibyl_core.services.graph_derivations import graph_association_current, graph_target_digest
from sibyl_core.services.graph_entity_store import entity_as_updated
from sibyl_core.services.graph_records import entity_from_surreal_row, observed_row, still_as_read
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.memory_identity import IDENTITY_KEY
from sibyl_core.services.proof_moves import MOVE_PROOF
from sibyl_core.services.revised_entries import redraw_copy

log = structlog.get_logger()

_PAGE = 128
_SHARED_COPIES = """
SELECT * OMIT embedding, name_embedding
FROM entity WITH INDEX idx_entity_reflection_candidate_uuid
WHERE group_id = $group_id AND uuid > $cursor AND derivation_required = true
    AND attributes.reflection_identity.purpose IN ['candidate', 'source']
ORDER BY uuid LIMIT $limit;
"""
# What `redraw_copy` has to do now. A copy that waits doesn't keep the others waiting.
DUE_COPIES_STATEMENT = _SHARED_COPIES.replace(
    "ORDER BY",
    f"AND attributes.{FACTS_DUE} != NONE AND (attributes.{FACTS_DUE}.after ?? 0) < time::unix()\n"
    "ORDER BY",
)
LOOKED_AT_STATEMENT = "SELECT VALUE edited_copies_opened FROM schema_version:graph;"
_NOTE_THE_LOOK = (
    "DEFINE FIELD IF NOT EXISTS edited_copies_opened ON schema_version TYPE option<bool>;",
    "UPDATE schema_version:graph SET edited_copies_opened = true RETURN NONE;",
)
_REOPEN = f"""
BEGIN TRANSACTION;
LET $due = (SELECT VALUE id FROM memory_derivations WHERE organization_id = $group_id
    AND target_kind = 'graph_entity' AND target_id = $uuid AND body_sha256 = $proof.before);
LET $updated = (SELECT uuid FROM entity WHERE group_id = $group_id AND uuid = $uuid
    AND array::len($due) > 0 AND {still_as_read("$proof.row")});
{MOVE_PROOF}
SELECT uuid FROM entity WHERE group_id = $group_id AND uuid = $uuid AND array::len($updated) > 0;
COMMIT TRANSACTION;
"""


async def reopen_edited_copies(runtime: GraphRuntime) -> LifecycleRepairResult:
    """Open every copy of an organization that only an edit closed, and draw what is due.

    Two servers can do this at once. Each copy is opened by one of them.
    """
    looked = await runtime.client.execute_query(LOOKED_AT_STATEMENT) == [True]
    result = LifecycleRepairResult() if looked else await _look_at_copies(runtime)
    due = normalize_graph_records(
        await runtime.client.execute_query(
            DUE_COPIES_STATEMENT, group_id=runtime.client.group_id, cursor="", limit=_PAGE
        )
    )
    drawn = [await redraw_copy(runtime, entity_from_surreal_row(row)) for row in due]
    return replace(result, pending=drawn.count(False))


async def _look_at_copies(runtime: GraphRuntime) -> LifecycleRepairResult:
    checked = opened = failed = 0
    cursor = ""
    while rows := normalize_graph_records(
        await runtime.client.execute_query(
            _SHARED_COPIES, group_id=runtime.client.group_id, cursor=cursor, limit=_PAGE
        )
    ):
        cursor = str(rows[-1]["uuid"])
        checked += len(rows)
        for row in rows:
            entity_id = str(row["uuid"])
            try:
                opened += await _reopen(runtime, row)
            except Exception as exc:
                failed += 1
                log.warning(
                    "edited_copy_not_reopened", entity_id=entity_id, error_type=type(exc).__name__
                )
    if not failed:
        for statement in _NOTE_THE_LOOK:
            await runtime.client.execute_query(statement)
    if opened:
        log.info("edited_copies_open_again", group_id=runtime.client.group_id, copies=opened)
    return LifecycleRepairResult(checked=checked, recovered=opened, failed=failed)


async def _reopen(runtime: GraphRuntime, row: Mapping[str, Any]) -> bool:
    stored = entity_from_surreal_row(row)
    organization_id = runtime.client.group_id
    associations = normalize_graph_records(
        await runtime.client.execute_query(
            "SELECT * FROM memory_derivations WHERE organization_id = $group_id "
            "AND target_kind = 'graph_entity' AND target_id = $uuid;",
            group_id=organization_id,
            uuid=stored.id,
        )
    )
    after = graph_target_digest(stored)
    if len(associations) != 1 or associations[0].get("body_sha256") == after:
        return False
    published = await _as_published(stored, associations[0])
    if published is None or not await graph_association_current(published, associations[0]):
        return False
    moved = await execute_graph_transaction(
        runtime.client,
        _REOPEN,
        group_id=organization_id,
        uuid=stored.id,
        proof={
            "row": observed_row(stored),
            "before": graph_target_digest(published),
            "after": after,
        },
    )
    if not moved:
        # So this look doesn't count, and the next one decides about the copy again.
        raise RuntimeError("the copy or its proof was changed in between")
    return True


async def _as_published(stored: Entity, association: Mapping[str, Any]) -> Entity | None:
    """A copy with the words that it was published with, and the readers that it has now."""
    identity = stored.metadata.get(IDENTITY_KEY)
    if not isinstance(identity, Mapping):
        return None
    texts = [stored.content]
    for observation in association.get("observations") or ():
        source = observation.get("source") or {}
        if source.get("kind") == SourceKind.RAW_CAPTURE.value:
            memory = await get_raw_memory(
                organization_id=str(association["organization_id"]), memory_id=str(source["id"])
            )
            texts += [memory.raw_content] if memory is not None else []
    for text in texts:
        if hashlib.sha256(text.encode()).hexdigest() == identity.get("content_sha256"):
            # An identity that somebody wrote over says nothing, and never will.
            with suppress(LookupError, TypeError, ValueError):
                words = {
                    "name": identity["title"],
                    "description": text[:500].strip(),
                    "content": text,
                }
                published = entity_as_updated(stored, words)
                return published.model_copy(update={"entity_type": EntityType(identity["kind"])})
    return None


__all__ = ["DUE_COPIES_STATEMENT", "LOOKED_AT_STATEMENT", "reopen_edited_copies"]
