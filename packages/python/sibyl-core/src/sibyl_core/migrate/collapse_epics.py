"""W14 data migration: collapse standalone Epic entities into the task tree.

A task with children IS an epic (W14). U1 added ``parent_task_id`` + subtask
listing, U2 added the read-only epic projection. This module is U3: the in-place,
fully reversible data flip that converts stored ``epic`` entities into ``task``
entities and repoints their children onto ``parent_task_id``.

Design (approved):

Forward (``reverse=False``)
    For each ``entity_type == 'epic'`` row in an org, rewrite it in place to
    ``entity_type == 'task'`` (same record id), mapping ``EpicStatus`` onto
    ``TaskStatus``. The original epic status is stashed in metadata under
    ``migrated_from_epic_status`` so reversal is lossless and idempotency can
    detect already-converted records. Each child task (``epic_id`` pointing at
    the converted epic) gets ``parent_task_id = epic_id``; ``epic_id`` is kept
    populated so the linkage stays reversible until U5.

Reverse (``reverse=True``)
    For each task carrying the ``migrated_from_epic_status`` marker, flip
    ``entity_type`` back to ``epic``, restore the original status from the
    marker, and drop the marker. Children of those epics have ``parent_task_id``
    cleared; ``epic_id`` is still intact, so the epic linkage is fully restored.

Both directions are idempotent (``entity_type`` is the natural gate forward; the
marker is the gate in reverse) and write one organization in one transaction.
An epic moves together with its tasks: if somebody changed or deleted one of
them since it was read, the whole epic is left for the next run.
"""

from __future__ import annotations

import time
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from sibyl_core.migrate.row_changes import RowChange, write_unchanged_rows
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import EpicStatus, TaskStatus
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_records import _entity_from_row

if TYPE_CHECKING:
    from sibyl_core.services.graph_client import SurrealGraphClient

log = structlog.get_logger()

# Reversibility marker: stores the pre-migration EpicStatus on the converted
# task so reverse can restore it exactly and forward can skip it on re-run.
MIGRATED_FROM_EPIC_STATUS_KEY = "migrated_from_epic_status"

_COLLAPSE_PAGE_SIZE = 1000

# EpicStatus -> TaskStatus when an epic becomes a task (forward).
_EPIC_TO_TASK_STATUS: dict[EpicStatus, TaskStatus] = {
    EpicStatus.PLANNING: TaskStatus.TODO,
    EpicStatus.IN_PROGRESS: TaskStatus.DOING,
    EpicStatus.BLOCKED: TaskStatus.BLOCKED,
    EpicStatus.COMPLETED: TaskStatus.DONE,
    EpicStatus.ARCHIVED: TaskStatus.ARCHIVED,
}


@dataclass
class CollapseEpicsResult:
    """Outcome of a single-org collapse-epics run."""

    success: bool
    organization_id: str
    reverse: bool
    dry_run: bool
    epics_converted: int
    children_repointed: int
    duration_seconds: float
    # Epics that changed between their read and their write, or appeared since.
    epics_left: int = 0
    errors: list[str] = field(default_factory=list)


async def collapse_epics_in_org(
    client: SurrealGraphClient,
    *,
    group_id: str,
    reverse: bool = False,
    dry_run: bool = True,
) -> CollapseEpicsResult:
    """Collapse epics into tasks (or restore them) for one organization.

    ``dry_run`` reports the counts that would change and writes nothing. The
    applied path writes the whole org in a single transaction, so a failure
    rolls back to the pre-migration state.
    """
    start_time = time.time()
    log.info(
        "collapse_epics_start",
        organization_id=group_id,
        reverse=reverse,
        dry_run=dry_run,
    )
    plan = _restored_epics if reverse else _collapsed_epics
    try:
        epics = await plan(client, group_id=group_id)
        epics_left = 0
        if not dry_run and epics:
            written = await write_unchanged_rows(
                client,
                list(epics.values()),
                group_id=group_id,
                operation=f"collapse_epics:{'reverse' if reverse else 'forward'}",
            )
            epics = {epic_id: changes for epic_id, changes in epics.items() if epic_id in written}
            epics_left = len(await plan(client, group_id=group_id))
        epics_converted = len(epics)
        children_repointed = sum(len(changes) - 1 for changes in epics.values())

        duration = time.time() - start_time
        log.info(
            "collapse_epics_complete",
            organization_id=group_id,
            reverse=reverse,
            dry_run=dry_run,
            epics_converted=epics_converted,
            children_repointed=children_repointed,
            epics_left=epics_left,
            duration=duration,
        )
        return CollapseEpicsResult(
            success=True,
            organization_id=group_id,
            reverse=reverse,
            dry_run=dry_run,
            epics_converted=epics_converted,
            children_repointed=children_repointed,
            duration_seconds=duration,
            epics_left=epics_left,
        )
    except Exception as exc:
        duration = time.time() - start_time
        log.exception(
            "collapse_epics_failed",
            organization_id=group_id,
            reverse=reverse,
            error=str(exc),
        )
        return CollapseEpicsResult(
            success=False,
            organization_id=group_id,
            reverse=reverse,
            dry_run=dry_run,
            epics_converted=0,
            children_repointed=0,
            duration_seconds=duration,
            errors=[str(exc)],
        )


