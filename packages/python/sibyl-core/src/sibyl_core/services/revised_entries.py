"""Keep a memory's entry on the text that the memory has now.

People find a shared memory through the entry that was made from it. A revise
changes the text of the memory, and nobody may have the entry while it holds
the old one, so the entry gets the new text here and stays where it is found.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.embeddings.providers import configured_embedding_provider
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.memory_pipeline.lifecycle import (
    graph_metadata_recallable,
    raw_memory_lifecycle_recallable,
)
from sibyl_core.memory_pipeline.source_lifecycle import (
    CORRECTION_BLOCKERS_KEY,
    SOURCE_BINDINGS_KEY,
    SourceCorrection,
    correction_event,
    made_from_older_text,
    merge_source_correction,
)
from sibyl_core.memory_pipeline.structure import MemoryStructureError, edited_structure
from sibyl_core.models.entities import Entity
from sibyl_core.projection.memory import PROJECTABLE_ENTITY_TYPES
from sibyl_core.projection.passages import (
    plan_entity_passages,
    possible_passage_ids,
    reproject_entity_passages,
    retire_entity_passages,
)
from sibyl_core.runtime_ports import get_queue_port
from sibyl_core.services.bookkeeping import FACTS_DUE
from sibyl_core.services.content_models import MemoryScope, RawMemory
from sibyl_core.services.content_raw_persistence import get_raw_memory
from sibyl_core.services.graph_capture_availability import _capture_ids, _projection_row
from sibyl_core.services.graph_common import select_one
from sibyl_core.services.graph_derivations import graph_derivation_current
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_entity_store import MAX_ENTITY_CONTENT_CHARS
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_runtime import GraphRuntime, get_surreal_graph_runtime
from sibyl_core.services.graph_write_authority import (
    description_is_filled_in,
    row_author,
    stored_description,
    text_change,
)
from sibyl_core.services.memory_contract import LeftBehind
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.memory_policy import (
    _metadata_dict_values,
    _replacement_keeps_readers,
)

log = structlog.get_logger()

# One job draws from at most this many entries.
_DRAWN_TOGETHER = 25


def keeps_old_text(row: Entity, event: SourceCorrection) -> bool:
    """Whether an entry stays away only because it holds text from before a revise.

    Passages and facts of an entry don't count, and neither does an entry that
    its memory's state or its own keeps out of recall anyway.
    """
    metadata = dict(row.metadata or {})
    clocks = dict(metadata.get(CORRECTION_BLOCKERS_KEY) or {})
    clocks.pop(event.root_id, None)
    return (
        not event.blocking
        and made_from_older_text(metadata, event)
        and not _projection_row(row)
        and graph_metadata_recallable({**metadata, CORRECTION_BLOCKERS_KEY: clocks})
    )


def correction_of(memory: RawMemory) -> SourceCorrection:
    """What a memory says now about every row that was made from it."""
    recallable = raw_memory_lifecycle_recallable(memory, include_source_corrections=False)
    return correction_event(memory, blocking=not recallable)


def is_entry_of(row: Entity, memory: RawMemory) -> bool:
    """Whether a row is the memory's own entry, and not a copy that was promoted or shared."""
    metadata = row.metadata or {}
    return (
        metadata.get("raw_memory_id") == memory.id
        and not _projection_row(row)
        and not row.derivation_required
        and _capture_ids(metadata) == {memory.id}
        and row_author(row) == memory.principal_id
    )


def _replaced(memory: RawMemory, part: str) -> set[str]:
    """The titles or the texts that a memory had before it was revised. A save trims them."""
    earlier = _metadata_dict_values(memory.metadata, "content_revisions")
    return {str(each.get(part) or "").strip() for each in earlier}


def _has_text_of(row: Entity, memory: RawMemory) -> bool:
    """Whether an entry's text is one that its memory has or had."""
    return row.content.strip() in {memory.raw_content.strip(), *_replaced(memory, "content")}


def had_words_of(memory: RawMemory, row: Entity) -> bool:
    """Whether a memory has or had both the title and the text of its entry."""
    titles = {memory.title.strip(), *_replaced(memory, "title")}
    return row.name.strip() in titles and _has_text_of(row, memory)


def follows_memory(row: Entity, memory: RawMemory, *, reviser: str | None) -> bool:
    """Whether a row is the memory's own entry and gets its new text.

    New words reach only people who can read them in the memory, so an entry
    that more people can open doesn't get them. Neither does one with a text
    that its memory never had, because nothing else has those words.
    """
    private = memory.memory_scope is MemoryScope.PRIVATE
    return (
        is_entry_of(row, memory)
        and _has_text_of(row, memory)
        and _replacement_keeps_readers(
            memory, row, principal_id=memory.principal_id if private else reviser
        )
    )


