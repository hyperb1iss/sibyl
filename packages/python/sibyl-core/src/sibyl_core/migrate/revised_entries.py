"""Bring entries up to date whose memory was revised before entries followed a revise.

Every correction does this for its own memory. This does it for the rest, with
the same step, so an entry ends up as if its memory had been revised today.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import structlog

from sibyl_core.errors import WriteRefusedError
from sibyl_core.services.content_models import RawMemory
from sibyl_core.services.content_raw_persistence import (
    get_raw_memory,
    list_revised_raw_memory_ids,
)
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.memory_lineage import discover_source_correction_descendants
from sibyl_core.services.revised_entries import (
    correction_of,
    follow_revised_text,
    is_entry_of,
    keeps_old_text,
    lacks_passages,
    rebuild_revised_entry_here,
)

log = structlog.get_logger()


class _UnfinishedError(RuntimeError):
    """A memory that needs another run, with the reason in words."""


@dataclass
class ScopeCounts:
    """What was found, or done, for the revised memories of one scope."""

    memories: int = 0
    # Entries that get the new text, and with it new passages and facts.
    updated: int = 0
    # Entries that have the new text already, but not all of its passages.
    recut: int = 0
    # Copies that were promoted or shared.
    waiting: int = 0
    # Entries with a text or readers of their own, such as after an edit.
    kept: int = 0


@dataclass
class RevisedEntriesResult:
    scopes: dict[str, ScopeCounts] = field(default_factory=dict)
    # Memory IDs, each with what went wrong and never with any of its text.
    failed: list[str] = field(default_factory=list)
    # Memories that a stopped run didn't get to.
    not_reached: int = 0


async def update_revised_entries(
    runtime: GraphRuntime,
    *,
    dry_run: bool = True,
    stopped: Callable[[], bool] = lambda: False,
) -> RevisedEntriesResult:
    """Give the entries of one organization's revised memories their new text.

    A run that is stopped finishes the memory at hand first. One that was
    killed leaves at most one entry without its facts and passages. The next
    run makes both if passages are missing. A text too short for passages gets
    its facts at the next correction of its memory.
    """
    organization_id = runtime.client.group_id
    result = RevisedEntriesResult()
    memory_ids = await list_revised_raw_memory_ids(organization_id)
    for position, memory_id in enumerate(memory_ids):
        if stopped():
            result.not_reached = len(memory_ids) - position
            break
        try:
            memory = await get_raw_memory(organization_id=organization_id, memory_id=memory_id)
            if memory is None:
                continue
            counts = result.scopes.setdefault(memory.memory_scope.value, ScopeCounts())
            counts.memories += 1
            await _update_entries_of(runtime, memory, counts, dry_run=dry_run)
        except Exception as exc:
            log.warning(
                "revised_entry_update_failed", memory_id=memory_id, error_type=type(exc).__name__
            )
            # Any other error may quote what is stored.
            told = isinstance(exc, WriteRefusedError | _UnfinishedError)
            result.failed.append(f"{memory_id}: {exc if told else type(exc).__name__}")
    return result


async def _update_entries_of(
    runtime: GraphRuntime, memory: RawMemory, counts: ScopeCounts, *, dry_run: bool
) -> None:
    event = correction_of(memory)
    made_from_it = await discover_source_correction_descendants(
        runtime, organization_id=memory.organization_id, source_id=memory.id
    )
    if not made_from_it.complete:
        raise _UnfinishedError("not every row made from this memory could be looked up")
    due = await follow_revised_text(
        runtime,
        memory=memory,
        entity_ids=made_from_it.entity_ids,
        dry_run=dry_run,
    )
    counts.updated += len(due)
    updated = {entity.id for entity in due}
    others = [entity_id for entity_id in made_from_it.entity_ids if entity_id not in updated]
    for entity in await runtime.entity_manager.get_many(others, include_embeddings=False):
        if keeps_old_text(entity, event):
            if is_entry_of(entity, memory):
                counts.kept += 1
            else:
                counts.waiting += 1
        elif await lacks_passages(runtime, entity, memory, reviser=None):
            counts.recut += 1
            due.append(await runtime.entity_manager.get(entity.id))
    if dry_run:
        return
    for entity in due:
        if not await rebuild_revised_entry_here(runtime, entity):
            raise _UnfinishedError("not every fact and passage of the new text could be written")
