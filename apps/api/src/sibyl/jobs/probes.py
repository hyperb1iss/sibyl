"""Re-ask probe-carrying memories whether they can still be found.

A write-time rehearsal answers for the graph as it stood at that moment. The
graph keeps moving: new memories crowd the ranking, and an embedding backfill
can change what a query matches. A memory that was retrievable on Tuesday can be
unreachable by Friday without anything having been written to it. A memory
somebody retired is hidden on purpose, so it is not asked.

So the probes run again on a schedule and the verdict lands on the row as
``probe_last_replay``. The summary log is metric-shaped on purpose: probes_total
and probes_retrievable per org make "percent of probe-carrying memories that can
still find themselves" a query over logs rather than a study.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import structlog

from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.memory_pipeline.rehearsal import rehearse_memory_probes
from sibyl_core.memory_pipeline.structure import probes_from_metadata

log = structlog.get_logger()

# One replay is a search per probe, so the cap is what bounds the job. Runs take
# turns: a memory never asked comes first, then the one asked longest ago.
DEFAULT_MAX_MEMORIES_PER_RUN = 200

# Three column names here are easy to get wrong. The model's ``metadata`` is
# stored in the ``attributes`` column. The logical id an entity is addressed by
# is ``uuid``; the ``id`` column holds a Surreal record id that search results do
# not speak. And the ordering fields have to appear in a non-star projection for
# 3.x to accept them.
_CANDIDATE_QUERY = """
SELECT uuid, attributes, created_at,
    attributes.probe_last_replay.checked_at AS checked_at
