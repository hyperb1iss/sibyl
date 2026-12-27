"""Read-only lifecycle checks for graph rows backed by canonical captures."""

from __future__ import annotations

import re
from collections.abc import Mapping, Set
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import Any

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.memory_pipeline.lifecycle import (
    graph_metadata_recallable,
    graph_metadata_retired,
    memory_lifecycle_state,
    raw_memory_lifecycle_recallable,
)
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.memory_pipeline.source_lifecycle import (
    SOURCE_BINDINGS_KEY,
    correction_event,
    declared_source_ids,
    made_from_replaced_text,
    merge_source_correction,
)
from sibyl_core.models.entities import Entity
from sibyl_core.models.reflection import MemoryLifecycleState
from sibyl_core.services import content_client, content_models
from sibyl_core.services.content_raw_persistence import texts_taken_back
from sibyl_core.services.graph_compute import compute_rows
from sibyl_core.services.graph_read_validation import entity_evidence_values
from sibyl_core.services.graph_visibility import GraphRowReader
from sibyl_core.services.memory_expiry import capture_ran_out
from sibyl_core.services.memory_source_validation import _stored_source_ids

log = structlog.get_logger()


class SourceLookupError(RuntimeError):
    """What a graph row was made from couldn't be looked up, so nobody knows who may read it."""


_LOOKED_UP = {
    "graph_capture_lifecycle_lookup_failed": "raw captures",
    "graph_parent_lookup_failed": "the memories that others were taken from",
    "graph_publication_proof_failed": "the records of what rows were made from",
}


def _lookup_failed(event: str, error: Exception, *, strict: bool, **dependents: int) -> None:
    """Log a lookup that failed, and pass it on to a caller that can't go on without it."""
    if isinstance(error, SourceLookupError):
        raise error
    log.warning(event, **dependents, error_type=type(error).__name__)
    if strict:
        reason = f"{type(error).__name__}: {error}"
        raise SourceLookupError(f"looking up {_LOOKED_UP[event]} failed ({reason})") from error


def _capture_ids(metadata: Mapping[str, object]) -> set[str]:
    if not isinstance(metadata, Mapping):
        raise ValueError("capture metadata must be a mapping")
    bindings = metadata.get(SOURCE_BINDINGS_KEY)
    if bindings is None:
        bindings = {}
    if not isinstance(bindings, Mapping):
        raise ValueError("source bindings must be a mapping")
    ids = {
        identifier
        for identifier in declared_source_ids(metadata)
        if not re.fullmatch(r"reflection:input:[0-9a-f]{16}", identifier)
    }
    for identifier, revision in bindings.items():
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("source binding id is invalid")
        if type(revision) is not int or revision < 0:
            raise ValueError("source binding revision is invalid")
        if not re.fullmatch(r"reflection:input:[0-9a-f]{16}", identifier):
            ids.add(identifier)
    canonical_id = metadata.get("raw_memory_id")
    if canonical_id is not None:
        if not isinstance(canonical_id, str) or not canonical_id.strip():
            raise ValueError("canonical capture id is invalid")
        ids.add(canonical_id)
    return ids


def origin_of(row: Any) -> dict[str, Any]:
    """The metadata that gives a row made from ``row``'s text the same origin.

    Without it that text would be open to people who can't open the row it was
    taken from, and would stay when the captures behind it are taken back.
    """
    metadata = getattr(row, "metadata", None) or {}
    origin = {
        "raw_source_ids": sorted(_capture_ids(metadata)),
        SOURCE_BINDINGS_KEY: dict(metadata.get(SOURCE_BINDINGS_KEY) or {}),
        "parent_entity_id": next(iter(_parent_ids(row)), None),
    }
    return {key: value for key, value in origin.items() if value}