async def _collapsed_epics(
    client: SurrealGraphClient, *, group_id: str
) -> dict[str, list[RowChange]]:
    """What turns each epic into a task: its own change first, then its children's.

    Idempotency gate: only ``entity_type == 'epic'`` rows are read, so a row
    already converted to ``task`` is never seen again on a re-run.
    """
    epics = await _list_entities_by_type(client, group_id=group_id, entity_type=EntityType.EPIC)
    changes: dict[str, list[RowChange]] = {}
    for epic in epics:
        epic_status = _coerce_epic_status(str((epic.metadata or {}).get("status") or ""))
        changes[epic.id] = [
            _retyped(
                epic,
                EntityType.TASK,
                status=_EPIC_TO_TASK_STATUS[epic_status].value,
                marker=epic_status.value,
            )
        ]
    for child in await _list_children_by_epic_ids(client, group_id=group_id, epic_ids=changes):
        metadata = child.metadata or {}
        epic_id = metadata["epic_id"]
        # Idempotent: a child already pointing at its epic needs no rewrite.
        if metadata.get("parent_task_id") != epic_id:
            changes[epic_id].append(_reparented(child, epic_id))
    return changes


async def _restored_epics(
    client: SurrealGraphClient, *, group_id: str
) -> dict[str, list[RowChange]]:
    """What turns each converted task back into an epic, and its children's changes.

    Idempotency gate: only tasks carrying ``migrated_from_epic_status`` are
    restored, so a second reverse run is a no-op.
    """
    tasks = await _list_entities_by_type(client, group_id=group_id, entity_type=EntityType.TASK)
    changes: dict[str, list[RowChange]] = {}
    for task in tasks:
        if marker := (task.metadata or {}).get(MIGRATED_FROM_EPIC_STATUS_KEY):
            status = _coerce_epic_status(str(marker)).value
            changes[task.id] = [_retyped(task, EntityType.EPIC, status=status, marker=None)]
    for child in await _list_children_by_epic_ids(client, group_id=group_id, epic_ids=changes):
        metadata = child.metadata or {}
        # Idempotent: a child whose parent pointer is already cleared is skipped.
        # A child that was an epic itself had its pointer before the forward pass.
        if metadata.get("parent_task_id") and child.id not in changes:
            changes[metadata["epic_id"]].append(_reparented(child, None))
    return changes


def _retyped(
    source: Entity, entity_type: EntityType, *, status: str, marker: str | None
) -> RowChange:
    return RowChange(
        source,
        metadata={
            "entity_type": entity_type.value,
            "status": status,
            MIGRATED_FROM_EPIC_STATUS_KEY: marker,
        },
        columns={
            "entity_type": entity_type.value,
            "labels": [entity_type.value, "Entity"],
            "status": status,
        },
    )


def _reparented(child: Entity, parent_task_id: str | None) -> RowChange:
    parent: dict[str, Any] = {"parent_task_id": parent_task_id}
    return RowChange(child, metadata=parent, columns=parent)


def _coerce_epic_status(value: str) -> EpicStatus:
    try:
        return EpicStatus(value)
    except ValueError:
        return EpicStatus.PLANNING


async def _list_entities_by_type(
    client: SurrealGraphClient,
    *,
    group_id: str,
    entity_type: EntityType,
) -> list[Entity]:
    """Page every entity of a type in an org, including archived rows."""
    entities: list[Entity] = []
    offset = 0
    while True:
        rows = normalize_graph_records(
            await client.execute_query(
                """
                SELECT *
                FROM entity
                WHERE group_id = $group_id AND entity_type = $entity_type
                ORDER BY uuid
                LIMIT $limit START $offset;
                """,
                group_id=group_id,
                entity_type=entity_type.value,
                limit=_COLLAPSE_PAGE_SIZE,
                offset=offset,
            )
        )
        if not rows:
            break
        entities.extend(_entity_from_row(row) for row in rows)
        if len(rows) < _COLLAPSE_PAGE_SIZE:
            break
        offset += len(rows)
    return entities


async def _list_children_by_epic_ids(
    client: SurrealGraphClient,
    *,
    group_id: str,
    epic_ids: Collection[str],
) -> list[Entity]:
    """Return every task whose ``epic_id`` points at one of the given epics.

    Children are matched on the hydrated ``epic_id`` rather than the raw column
    so legacy rows that carry ``epic_id`` only inside ``attributes.metadata``
    are still caught — the same denormalization blind spot the optimized list
    filters work around. The id set is small (one entry per epic), so scanning
    the org's tasks once is cheaper than a per-shape query matrix.
    """
    if not epic_ids:
        return []
    wanted = set(epic_ids)
    tasks = await _list_entities_by_type(client, group_id=group_id, entity_type=EntityType.TASK)
    return [task for task in tasks if (task.metadata or {}).get("epic_id") in wanted]


__all__ = [
    "MIGRATED_FROM_EPIC_STATUS_KEY",
    "CollapseEpicsResult",
    "collapse_epics_in_org",
]
