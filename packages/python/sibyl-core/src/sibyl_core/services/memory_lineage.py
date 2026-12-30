"""Propagate source corrections without replacing a derivative's own verdict."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import batched, chain
from typing import Any, cast

import structlog

from sibyl_core.auth.memory_policy import (
    memory_metadata_read_allowed,
    memory_row_project_id,
    private_scope_granted_for,
)
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.memory_pipeline.lifecycle import (
    graph_metadata_retired,
    raw_memory_lifecycle_recallable,
)
from sibyl_core.memory_pipeline.source_lifecycle import (
    CORRECTION_BLOCKERS_KEY,
    TEXT_CHANGED_AT_KEY,
    correction_blocked,
    correction_event,
    merge_source_correction,
    quotes_older_text,
)
from sibyl_core.models.entities import Entity
from sibyl_core.projection.memory import (
    PROJECTABLE_ENTITY_TYPES,
    _projection_identity_scope,
    project_memory_entities,
)
from sibyl_core.projection.pending import pending_patch
from sibyl_core.projection.reconcile import RECONCILE_PENDING_KEY
from sibyl_core.services import content_client, content_models
from sibyl_core.services.bookkeeping import FACTS_DUE
from sibyl_core.services.content_raw_persistence import get_raw_memory, save_raw_memory
from sibyl_core.services.graph_capture_availability import (
    _capture_ids,
    _parent_ids,
    _projection_row,
    available_capture_projection_rows,
)
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_records import entities_from_rows
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.memory_contract import LeftBehind
from sibyl_core.services.memory_policy import _authorize_share_source_read
from sibyl_core.services.revised_entries import (
    follow_revised_text,
    lacks_passages,
    leave_behind,
    make_passages,
    queue_extraction,
    queue_facts,
    queue_projection,
)

log = structlog.get_logger()
_PAGE_SIZE = 512
# One change has at most this many names drawn again, and asks the newest few
# memories of each first. A memory has up to eight names, so only a change to
# many memories at once can reach that.
_NAMES_REDRAWN = 200
# A restore takes this many entries at a time, and up to that many names of each.
_ENTRIES_REDRAWN = 10
_MEMORIES_ASKED = 3


@dataclass(slots=True)
class CorrectionPropagation:
    raw_memory_ids: list[str] = field(default_factory=list)
    entity_ids: list[str] = field(default_factory=list)
    complete: bool = True
    # The entries that didn't get the memory's new text and that the caller may read.
    left_behind: LeftBehind = field(default_factory=LeftBehind)
    # Internal bookkeeping must also reach successfully stamped private rows.
    stamped_entity_ids: list[str] = field(default_factory=list, repr=False)


async def entry_ids_of_memory(
    runtime: GraphRuntime, *, organization_id: str, raw_memory_id: str
) -> list[str]:
    """The graph entries made from a memory, whoever may open them."""
    rows = content_client.normalize_records(
        await runtime.client.execute_query(
            "SELECT uuid FROM entity WITH INDEX idx_entity_raw_memory "
            "WHERE group_id = $group_id AND attributes.raw_memory_id = $raw_memory_id "
            "ORDER BY uuid LIMIT $limit;",
            group_id=organization_id,
            raw_memory_id=raw_memory_id,
            limit=_PAGE_SIZE,
        )
    )
    return [str(row["uuid"]) for row in rows]


async def _graph_descendant_ids(
    runtime: GraphRuntime,
    *,
    organization_id: str,
    raw_ids: Sequence[str],
    graph_ids: Sequence[str],
    lookup_failures: set[str] | None = None,
) -> AsyncIterator[str]:
    # Separate predicates keep each lookup index-served. Combining the
    # provenance and projection arms with OR causes a table scan.
    lookups = (
        ("raw_source_ids.*", "idx_entity_raw_sources", "CONTAINSANY", raw_ids, False),
        ("review_capture_id", "idx_entity_review_capture", "IN", raw_ids, False),
        ("raw_memory_id", "idx_entity_raw_memory", "IN", raw_ids, False),
        ("parent_entity_id", "idx_entity_projection_parent", "IN", graph_ids, True),
        ("source_entity_id", "idx_entity_projection_source", "IN", graph_ids, True),
    )
    for attribute, index, operator, values, projection in lookups:
        for batch in content_client.value_batches(values):
            cursor = ""
            try:
                while True:
                    projection_filter = (
                        " AND attributes.projection_kind IS NOT NONE" if projection else ""
                    )
                    rows = content_client.normalize_records(
                        await runtime.client.execute_query(
                            f"SELECT uuid FROM entity WITH INDEX {index} "
                            "WHERE group_id = $group_id AND uuid > $cursor "
                            f"AND attributes.{attribute} {operator} $source_ids"
                            f"{projection_filter} ORDER BY uuid LIMIT $limit;",
                            group_id=organization_id,
                            cursor=cursor,
                            source_ids=batch,
                            limit=_PAGE_SIZE,
                        )
                    )
                    for row in rows:
                        yield str(row["uuid"])
                    if len(rows) < _PAGE_SIZE:
                        break
                    cursor = str(rows[-1]["uuid"])
            except Exception as exc:
                if lookup_failures is None:
                    raise
                _failed_lookup(lookup_failures, index, exc)


def _failed_lookup(failures: set[str], index: str, exc: Exception) -> None:
    failures.add(index)
    log.warning(
        "memory_correction_lineage_lookup_failed", index=index, error_type=type(exc).__name__
    )


async def _raw_descendant_ids(
    *, organization_id: str, source_ids: Sequence[str], lookup_failures: set[str]
) -> AsyncIterator[str]:
    index = "idx_raw_captures_source_lineage"
    if not source_ids:
        return
    try:
        async with content_client.surreal_content_client() as client:
            for batch in content_client.value_batches(source_ids):
                cursor = ""
                try:
                    while True:
                        rows = await content_client.select_many(
                            client,
                            "SELECT uuid FROM raw_captures WITH INDEX idx_raw_captures_source_lineage "
                            "WHERE organization_id = $organization_id AND uuid > $cursor "
                            "AND metadata.raw_source_ids.* CONTAINSANY $source_ids "
                            "ORDER BY uuid LIMIT $limit;",
                            organization_id=organization_id,
                            cursor=cursor,
                            source_ids=batch,
                            limit=_PAGE_SIZE,
                        )
                        for row in rows:
                            yield str(row["uuid"])
                        if len(rows) < _PAGE_SIZE:
                            break
                        cursor = str(rows[-1]["uuid"])
                except Exception as exc:
                    _failed_lookup(lookup_failures, index, exc)
    except Exception as exc:
        _failed_lookup(lookup_failures, index, exc)


async def discover_source_correction_descendants(
    runtime: GraphRuntime,
    *,
    organization_id: str,
    source_id: str,
    entity_ids: Sequence[str] = (),
) -> CorrectionPropagation:
    """Read the same indexed lineage as propagation without mutating any row."""
    receipt = CorrectionPropagation()
    seen_raw = {source_id}
    seen_graph = set(entity_ids)
    receipt.entity_ids.extend(dict.fromkeys(entity_ids))
    raw_frontier = [source_id]
    graph_frontier = list(dict.fromkeys(entity_ids))
    failures: set[str] = set()
    while raw_frontier or graph_frontier:
        next_raw: list[str] = []
        next_graph: list[str] = []
        async for memory_id in _raw_descendant_ids(
            organization_id=organization_id,
            source_ids=raw_frontier,
            lookup_failures=failures,
        ):
            if memory_id not in seen_raw:
                seen_raw.add(memory_id)
                receipt.raw_memory_ids.append(memory_id)
                next_raw.append(memory_id)
        async for entity_id in _graph_descendant_ids(
            runtime,
            organization_id=organization_id,
            raw_ids=raw_frontier,
            graph_ids=graph_frontier,
            lookup_failures=failures,
        ):
            if entity_id not in seen_graph:
                seen_graph.add(entity_id)
                receipt.entity_ids.append(entity_id)
                next_graph.append(entity_id)
        raw_frontier = next_raw
        graph_frontier = next_graph
    receipt.complete = not failures
    return receipt


async def _current_memories(
    client: SurrealGraphClient,
    organization_id: str,
    names: Mapping[str, Entity],
    others: Mapping[str, list[str]],
) -> dict[str, list[Entity]]:
    """The newest current memories of its scope, for each of these names that is hidden.

    The first few candidates usually have one. Only a name without any goes on
    to the older ones, more at a time.
    """
    manager = EntityManager(client, group_id=organization_id)
    found: dict[str, list[Entity]] = {}
    unchecked, waiting, size = dict(names), dict(others), _MEMORIES_ASKED
    while waiting:
        asked = dict.fromkeys(chain.from_iterable(ids[:size] for ids in waiting.values()))
        entries = await manager.get_many(list(asked), include_embeddings=False)
        current = await available_capture_projection_rows(
            organization_id,
            unchecked | {entry.id: entry for entry in entries},
            graph_client=client,
            strict=True,
        )
        for name in waiting.keys() - current.keys():
            scope = _projection_identity_scope(names[name])
            found[name] = [
                current[entry]
                for entry in waiting[name][:size]
                if entry in current and _projection_identity_scope(current[entry]) == scope
            ]
        waiting = {
            name: ids[size:]
            for name, ids in waiting.items()
            if found.get(name) == [] and ids[size:]
        }
        unchecked, size = {}, size * 4
    return found


async def _delete_what_quotes_older_texts(
    client: SurrealGraphClient, organization_id: str, entry_ids: Sequence[str]
) -> None:
    """Delete what was drawn from texts that these entries don't have any more.

    Nobody is shown those rows. But a search reads only so many rows, and with
    every edit there would be more that take a place in it. One that somebody hid
    stays, so that it is still hidden if a text of the entry has it again.
    """
    manager = EntityManager(client, group_id=organization_id)
    for entry in await manager.get_many(entry_ids, include_embeddings=False):
        rows = await client.execute_query(
            "SELECT * OMIT name_embedding FROM entity WITH INDEX idx_entity_projection_source "
            "WHERE group_id = $group_id AND attributes.source_entity_id = $entry "
            "AND attributes.category IN ['memory_projection', 'memory_fact_projection'];",
            group_id=organization_id,
            entry=entry.id,
        )
        outdated = [
            row
            for row in entities_from_rows(normalize_graph_records(rows))
            if quotes_older_text(row.metadata, entry.metadata)
            and not graph_metadata_retired({**row.metadata, CORRECTION_BLOCKERS_KEY: None})
        ]
        await manager.delete_outdated(entry.id, outdated)


async def redraw_shared_names(
    client: SurrealGraphClient,
    organization_id: str,
    left: Sequence[str],
    *,
    draw: Callable[[str, Sequence[Entity]], Awaitable[bool]] | None = None,
    limit: int | None = None,
) -> bool:
    """Have the names that these entries leave behind drawn from other memories.

    A name has one row in its scope, which quotes the first memory that has it
    and goes with that one. If another memory mentions it as well, the usual
    job writes the row again from there. A job gets 25 of those memories at
    most, and it draws a name only from a memory of the same scope. What only
    quotes an older text of these entries is deleted first. ``draw`` does the
    job's work where no worker takes jobs.

    The change that made the entries leave is stored by now, so a failure here
    is only logged and answered with False. The names come back with the next
    memory that says them, or when a correction asks again.
    """
    limit = limit or _NAMES_REDRAWN
    try:
        await _delete_what_quotes_older_texts(client, organization_id, left)
        rows: list[dict[str, Any]] = []
        for batch in content_client.value_batches(dict.fromkeys(left)):
            rows += normalize_graph_records(
                await client.execute_query(
                    "SELECT * OMIT name_embedding FROM entity "
                    "WITH INDEX idx_entity_projection_source WHERE group_id = $group_id "
                    "AND attributes.source_entity_id IN $left "
                    "AND attributes.category = 'memory_projection' LIMIT $limit;",
                    group_id=organization_id,
                    left=batch,
                    limit=limit,
                )
            )
        names = {name.id: name for name in entities_from_rows(rows[:limit])}
        if not names:
            return True
        links, clumps = clumped(
            "SELECT source_id, target_id, created_at, "
            f"in.attributes.{CORRECTION_BLOCKERS_KEY} AS {CORRECTION_BLOCKERS_KEY} "
            "FROM relates_to WHERE target_id IN $names AND name = 'MENTIONS' "
            "AND group_id = $group_id AND attributes.auto_projected = true",
            "names",
            list(names),
        )
        mentions = normalize_graph_records(
            await client.execute_query(f"RETURN {links};", group_id=organization_id, **clumps)
        )
        others: dict[str, list[str]] = {}
        for link in sorted(mentions, key=lambda link: str(link["created_at"]), reverse=True):
            if not correction_blocked(link):
                others.setdefault(str(link["target_id"]), []).append(str(link["source_id"]))
        able = await _current_memories(client, organization_id, names, others)
        chosen: dict[str, Entity] = {}
        # The names with the fewest memories choose first, and others join them.
        for entries in sorted(able.values(), key=len):
            if entries and chosen.keys().isdisjoint(entry.id for entry in entries):
                chosen[entries[0].id] = entries[0]
        # The usual job doesn't find a name that a model found.
        from_model = {
            entry.id
            for name, entries in able.items()
            if names[name].metadata.get("projection_extractor") == "llm"
            for entry in entries
        }
        await queue_extraction(
            organization_id, [entry for own, entry in chosen.items() if own in from_model]
        )
        return await (draw or queue_projection)(organization_id, list(chosen.values()))
    except Exception as exc:
        log.warning("shared_names_not_redrawn", error_type=type(exc).__name__)
        return False


async def forget_undone_edits(runtime: GraphRuntime, restored: Sequence[str]) -> None:
    """Take away what quotes a later text of these entries than the one they have.

    A restore that writes over entries puts an earlier text back and deletes nothing.
    A name that a newer entry mentions as well is drawn from there. That is done
    here, because a restore can run without the server.
    """
    organization_id = runtime.client.group_id
    since = f"attributes.{TEXT_CHANGED_AT_KEY} AS since"
    links: list[str] = []
    entries: set[str] = set()
    for batch in content_client.value_batches(dict.fromkeys(restored)):
        now, clumps = clumped(
            f"SELECT uuid AS entry, {since} FROM entity WHERE uuid IN $entries",
            "entries",
            batch,
        )
        rows, _ = clumped(
            f"SELECT attributes.source_entity_id AS entry, {since} FROM entity "
            "WITH INDEX idx_entity_projection_source "
            "WHERE group_id = $group_id AND attributes.source_entity_id IN $entries "
            "AND attributes.category IN ['memory_projection', 'memory_fact_projection']",
            "entries",
            batch,
        )
        drawn, _ = clumped(
            f"SELECT uuid, source_id AS entry, {since} FROM relates_to "
            "WHERE source_id IN $entries AND attributes.auto_projected = true",
            "entries",
            batch,
        )
        found = await runtime.client.execute_query(
            f"RETURN {{ now: {now}, rows: {rows}, links: {drawn} }};",
            group_id=organization_id,
            **clumps,
        )
        [stored] = cast("list[dict[str, Any]]", normalize_graph_records(found))
        has = {row["entry"]: row.get("since") for row in stored["now"]}
        later = [
            row
            for row in (*stored["rows"], *stored["links"])
            if row["entry"] in has and row.get("since") != has[row["entry"]]
        ]
        entries |= {str(row["entry"]) for row in later}
        links += [str(row["uuid"]) for row in later if "uuid" in row]
    await runtime.relationship_manager.delete_bulk(links)

    async def draw(organization_id: str, others: Sequence[Entity]) -> bool:
        # The vectors come from the server, like those of the restored rows.
        drawn = await project_memory_entities(
            entity_manager=runtime.entity_manager,
            relationship_manager=runtime.relationship_manager,
            sources=others,
            group_id=organization_id,
            generate_embeddings=False,
        )
        return not drawn.errors

    done = [
        await redraw_shared_names(
            runtime.client, organization_id, group, draw=draw, limit=_NAMES_REDRAWN * len(group)
        )
        for group in batched(sorted(entries), _ENTRIES_REDRAWN, strict=False)
    ]
    if not all(done):
        raise RuntimeError("the names that other entries mention as well were not drawn again")


async def redraw_edited_entry(runtime: GraphRuntime, entry: Entity) -> None:
    """Draw the names and facts of an entry again whose own title or text was edited.

    Nobody is shown those from before the edit any more. The links to them quote
    the old text, so they go now.
    """
    try:
        await runtime.relationship_manager.delete_drawn_from([entry.id])
    except Exception as exc:
        log.warning("edited_entry_links_stay", entity_id=entry.id, error_type=type(exc).__name__)
    organization_id = runtime.client.group_id
    await redraw_shared_names(runtime.client, organization_id, [entry.id])
    await queue_projection(organization_id, [entry])
    await queue_extraction(organization_id, [entry])


async def propagate_source_correction(
    runtime: GraphRuntime | None,
    *,
    memory: content_models.RawMemory,
    principal_id: str | None,
    accessible_projects: Iterable[str] | None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    declared_entity_ids: Sequence[str] = (),
    projected_entity_ids: Sequence[str] = (),
) -> CorrectionPropagation:
    """Walk canonical capture IDs and projection links with one clock per root.

    Each row is read and written with a revision check. A conflicting writer
    causes a fresh merge, so different source corrections cannot erase one
    another. The walk has a page size, but no total row or depth ceiling.

    The caller authorizes the source correction and any declared target IDs.
    Server-discovered descendants inherit that correction even when private;
    the caller's read authority controls which IDs the receipt may disclose.
    """
    receipt = CorrectionPropagation(complete=runtime is not None)
    try:
        event = correction_event(
            memory,
            blocking=not raw_memory_lifecycle_recallable(memory, include_source_corrections=False),
        )
    except ValueError:
        return CorrectionPropagation(complete=False)
    projects = None if accessible_projects is None else tuple(accessible_projects)
    teams = None if accessible_teams is None else tuple(accessible_teams)
    delegations = None if accessible_delegations is None else tuple(accessible_delegations)
    grants = None if allowed_memory_scope_keys is None else frozenset(allowed_memory_scope_keys)
    seen_raw = {memory.id}
    seen_graph: set[str] = set()
    raw_frontier = [memory.id]
    graph_frontier: list[str] = list(projected_entity_ids)
    left: list[str] = []
    due_facts: list[Entity] = []
    # Direct projections also contain source-era text. The flat source stamp
    # alone cannot retire an old copy after a content revision.
    seeds = list(dict.fromkeys([*projected_entity_ids, *declared_entity_ids]))

    def failed_row(kind: str, exc: Exception) -> None:
        receipt.complete = False
        log.warning(
            "memory_correction_lineage_row_failed",
            source_id=memory.id,
            row_kind=kind,
            error_type=type(exc).__name__,
        )

    def names_another(row: Entity) -> bool:
        captures = _capture_ids(row.metadata)
        return bool(captures) and memory.id not in captures

    def entry_taken_over(row: Entity) -> bool:
        """Whether a save gave an entry another memory since this walk found it."""
        return row.id in projected_entity_ids and not _projection_row(row) and names_another(row)

    async def taken_over(graph: GraphRuntime, row: Entity) -> bool:
        """Whether a row holds no text of this memory, because a save took its entry over.

        A passage, a fact or a name can name fewer memories than the entry that
        it was made from, so that is asked as well.
        """
        if not _projection_row(row):
            return entry_taken_over(row)
        if not names_another(row):
            return False
        entries = await graph.entity_manager.get_many(
            sorted(_parent_ids(row)), include_embeddings=False
        )
        return bool(entries) and all(map(entry_taken_over, entries))

    async def stamp_graph(entity_id: str) -> bool | None:
        if runtime is None:
            return None
        while True:
            try:
                row = await runtime.entity_manager.get(entity_id)
            except EntityNotFoundError:
                # The same correction can be finished by the server meanwhile, and a
                # new text that is cut into fewer passages leaves some of them out.
                return None
            if row is None or row.observed_revision is None:
                receipt.complete = False
                return None
            if await taken_over(runtime, row):
                return None
            if not _projection_row(row):
                left.append(row.id)
            readable = memory_metadata_read_allowed(
                row.metadata,
                principal_id=principal_id,
                row_author_id=getattr(row, "created_by", None),
                private_scope_granted=private_scope_granted_for(grants, principal_id=principal_id),
                allowed_memory_scope_keys=grants,
                accessible_projects=projects,
                accessible_teams=teams,
                accessible_delegations=delegations,
                row_project_id=memory_row_project_id(
                    row.metadata,
                    entity_type=str(getattr(row, "entity_type", "") or ""),
                    entity_id=str(getattr(row, "id", "") or ""),
                ),
            )
            if readable:
                leave_behind(receipt.left_behind, row, memory, event, reviser=principal_id)
            metadata = merge_source_correction(row.metadata, event)
            patch: dict[str, object] = {CORRECTION_BLOCKERS_KEY: metadata[CORRECTION_BLOCKERS_KEY]}
            if row.metadata.get("raw_memory_id") == memory.id and row.metadata.get(
                RECONCILE_PENDING_KEY
            ):
                # Reading this capture can clear only its own pending check.
                # A second parent may still be unresolved on the same row.
                resolved = pending_patch(row.metadata, {}, authority=f"capture:{memory.id}")
                if RECONCILE_PENDING_KEY in resolved:
                    patch[RECONCILE_PENDING_KEY] = resolved[RECONCILE_PENDING_KEY]
            blocked = correction_blocked(metadata)
            if metadata == row.metadata and RECONCILE_PENDING_KEY not in patch:
                if row.metadata.get(FACTS_DUE) and not blocked:
                    due_facts.append(row)
                return readable
            if (
                correction_blocked(row.metadata)
                and not blocked
                and row.entity_type in PROJECTABLE_ENTITY_TYPES
            ):
                # A name can quote another memory by now, and that one can have left as well.
                patch[FACTS_DUE] = event.revision
            try:
                updated = await runtime.entity_manager.update(
                    entity_id,
                    {"metadata": patch},
                    expected_revision=row.observed_revision,
                    replace_metadata_keys=tuple(patch),
                )
                if updated is None:
                    receipt.complete = False
                    return None
                if updated.metadata.get(FACTS_DUE) and not blocked:
                    due_facts.append(updated)
                return readable
            except RevisionConflictError:
                continue

    async def stamp_raw(memory_id: str) -> bool | None:
        while True:
            row = await get_raw_memory(organization_id=memory.organization_id, memory_id=memory_id)
            if row is None:
                receipt.complete = False
                return None
            if row.observed_revision is None:
                receipt.complete = False
                return None
            readable = _authorize_share_source_read(
                memory=row,
                principal_id=principal_id,
                accessible_projects=projects,
                accessible_teams=teams,
                accessible_delegations=delegations,
                allowed_memory_scope_keys=grants,
            ).allowed
            metadata = merge_source_correction(row.metadata, event)
            if metadata == row.metadata:
                return readable
            try:
                await save_raw_memory(
                    replace(row, metadata=metadata), expected_revision=row.observed_revision
                )
                return readable
            except RevisionConflictError:
                continue

    followed: dict[str, Entity] = {}
    if runtime is not None:
        try:
            for entity in await follow_revised_text(
                runtime, memory=memory, entity_ids=projected_entity_ids, reviser=principal_id
            ):
                followed[entity.id] = entity
        except Exception as exc:
            # The walk still keeps the old text from everybody.
            failed_row("entity", exc)

    try:
        while raw_frontier or graph_frontier or seeds:
            next_raw: list[str] = []
            next_graph: list[str] = []
            lookup_failures: set[str] = set()
            async for memory_id in _raw_descendant_ids(
                organization_id=memory.organization_id,
                source_ids=raw_frontier,
                lookup_failures=lookup_failures,
            ):
                if memory_id not in seen_raw:
                    seen_raw.add(memory_id)
                    try:
                        applied = await stamp_raw(memory_id)
                    except Exception as exc:
                        failed_row("capture", exc)
                        applied = None
                    if applied:
                        receipt.raw_memory_ids.append(memory_id)
                    next_raw.append(memory_id)
            if runtime is not None:
                async for entity_id in _graph_descendant_ids(
                    runtime,
                    organization_id=memory.organization_id,
                    raw_ids=raw_frontier,
                    graph_ids=graph_frontier,
                    lookup_failures=lookup_failures,
                ):
                    seeds.append(entity_id)
            if lookup_failures:
                receipt.complete = False
            for entity_id in seeds:
                if entity_id not in seen_graph:
                    seen_graph.add(entity_id)
                    try:
                        applied = await stamp_graph(entity_id)
                    except Exception as exc:
                        failed_row("entity", exc)
                        applied = None
                    if applied is not None:
                        receipt.stamped_entity_ids.append(entity_id)
                    if applied:
                        receipt.entity_ids.append(entity_id)
                    next_graph.append(entity_id)
            raw_frontier, graph_frontier, seeds = next_raw, next_graph, []
    except Exception as exc:
        receipt.complete = False
        log.warning(
            "memory_correction_lineage_incomplete",
            source_id=memory.id,
            error_type=type(exc).__name__,
        )
    if runtime is None:
        return receipt
    if left and not await redraw_shared_names(runtime.client, memory.organization_id, left):
        receipt.complete = False
    # After the walk, which stamps the passages of the old text that this retires.
    # An entry whose passages failed at an earlier correction gets them here too.
    for entity_id in projected_entity_ids if event.content_revision else ():
        try:
            entity = followed.get(entity_id)
            if entity is None:
                try:
                    entity = await runtime.entity_manager.get(entity_id)
                except EntityNotFoundError:
                    # A passage of an entry above, whose new text is cut into fewer.
                    continue
                if not await lacks_passages(runtime, entity, memory, reviser=principal_id):
                    continue
                noted = entity.id in {entry.id for entry in due_facts}
                if not noted and not await queue_facts(runtime, [entity]):
                    # Without a note, only the missing passages tell the next try
                    # what is still owed, so they wait for the queue.
                    receipt.complete = False
                    continue
            if not await make_passages(runtime, entity):
                receipt.complete = False
        except Exception as exc:
            failed_row("entity", exc)
    try:
        if due_facts and not await queue_facts(runtime, due_facts):
            receipt.complete = False
    except Exception as exc:
        failed_row("entity", exc)
    await queue_extraction(memory.organization_id, list(followed.values()))
    return receipt