def share_their_words(row: Entity, memory: RawMemory, *, editor: str | None) -> bool:
    """Whether the memory's own entry can have its words, and the memory those of the entry."""
    return (
        is_entry_of(row, memory)
        and _replacement_keeps_readers(memory, row, principal_id=editor)
        and _replacement_keeps_readers(row, memory, principal_id=editor)
    )


def is_behind(row: Entity, memory: RawMemory) -> bool:
    """Whether a memory left recall, or got a new text, that its entry doesn't show yet.

    An entry that a save gave another memory meanwhile owes this one nothing.
    """
    event = correction_of(memory)
    return row.metadata.get("raw_memory_id") == memory.id and (
        event.blocking or made_from_older_text(row.metadata, event)
    )


async def has_no_text(runtime: GraphRuntime, row: Entity) -> bool:
    """Whether a row is stored without a text. It is read with its description or title as one."""
    stored = await select_one(
        runtime.client,
        "SELECT content FROM entity WHERE group_id = $group_id AND uuid = $uuid LIMIT 1;",
        group_id=runtime.client.group_id,
        uuid=row.id,
    )
    return not str((stored or {}).get("content") or "").strip()


def _with_new_text(
    row: Entity, memory: RawMemory, event: SourceCorrection, *, reviser: str | None
) -> dict[str, Any] | None:
    """The edit that brings an entry up to date, or None if it isn't due one."""
    metadata = dict(row.metadata or {})
    content = memory.raw_content.strip()
    if (
        not made_from_older_text(metadata, event)
        or not follows_memory(row, memory, reviser=reviser)
        or len(content) > MAX_ENTITY_CONTENT_CHARS
    ):
        return None
    # The entry was kept from everybody for its old text. What the memory's own
    # state says about it stays, and so does what a later correction said.
    clocks = dict(metadata.get(CORRECTION_BLOCKERS_KEY) or {})
    if clocks.pop(memory.id, {"revision": 0})["revision"] > event.revision:
        return None
    metadata[CORRECTION_BLOCKERS_KEY] = clocks
    metadata[SOURCE_BINDINGS_KEY] = {
        **(metadata.get(SOURCE_BINDINGS_KEY) or {}),
        memory.id: memory.revision,
    }
    merged = merge_source_correction(metadata, event)

    changed = content != row.content.strip()
    try:
        structure = edited_structure(metadata, content=content, content_changed=changed)
    except MemoryStructureError:
        # The text was declared to fit into one piece, and the new one doesn't.
        structure = edited_structure(
            metadata, content=content, content_changed=changed, atomic=False
        )
    edit: dict[str, Any] = {
        "content": content,
        "metadata": {
            **structure,
            CORRECTION_BLOCKERS_KEY: merged[CORRECTION_BLOCKERS_KEY],
            SOURCE_BINDINGS_KEY: merged[SOURCE_BINDINGS_KEY],
            FACTS_DUE: event.revision,
        },
    }
    if description_is_filled_in(row):
        edit["description"] = stored_description(row.entity_type.value, content)
    if memory.title.strip() and row.name.strip() in _replaced(memory, "title"):
        edit["name"] = memory.title
    edit["metadata"] |= text_change(row, edit)
    return edit


def leave_behind(
    left: LeftBehind,
    row: Entity,
    memory: RawMemory,
    event: SourceCorrection,
    *,
    reviser: str | None,
) -> None:
    """Note an entry that stays hidden, because it can't have the memory's new text.

    One that only hasn't got it yet isn't noted. The server still brings it that text.
    """
    if not keeps_old_text(row, event) or _with_new_text(row, memory, event, reviser=reviser):
        return
    if row.id not in left.entity_ids:
        left.entity_ids.append(row.id)
    if is_entry_of(row, memory):
        left.own_entry = True
    else:
        left.copies = True


async def entries_left_behind(
    runtime: GraphRuntime, *, memory: RawMemory, entity_ids: Sequence[str], reviser: str | None
) -> LeftBehind:
    """Which entries would stay hidden if the memory were stored as it is given here."""
    event = correction_of(memory)
    left = LeftBehind()
    if not event.content_revision:
        return left
    for row in await runtime.entity_manager.get_many(entity_ids, include_embeddings=False):
        leave_behind(left, row, memory, event, reviser=reviser)
    return left


async def _drop_links_from_old_text(runtime: GraphRuntime, entity_id: str) -> None:
    await runtime.relationship_manager.delete_drawn_from([entity_id])