FROM entity
WHERE attributes.memory_probes != NONE
ORDER BY checked_at ASC, created_at DESC
LIMIT $limit;
"""

# One query for the whole batch rather than one per parent: a passage counts as
# finding its memory, so the targets have to be known before any probe runs.
_PASSAGE_QUERY = """
SELECT uuid, attributes.parent_entity_id AS parent_entity_id FROM entity
WHERE attributes.parent_entity_id IN $parents;
"""

# Only the receipt is written. A replay describes a memory and is not an edit of
# it, so the revision, the timestamps and whatever changed since the row was
# read all stay as they are.
_RECEIPT_QUERY = """
UPDATE (SELECT VALUE id FROM entity WHERE uuid = $uuid)
SET attributes.probe_last_replay = $receipt
RETURN uuid;
"""


async def _get_graph_runtime(group_id: str) -> Any:
    from sibyl_core.services.graph import get_surreal_graph_runtime

    return await get_surreal_graph_runtime(group_id)


async def _list_organization_ids() -> list[str]:
    from sibyl.persistence.organization_runtime import list_org_ids

    return await list_org_ids()


async def replay_memory_probes(
    ctx: dict[str, Any],  # noqa: ARG001
    group_id: str,
    max_memories: int = DEFAULT_MAX_MEMORIES_PER_RUN,
) -> dict[str, Any]:
    """Re-run every probe on the memories in one org that have waited longest.

    Args:
        ctx: arq context
        group_id: Organization ID whose memories are replayed
        max_memories: Safety cap on memories replayed per execution

    Returns:
        Counters for the run, including how many probes still find their memory.
    """
    from sibyl_core.services.graph import normalize_records

    started_at = time.perf_counter()
    log.info("probe_replay_started", group_id=group_id)

    runtime = await _get_graph_runtime(group_id)
    client = runtime.client

    rows = normalize_records(
        await client.execute_query(
            _CANDIDATE_QUERY,
            limit=max(int(max_memories), 1),
            _query_label="probes.replay.candidates",
        )
    )
    candidates = [
        (entity_id, metadata, probes)
        for row in rows
        if (entity_id := str(row.get("uuid") or ""))
        and isinstance(metadata := row.get("attributes"), dict)
        and (probes := probes_from_metadata(metadata))
    ]
    if not candidates:
        log.info(
            "probe_replay_completed",
            group_id=group_id,
            memories=0,
            probes_total=0,
            probes_retrievable=0,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
        )
        return {
            "group_id": group_id,
            "memories": 0,
            "probes_total": 0,
            "probes_retrievable": 0,
            "failures": 0,
        }

    passages = await _passages_by_parent(
        client,
        normalize_records,
        [entity_id for entity_id, _metadata, _probes in candidates],
    )

    memories = 0
    probes_total = 0
    probes_retrievable = 0
    failures = 0
    for entity_id, metadata, probes in candidates:
        if graph_metadata_recallable(metadata):
            scope_key = _optional_str(metadata.get("scope_key"))
            try:
                receipt = await rehearse_memory_probes(
                    probes=probes,
                    organization_id=group_id,
                    entity_id=entity_id,
                    passage_ids=passages.get(entity_id, ()),
                    principal_id=_optional_str(metadata.get("principal_id")),
                    memory_scope=str(metadata.get("memory_scope") or "private"),
                    scope_key=scope_key,
                    project=_optional_str(metadata.get("project_id")),
                    accessible_projects={scope_key} if scope_key else None,
                    surface="replay",
                )
            except Exception as exc:
                failures += 1
                log.warning(
                    "probe_replay_memory_failed",
                    group_id=group_id,
                    entity_id=entity_id,
                    error_type=type(exc).__name__,
                )
                continue
            memories += 1
            probes_total += int(receipt.get("total") or 0)
            probes_retrievable += int(receipt.get("retrievable") or 0)
        else:
            # Search hides a retired memory on purpose, so asking would count a
            # correction as a failure. It still takes its turn: a row without a
            # receipt goes first, and would hold its place in every run.
            receipt = {
                "checked_at": datetime.now(UTC).isoformat(),
                "surface": "replay",
                "skipped": "retired",
            }

        try:
            written = normalize_records(
                await client.execute_query(
                    _RECEIPT_QUERY,
                    uuid=entity_id,
                    receipt=receipt,
                    _query_label="probes.replay.receipt",
                )
            )
            if not written:
                # An update that matches nothing does not raise, so an
                # addressing mistake here would otherwise look like a clean run
                # forever.
                failures += 1
                log.warning(
                    "probe_replay_receipt_matched_no_row",
                    group_id=group_id,
                    entity_id=entity_id,
                )
        except Exception as exc:
            failures += 1
            log.warning(
                "probe_replay_receipt_not_stored",
                group_id=group_id,
                entity_id=entity_id,
                error_type=type(exc).__name__,
            )

    summary = {
        "group_id": group_id,
        "memories": memories,
        "probes_total": probes_total,
        "probes_retrievable": probes_retrievable,
        "failures": failures,
    }
    log.info(
        "probe_replay_completed",
        duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
        **summary,
    )
    return summary


async def replay_memory_probes_all_orgs(ctx: dict[str, Any]) -> dict[str, Any]:
    """Replay probes across every organization.

    One org's retrieval being down says nothing about the next one's, so a
    failure is counted and the walk continues.
    """
    log.info("probe_replay_all_orgs_started")

    org_ids = await _list_organization_ids()
    orgs_succeeded = 0
    orgs_failed = 0
    probes_total = 0
    probes_retrievable = 0
    for org_id in org_ids:
        try:
            result = await replay_memory_probes(ctx, group_id=org_id)
        except Exception as exc:
            orgs_failed += 1
            log.warning("probe_replay_org_failed", org_id=org_id, error_type=type(exc).__name__)
            continue
        orgs_succeeded += 1
        probes_total += int(result.get("probes_total") or 0)
        probes_retrievable += int(result.get("probes_retrievable") or 0)

    summary = {
        "orgs_processed": len(org_ids),
        "orgs_succeeded": orgs_succeeded,
        "orgs_failed": orgs_failed,
        "probes_total": probes_total,
        "probes_retrievable": probes_retrievable,
        # Emitted rather than derived downstream so a single log line answers
        # "are our memories still findable" without a join.
        "self_retrievable_pct": (
            round(100.0 * probes_retrievable / probes_total, 2) if probes_total else None
        ),
    }
    log.info("probe_replay_all_orgs_completed", **summary)
    return summary


async def _passages_by_parent(
    client: Any,
    normalize: Any,
    parents: list[str],
) -> dict[str, tuple[str, ...]]:
    if not parents:
        return {}
    try:
        rows = normalize(
            await client.execute_query(
                _PASSAGE_QUERY,
                parents=parents,
                _query_label="probes.replay.passages",
            )
        )
    except Exception as exc:
        # A probe can still match the parent, so a missing passage map costs
        # recall on the receipt rather than the whole replay.
        log.warning("probe_replay_passage_lookup_failed", error_type=type(exc).__name__)
        return {}
    grouped: dict[str, list[str]] = {}
    for row in rows:
        parent = _optional_str(row.get("parent_entity_id"))
        passage_id = _optional_str(row.get("uuid"))
        if parent and passage_id:
            grouped.setdefault(parent, []).append(passage_id)
    return {parent: tuple(ids) for parent, ids in grouped.items()}


def _optional_str(value: object) -> str | None:
    return str(value) if value else None


__all__ = [
    "DEFAULT_MAX_MEMORIES_PER_RUN",
    "replay_memory_probes",
    "replay_memory_probes_all_orgs",
]