async def available_capture_projection_rows[T](
    organization_id: str,
    rows: Mapping[str, T],
    *,
    graph_client=None,
    reader: GraphRowReader | None = None,
    read=None,
    strict: bool = False,
    ran_out: set[str] | None = None,
) -> dict[str, T]:
    """Apply current source verdicts virtually without updating rows or bindings.

    Canonical capture IDs are exact identities, never source grouping keys.
    Batch loads share roots across rows and walk retained capture ancestry.
    Lookup failures exclude dependent rows while unrelated rows remain readable.
    With ``strict`` they raise SourceLookupError instead, for a caller that
    takes a row's absence as a fact about the row.
    A ``reader`` gets the rows that they could open: what a row was made from
    has to be theirs to read, and its own project has to be open to them too.
    With ``ran_out`` a row also counts when only its own retirement or that of
    a source keeps it from them, as long as nothing in it was taken back. The
    set receives those that ran out, or that were made from something that did.
    Source bindings describe observed content, never audience authority.
    Audience expansion requires a verified protected publication association.
    """
    retired = ran_out is not None
    if read is not None:
        read._check_org(organization_id)
        await read.record_entities([row for row in rows.values() if isinstance(row, Entity)])
    candidates, dependent_ids = await compute_rows(len(rows), _dependent_rows, rows)
    verdicts = (
        await _publication_verdicts(
            organization_id,
            {identifier: candidates[identifier] for identifier in dependent_ids},
            graph_client=graph_client,
            read=read,
            strict=strict,
        )
        if dependent_ids
        else {}
    )
    available: dict[str, T] = {
        identifier: row
        for identifier, row in candidates.items()
        if verdicts.get(identifier) is True and _openable(row, reader, retired=retired)
    }
    # Protected publications use their typed durable observations. Legacy
    # metadata supplies ancestry only when no protected association exists.
    legacy_rows = {
        identifier: row
        for identifier, row in candidates.items()
        if verdicts.get(identifier) is None
    }
    # A publication can't be proven any more once a source of it was retired.
    # Its readers never had to be the source's, so those aren't compared.
    unproven = {
        identifier: row
        for identifier, row in candidates.items()
        if retired and verdicts.get(identifier) is False and _openable(row, reader, retired=True)
    }
    walked = legacy_rows | unproven
    graph_rows, parents = await _graph_ancestry(
        organization_id,
        walked,
        graph_client,
        refresh_ids=dependent_ids & walked.keys(),
        read=read,
        strict=strict,
    )
    references: dict[str, set[str]] = await compute_rows(
        len(legacy_rows),
        _legacy_references,
        organization_id,
        legacy_rows,
        parents,
        graph_rows,
        dependent_ids,
        reader,
        retired,
    )
    unproven_references = _legacy_references(
        organization_id, unproven, parents, graph_rows, dependent_ids, None, retired
    )
    if read is not None:
        for identifier, roots in references.items():
            read.depend_on(
                SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, identifier),
                [SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, root) for root in roots],
            )
    frontier = set().union(*references.values(), *unproven_references.values())
    captures: dict[str, content_models.RawMemory | None] = {}
    dependencies: dict[str, set[str]] = {}
    while frontier:
        requested = frontier - captures.keys()
        if not requested:
            break
        captures.update(dict.fromkeys(requested))
        try:
            async with AsyncExitStack() as stack:
                client = None
                execute_query = read.content_execute_query if read is not None else None
                if execute_query is None:
                    client = await stack.enter_async_context(
                        content_client.surreal_content_client()
                    )
                    execute_query = client.execute_query
                for batch in content_client.value_batches(
                    sorted(requested), batch_size=content_client.ID_LOOKUP_BATCH_SIZE
                ):
                    try:
                        # An organization equality beside `uuid IN` makes the
                        # 3.x planner walk the whole organization through its
                        # org index and filter the ids in memory. The uuid
                        # index alone serves one point lookup per id (uuid is
                        # unique table-wide); the organization is verified on
                        # the returned rows below.
                        query = (
                            "SELECT * OMIT raw_content, embedding FROM raw_captures "
                            "WHERE uuid IN $source_ids;"
                        )
                        if client is not None:
                            records = await content_client.select_many(
                                client, query, source_ids=batch
                            )
                        else:
                            result = await execute_query(query, source_ids=batch)
                            error = content_client.query_error(result)
                            if error is not None:
                                raise RuntimeError(error)
                            records = content_client.normalize_records(result)
                        gone = await texts_taken_back(
                            organization_id,
                            {
                                str(record.get("uuid")): content_models.coerce_dict(
                                    record.get("metadata")
                                )
                                for record in records
                            },
                        )
                    except Exception as exc:
                        _lookup_failed(
                            "graph_capture_lifecycle_lookup_failed",
                            exc,
                            strict=strict,
                            dependent_capture_count=len(batch),
                        )
                        continue
                    for record in records:
                        try:
                            memory = content_models.raw_memory_from_record(record)
                            if (
                                memory.id not in requested - gone
                                or memory.organization_id != organization_id
                                or memory.observed_revision is None
                            ):
                                continue
                            dependencies[memory.id] = _stored_source_ids(memory)
                            captures[memory.id] = memory
                            if read is not None:
                                read.record_capture(memory)
                                read.depend_on(
                                    SourceIdentity(
                                        organization_id, SourceKind.RAW_CAPTURE, memory.id
                                    ),
                                    [
                                        SourceIdentity(
                                            organization_id, SourceKind.RAW_CAPTURE, source_id
                                        )
                                        for source_id in dependencies[memory.id]
                                    ],
                                )
                        except (TypeError, ValueError):
                            continue
        except Exception as exc:
            _lookup_failed(
                "graph_capture_lifecycle_lookup_failed",
                exc,
                strict=strict,
                dependent_capture_count=len(requested),
            )
        frontier = set().union(*(dependencies.get(key, set()) for key in requested))
    available.update(
        await compute_rows(
            len(references),
            _capture_available_rows,
            references,
            legacy_rows,
            dependencies,
            captures,
            reader,
            retired,
        )
    )
    if unproven_references:
        found = (unproven_references, unproven, dependencies, captures, None)
        # One whose sources are all current is unproven for another reason.
        current = _capture_available_rows(*found)
        available |= {
            identifier: row
            for identifier, row in _capture_available_rows(*found, retired=True).items()
            if identifier not in current
        }
    if ran_out is not None:
        roots = references | unproven_references
        for identifier in available.keys() & roots.keys():
            behind = [
                *(graph_rows[row] for row in _ancestry(identifier, parents, graph_rows)),
                *(
                    captures[key]
                    for key in _capture_ancestry(roots[identifier], dependencies, captures)
                ),
            ]
            if any(capture_ran_out(getattr(each, "metadata", None) or {}) for each in behind):
                ran_out.add(identifier)
    return available