async def follow_revised_text(
    runtime: GraphRuntime,
    *,
    memory: RawMemory,
    entity_ids: Sequence[str],
    reviser: str | None = None,
) -> list[Entity]:
    """Write a revised memory's text onto its entry, and return the entries that got it.

    A new title goes with it, unless the entry has one that the memory never
    had. Everything else about an entry stays: its ID, links and readers. The
    text and the word that it is current land in one write, at the revision
    that was read, so the old text is never taken for the new one.
    """
    event = correction_of(memory)
    followed: list[Entity] = []
    if not event.content_revision:
        return followed
    for entity_id in dict.fromkeys(entity_ids):
        while True:
            try:
                row = await runtime.entity_manager.get(entity_id)
            except EntityNotFoundError:
                break
            edit = _with_new_text(row, memory, event, reviser=reviser)
            if edit is None or row.observed_revision is None:
                break
            await _drop_links_from_old_text(runtime, entity_id)
            try:
                updated = await runtime.entity_manager.update(
                    entity_id,
                    edit,
                    expected_revision=row.observed_revision,
                    replace_metadata_keys=(CORRECTION_BLOCKERS_KEY, SOURCE_BINDINGS_KEY),
                )
            except RevisionConflictError:
                continue
            if updated is not None:
                followed.append(updated)
            break
    return followed


async def lacks_passages(
    runtime: GraphRuntime, row: Entity, memory: RawMemory, *, reviser: str | None
) -> bool:
    """Whether an entry has its revised memory's text, but not every passage of it, linked."""
    event = correction_of(memory)
    if (
        not event.content_revision
        or made_from_older_text(row.metadata, event)
        or not follows_memory(row, memory, reviser=reviser)
    ):
        return False
    planned, links = plan_entity_passages(row, source_id=row.id, group_id=runtime.client.group_id)
    stored = await runtime.entity_manager.get_many(
        possible_passage_ids(row.id), include_embeddings=False
    )
    if {passage.id for passage in planned} != {passage.id for passage in stored} or any(
        made_from_older_text(passage.metadata, event) for passage in stored
    ):
        return True
    linked, clumps = clumped(
        "SELECT VALUE uuid FROM relates_to WHERE uuid IN $links",
        "links",
        [link.id for link in links],
    )
    found = await runtime.client.execute_query(f"RETURN {linked};", **clumps)
    return not isinstance(found, list) or len(found) < len(links)


async def redraw_copy(runtime: GraphRuntime, copy: Entity) -> bool:
    """Draw the passages, names and facts of an edited copy again, and tell whether that's done.

    The edit marked the copy (FACTS_DUE), and the mark goes last, so the minute job
    does again whatever fails or stops here. Before that, whoever draws writes into it
    when the next try is due: after a minute, then two, and at most 17 hours. So a copy
    that never works out costs little, and two servers don't draw one at once. One
    that nobody is shown for now waits like that too, because it can come back.

    What was drawn before is closed, and it is the copy's own, so nobody misses it. A
    new one written over an old one would keep fields that it doesn't mention.
    """
    if (due := copy.metadata.get(FACTS_DUE)) is None:
        return True
    tries = due.get("tries") if isinstance(due, dict) else None
    tries = min(tries + 1, 10) if type(tries) is int and tries >= 0 else 0
    mine = {"tries": tries, "after": time.time() + 60 * 2**tries}
    try:
        if not await settle_facts(runtime, copy, mine):
            return True
        copy = copy.model_copy(update={"metadata": {**copy.metadata, FACTS_DUE: mine}})
        shown = graph_metadata_recallable(copy.metadata) and await graph_derivation_current(copy)
        if not shown:
            return False
        drawn = await runtime.client.execute_query(
            "SELECT VALUE uuid FROM entity WITH INDEX idx_entity_projection_source "
            "WHERE group_id = $group_id AND attributes.source_entity_id = $copy "
            "AND derivation_required = true;",
            group_id=runtime.client.group_id,
            copy=copy.id,
        )
        if isinstance(drawn, list):
            await runtime.entity_manager.delete_many([str(each) for each in drawn])
        return await make_passages(runtime, copy) and await queue_facts(runtime, [copy])
    except Exception as exc:
        log.warning("edited_copy_not_drawn", entity_id=copy.id, error_type=type(exc).__name__)
        return False


async def settle_facts(
    runtime: GraphRuntime, entry: Entity, mark: dict[str, Any] | None = None
) -> bool:
    """Take the mark that an entry was read with away, or put another, if it still has it."""
    settled = await runtime.client.execute_query(
        "UPDATE (SELECT VALUE id FROM entity WHERE uuid = $uuid) "
        f"SET attributes.{FACTS_DUE} = $mark ?? NONE WHERE group_id = $group_id "
        f"AND attributes.{FACTS_DUE} = $due RETURN VALUE uuid;",
        uuid=entry.id,
        group_id=runtime.client.group_id,
        due=entry.metadata.get(FACTS_DUE),
        mark=mark,
        _query_label="entity.bookkeeping",
    )
    return bool(settled)


async def rebuild_revised_entry(runtime: GraphRuntime, entity: Entity) -> bool:
    """Make an entry's passages from its new text, and queue its facts and vector."""
    made = await make_passages(runtime, entity)
    await queue_extraction(runtime.client.group_id, [entity])
    return await queue_facts(runtime, [entity]) and made


async def make_passages(runtime: GraphRuntime, entity: Entity) -> bool:
    """Cut an entry's new text into passages, and take those of the old one away."""
    organization_id = runtime.client.group_id
    # A correction's own managers have no provider, and what they write without
    # a vector doesn't say that it is owed one.
    provider = configured_embedding_provider()
    entities = EntityManager(runtime.client, group_id=organization_id, embedding_provider=provider)
    # Nobody is shown the passages of the old text, so they can go first. A new one
    # written over an old one would keep the metadata that it doesn't mention.
    retired = await retire_entity_passages(entity_manager=entities, source_id=entity.id)
    cut = await reproject_entity_passages(
        entity_manager=entities,
        relationship_manager=RelationshipManager(
            runtime.client, group_id=organization_id, embedding_provider=provider
        ),
        source=entity,
        group_id=organization_id,
        created_source_id=entity.id,
    )
    if cut.errors:
        log.error("revised_entry_passages_failed", entity_id=entity.id, errors=cut.errors)
    return retired.complete and not cut.errors


async def queue_facts(runtime: GraphRuntime, entries: Sequence[Entity]) -> bool:
    """Queue the facts and the vector of entries that are due theirs.

    An entry stays due until the queue has taken all of its jobs.
    """
    organization_id = runtime.client.group_id
    queued = await queue_projection(organization_id, entries)
    for entry in entries:
        if await enqueue_owed_embedding(entry, organization_id) and queued:
            await settle_facts(runtime, entry)
        else:
            queued = False
    return queued


async def queue_projection(organization_id: str, entries: Sequence[Entity]) -> bool:
    """Have the facts and names of these entries drawn, and tell whether the queue agreed."""
    drawn = [entry for entry in entries if entry.entity_type in PROJECTABLE_ENTITY_TYPES]
    try:
        for start in range(0, len(drawn), _DRAWN_TOGETHER):
            await get_queue_port().enqueue_memory_projection(
                sources_data=[
                    entry.model_dump(mode="json", exclude={"embedding"})
                    for entry in drawn[start : start + _DRAWN_TOGETHER]
                ],
                group_id=organization_id,
            )
    except Exception as exc:
        log.warning(
            "entry_facts_not_queued",
            entity_ids=[entry.id for entry in drawn],
            error_type=type(exc).__name__,
        )
        return False
    return True


async def queue_extraction(organization_id: str, entries: Sequence[Entity]) -> None:
    """Have a model look for names in the new text of these entries, if a server does that."""
    read = [entry for entry in entries if entry.entity_type in PROJECTABLE_ENTITY_TYPES]
    if not read:
        return
    try:
        await get_queue_port().enqueue_memory_extraction(
            sources_data=[entry.model_dump(mode="json", exclude={"embedding"}) for entry in read],
            group_id=organization_id,
        )
    except Exception as exc:
        log.warning(
            "entry_names_not_queued",
            entity_ids=[entry.id for entry in read],
            error_type=type(exc).__name__,
        )


async def catch_up_with_memory(
    organization_id: str, memory_id: str, entity_ids: Sequence[str]
) -> list[Entity]:
    """Bring entries up to date with a memory that was revised before they were stored.

    One that fails here stays away, as it was, until the minute job gets to its memory.
    """
    try:
        memory = await get_raw_memory(organization_id=organization_id, memory_id=memory_id)
        if memory is None or not correction_of(memory).content_revision:
            return []
        runtime = await get_surreal_graph_runtime(organization_id)
        followed = await follow_revised_text(runtime, memory=memory, entity_ids=entity_ids)
        for entity in followed:
            await rebuild_revised_entry(runtime, entity)
    except Exception as exc:
        log.warning(
            "revised_entry_catch_up_failed", memory_id=memory_id, error_type=type(exc).__name__
        )
        return []
    return followed