def _stands(metadata: Mapping[str, object], *, review_state: str = "pending") -> bool:
    """Whether a row or a capture still says that it was right, retired or not.

    What is hidden, out of date or replaced does, and so does what ran out.
    What somebody deleted or marked wrong doesn't, nor what waits for its own
    work to finish, because nobody has it yet.
    """
    state = memory_lifecycle_state(metadata, review_state=review_state)
    if state == MemoryLifecycleState.DELETED.value or metadata.get("wrong_at"):
        return False
    return graph_metadata_recallable(metadata) or graph_metadata_retired(metadata)


def _openable(row: Any, reader: GraphRowReader | None, *, retired: bool) -> bool:
    """Whether a row's own state and audience let this reader have it."""
    metadata = getattr(row, "metadata", None) or {}
    if retired:
        return _stands(metadata) and (reader is None or reader.could_open(row))
    return graph_metadata_recallable(metadata) and (reader is None or reader.may_open(row))


def _dependent_rows(rows: Mapping[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """The rows with readable metadata, and those whose availability rests on a source."""
    candidates: dict[str, Any] = {}
    dependent_ids: set[str] = set()
    for identifier, row in rows.items():
        try:
            metadata = getattr(row, "metadata", None)
            metadata = {} if metadata is None else metadata
            if not isinstance(metadata, Mapping):
                raise ValueError("graph metadata must be a mapping")
            if (
                _projection_row(row)
                or _parent_ids(row)
                or _capture_ids(metadata)
                or metadata.get(SOURCE_BINDINGS_KEY)
                or getattr(row, "derivation_required", False)
            ):
                dependent_ids.add(identifier)
            candidates[identifier] = row
        except (TypeError, ValueError):
            continue
    return candidates, dependent_ids


def _legacy_references(
    organization_id: str,
    legacy_rows: Mapping[str, Any],
    parents: Mapping[str, set[str] | None],
    graph_rows: Mapping[str, Any],
    dependent_ids: Set[str],
    reader: GraphRowReader | None,
    retired: bool = False,
) -> dict[str, set[str]]:
    """The capture roots each legacy row's graph ancestry stands on.

    A row whose ancestry is unavailable, unreadable or cyclic is left out, and
    so is a fact, a name or a passage of a text that its entry no longer has.
    """
    # Many rows share a parent, and the reader's rule is the costly part, so
    # each ancestor is judged once per pass.
    usable: dict[str, bool] = {}

    def readable(ancestor: str) -> bool:
        if ancestor not in usable:
            row = graph_rows[ancestor]
            state = _stands if retired else graph_metadata_recallable
            usable[ancestor] = state(getattr(row, "metadata", None) or {}) and (
                reader is None or reader.can_read(row)
            )
        return usable[ancestor]

    references: dict[str, set[str]] = {}
    for identifier in legacy_rows:
        try:
            roots: set[str] = set()
            for ancestor in _ancestry(identifier, parents, graph_rows):
                row = graph_rows[ancestor]
                if not (
                    _openable(row, reader, retired=retired)
                    if ancestor == identifier
                    else getattr(row, "organization_id", None) == organization_id
                    and readable(ancestor)
                ):
                    raise ValueError("graph source is unavailable")
                if not retired and _projection_row(row):
                    entries = [graph_rows.get(parent) for parent in parents[ancestor] or ()]
                    if any(
                        made_from_replaced_text(row.metadata, getattr(entry, "metadata", None))
                        for entry in entries
                    ):
                        raise ValueError("the entry has another text now")
                roots.update(_capture_ids(getattr(row, "metadata", None) or {}))
            if identifier in dependent_ids and not roots and not parents.get(identifier):
                raise ValueError("projection ancestry is unavailable")
            references[identifier] = roots
        except (TypeError, ValueError):
            continue
    return references


def _capture_available_rows(
    references: Mapping[str, set[str]],
    legacy_rows: Mapping[str, Any],
    dependencies: Mapping[str, set[str]],
    captures: Mapping[str, content_models.RawMemory | None],
    reader: GraphRowReader | None,
    retired: bool = False,
) -> dict[str, Any]:
    """The legacy rows whose every capture root is current and readable.

    With ``retired`` the roots only have to stand, and a revised one does.
    """
    available: dict[str, Any] = {}
    for identifier, roots in references.items():
        row = legacy_rows[identifier]
        metadata: dict[str, Any] = dict(getattr(row, "metadata", None) or {})
        try:
            for root in _capture_ancestry(roots, dependencies, captures):
                memory = captures.get(root)
                if memory is None or memory.deleted_at is not None:
                    raise ValueError("capture ancestry is unavailable")
                source = _capture_policy_row(memory)
                if retired:
                    if not _stands(source.metadata, review_state=memory.review_state) or (
                        reader is not None and not reader.can_read(source)
                    ):
                        raise ValueError("capture was taken back or is unreadable")
                    continue
                if reader is not None and not (
                    graph_metadata_recallable(source.metadata) and reader.can_read(source)
                ):
                    raise ValueError("capture source is unreadable")
                event = correction_event(
                    memory,
                    blocking=not raw_memory_lifecycle_recallable(
                        memory, include_source_corrections=False
                    ),
                )
                if event.blocking:
                    raise ValueError("capture is retired")
                metadata = merge_source_correction(metadata, event)
            if retired or graph_metadata_recallable(metadata):
                available[identifier] = row
        except (TypeError, ValueError):
            continue
    return available


async def _publication_verdicts(organization_id, rows, *, graph_client, read, strict=False):
    from sibyl_core.services.graph_derivations import graph_publication_verdicts
    from sibyl_core.services.graph_read_validation import GraphReadValidation

    verdicts: dict[str, bool | None] = dict.fromkeys(rows, False)
    try:
        if read is None:
            read = GraphReadValidation(organization_id)
        read._check_org(organization_id)
        if graph_client is None and read.graph_execute_query is None:
            from sibyl_core.services.graph_runtime import get_surreal_graph_runtime

            graph_client = (await get_surreal_graph_runtime(organization_id)).client
        for batch in content_client.value_batches(sorted(rows)):
            try:
                verdicts.update(
                    await graph_publication_verdicts(
                        organization_id,
                        {identifier: rows[identifier] for identifier in batch},
                        client=graph_client,
                        read=read,
                        strict=strict,
                    )
                )
            except Exception as exc:
                _lookup_failed(
                    "graph_publication_proof_failed",
                    exc,
                    strict=strict,
                    dependent_publication_count=len(batch),
                )
    except Exception as exc:
        _lookup_failed(
            "graph_publication_proof_failed",
            exc,
            strict=strict,
            dependent_publication_count=len(rows),
        )
    return verdicts


def _projection_row(row: Any) -> bool:
    metadata = getattr(row, "metadata", None) or {}
    if not isinstance(metadata, Mapping):
        raise ValueError("graph metadata must be a mapping")
    entity_type = getattr(row, "entity_type", None) or getattr(row, "type", None)
    return bool(metadata.get("projection_kind")) or getattr(entity_type, "value", entity_type) in {
        "passage",
        "memory_fact",
        "proper_noun",
        "action_object",
        "quoted_phrase",
    }


def _parent_ids(row: Any) -> set[str]:
    metadata = getattr(row, "metadata", None) or {}
    if not isinstance(metadata, Mapping):
        raise ValueError("graph metadata must be a mapping")
    ids: set[str] = set()
    keys = ["parent_entity_id"]
    if _projection_row(row):
        keys.append("source_entity_id")
    for key in keys:
        if key not in metadata:
            continue
        identifier = metadata[key]
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("graph parent identity is invalid")
        ids.add(identifier)
    return ids


async def _graph_ancestry(
    organization_id, rows, graph_client, *, refresh_ids, read=None, strict=False
):
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.services.graph_records import entity_from_surreal_row

    if read is not None:
        read._check_org(organization_id)
    execute_query = read.graph_execute_query if read is not None else None
    current = dict(rows)
    parents: dict[str, set[str] | None] = {}
    loaded: set[str] = set()
    frontier = set(rows)
    refresh = set(refresh_ids)
    while frontier:
        for identifier in frontier:
            row = current.get(identifier)
            try:
                parents[identifier] = _parent_ids(row) if row is not None else None
            except (TypeError, ValueError):
                parents[identifier] = None
        requested = (set().union(*(parents[key] or set() for key in frontier)) | refresh) - loaded
        refresh.clear()
        if not requested:
            break
        # Supplied candidates may omit ancestry or predate a policy change.
        # Source-backed rows and their parents use current storage, once per batch.
        loaded.update(requested)
        current.update(dict.fromkeys(requested))
        try:
            if execute_query is None:
                if graph_client is None:
                    from sibyl_core.services.graph_runtime import get_surreal_graph_runtime

                    graph_client = (await get_surreal_graph_runtime(organization_id)).client
                execute_query = graph_client.execute_query
            for batch in content_client.value_batches(sorted(requested)):
                try:
                    # Clumps of 32 stay on idx_entity_uuid; a longer `IN` scans entity.
                    lookup, id_clumps = clumped(
                        "SELECT * OMIT content, embedding, name_embedding, attributes.content "
                        "FROM entity WHERE group_id=$organization_id AND uuid IN $parent_ids",
                        "parent_ids",
                        batch,
                    )
                    records = normalize_records(
                        await execute_query(
                            f"RETURN {lookup};", organization_id=organization_id, **id_clumps
                        )
                    )
                    for record in records:
                        parent = entity_from_surreal_row(record)
                        if (
                            parent.id in requested
                            and parent.organization_id == organization_id
                            and parent.observed_revision is not None
                        ):
                            current[parent.id] = parent
                except Exception as exc:
                    _lookup_failed(
                        "graph_parent_lookup_failed",
                        exc,
                        strict=strict,
                        dependent_parent_count=len(batch),
                    )
        except Exception as exc:
            _lookup_failed(
                "graph_parent_lookup_failed",
                exc,
                strict=strict,
                dependent_parent_count=len(requested),
            )
        frontier = requested
    if read is not None:
        recorded = [(key, row) for key, row in current.items() if isinstance(row, Entity)]
        evidence = await compute_rows(
            len(recorded), entity_evidence_values, [row for _, row in recorded], ancestry=True
        )
        for (identifier, row), row_evidence in zip(recorded, evidence, strict=True):
            read.record_entity_evidence(row, row_evidence, ancestry=True)
            read.depend_on(
                SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, identifier),
                [
                    SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, parent)
                    for parent in parents.get(identifier) or ()
                ],
            )
    return current, parents


def _ancestry(identifier, dependencies, rows):
    # Walk each path explicitly so shared roots are valid and cycles are not.
    visited: set[str] = set()
    active: set[str] = set()
    stack = [(identifier, False)]
    while stack:
        key, leaving = stack.pop()
        if leaving:
            active.remove(key)
            visited.add(key)
            continue
        if key in active:
            raise ValueError("source ancestry is cyclic")
        if key in visited:
            continue
        if rows.get(key) is None or dependencies.get(key) is None:
            raise ValueError("source ancestry is unavailable")
        active.add(key)
        yield key
        stack.append((key, True))
        stack.extend((parent, False) for parent in dependencies[key])


def _capture_ancestry(roots, dependencies, captures):
    seen: set[str] = set()
    for root in roots:
        for identifier in _ancestry(root, dependencies, captures):
            if identifier not in seen:
                seen.add(identifier)
                yield identifier


def _capture_policy_row(memory):
    # Capture columns are authoritative even when graph metadata disagrees.
    return replace(
        memory,
        metadata={
            **memory.metadata,
            "memory_scope": memory.memory_scope,
            "scope_key": memory.scope_key,
            "principal_id": memory.principal_id,
            "project_id": memory.project_id,
            "agent_id": memory.agent_id,
        },
    )
