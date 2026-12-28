"""An organization's graph, proven once and then kept current by what changed.

Drawing the whole graph takes a verdict on every stored row: the row is
current, its parents and captures still stand, its author may still vouch for
it. Reading and proving every row takes many seconds, and a busy organization
writes every few seconds, so a proof that any write throws away is rarely used
twice.

A refresh starts with one digest per stored row, hashed inside the store over
every column except vectors and recall counters. A row whose digest did not
move still holds what was read before. Only rows that moved, and proofs that
stood on a row that moved, are read and settled again. The digest is of the
row itself, so nothing rests on a writer bumping a revision, on an event
arriving, or on which process wrote.

A row is held under the digest its own read returned, not the one listed
before it, so the two always describe the same bytes.

Nothing about a reader is kept here. `ProvenGraph.reader_view` applies the
scope and lifecycle rules to every row, ancestor and capture each time.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.models.entities import Entity, Relationship
from sibyl_core.runtime_ports import RuntimePortUnavailable, get_source_authority_resolver
from sibyl_core.services import content_client
from sibyl_core.services.bookkeeping import CORRECTION_DUE_AT
from sibyl_core.services.content_models import RawMemory, raw_memory_from_record
from sibyl_core.services.content_raw_persistence import taken_back_among
from sibyl_core.services.eval_publication_guards import (
    _publication_references,
    publication_operation,
    unavailable_publication_ids,
)
from sibyl_core.services.graph_capture_availability import (
    _capture_available_rows,
    _dependent_rows,
    _legacy_references,
    _parent_ids,
    _publication_verdicts,
)
from sibyl_core.services.graph_community_models import GraphSnapshot
from sibyl_core.services.graph_compute import compute_rows
from sibyl_core.services.graph_read_availability import _READ_BATCH_SIZE, _each_batch
from sibyl_core.services.graph_read_validation import GraphReadValidation, _affected
from sibyl_core.services.graph_records import (
    _ENTITY_LIST_FIELDS,
    entity_from_surreal_row,
    readable_relationship_from_surreal_row,
)
from sibyl_core.services.graph_visibility import GraphRowReader
from sibyl_core.services.memory_derivations import observation_from_record
from sibyl_core.services.memory_source_validation import _stored_source_ids
from sibyl_core.services.operational_relationships import (
    _snapshot,
    operational_relationship_current,
    operational_relationship_row_verdict,
)
from sibyl_core.services.usage import USAGE_STAMP_FIELDS

log = structlog.get_logger()

# Every column of the tables a proof reads, hashed here or left out by name
# below. The tables are SCHEMAFULL and a test holds both lists to INFO FOR
# TABLE, so a new column cannot be stored without a decision in this file.
DIGEST_COLUMNS: dict[str, tuple[str, ...]] = {
    "entity": (
        "attributes",
        "complexity",
        "content",
        "created_at",
        "created_by",
        "derivation_required",
        "description",
        "entity_type",
        "epic_id",
        "feature",
        "group_id",
        "labels",
        "lifecycle_repair_key",
        "memory_scope",
        "modified_by",
        "name",
        "parent_task_id",
        "priority",
        "project_id",
        "retrieval_keys",
        "retrieval_keys_normalized",
        "revision",
        "status",
        "summary",
        "tags",
        "task_id",
        "updated_at",
    ),
    "relates_to": (
        "attributes",
        "created_at",
        "episodes",
        "expired_at",
        "fact",
        "group_id",
        "in",
        "invalid_at",
        "name",
        "operational_derivation_required",
        "operational_source_binding",
        "out",
        "source_id",
        "target_id",
        "valid_at",
    ),
    "source_states": ("deleted", "generation", "incarnation", "revision"),
    "memory_derivations": (
        "active",
        "authority_ceiling",
        "body_sha256",
        "observations",
        "operational_omission",
        "origin_execution_id",
        "principal_id",
        "validation_binding_json",
        "validation_entity_id",
    ),
    "raw_captures": (
        "agent_id",
        "capture_surface",
        "captured_at",
        "created_at",
        "created_by_user_id",
        "deleted_at",
        "derivation_required",
        "entity_id",
        "entity_type",
        "legacy_content_checkpoint",
        "memory_scope",
        "metadata",
        "principal_id",
        "project_id",
        "provenance",
        "purge_after",
        "raw_content",
        "review_state",
        "revision",
        "scope_key",
        "source_id",
        "tags",
        "title",
    ),
}
# What a digest leaves out: the identity its statement selects by, vectors
# (no proof or drawing reads them), the counters graph_cache_invalidation
# names as bookkeeping, the mark of a correction, and the witness column write
# fences touch.
UNDIGESTED_COLUMNS: dict[str, frozenset[str]] = {
    "entity": frozenset({"uuid", "name_embedding"}) | USAGE_STAMP_FIELDS,
    "relates_to": frozenset({"uuid", "fact_embedding"}),
    "source_states": frozenset(
        {"organization_id", "source_kind", "source_id", "validation_write_witness"}
    ),
    "memory_derivations": frozenset(
        {"organization_id", "target_kind", "target_id", "validation_write_witness"}
    ),
    "raw_captures": frozenset({"uuid", "organization_id", "embedding", CORRECTION_DUE_AT})
    | USAGE_STAMP_FIELDS,
}


def _digest(table: str) -> str:
    return f"crypto::blake3(type::string([{', '.join(DIGEST_COLUMNS[table])}]))"


def _nanos(column: str) -> str:
    return f"(IF {column} != NONE THEN time::nano({column}) ELSE -1 END)"


def _states(kind: SourceKind) -> str:
    return (
        f"SELECT VALUE [source_id, {_digest('source_states')}] FROM source_states"
        f" WHERE organization_id = $org AND source_kind = '{kind.value}'"
    )


def _associations(kind: SourceKind) -> str:
    return (
        f"SELECT VALUE [target_id, {_digest('memory_derivations')}, validation_entity_id,"
        " validation_binding_json != NONE] FROM memory_derivations"
        f" WHERE organization_id = $org AND target_kind = '{kind.value}'"
    )


# Rows carry the timestamps they are listed by, most recently changed first.
_GRAPH_LISTINGS = {
    "entities": (
        f"SELECT VALUE [uuid, {_digest('entity')}, {_nanos('updated_at')},"
        f" {_nanos('created_at')}, retrieval_count ?? 0] FROM entity WHERE group_id = $org"
    ),
    "relationships": (
        f"SELECT VALUE [uuid, {_digest('relates_to')}, {_nanos('created_at')}]"
        " FROM relates_to WHERE group_id = $org"
    ),
    "entity_states": _states(SourceKind.GRAPH_ENTITY),
    "entity_associations": _associations(SourceKind.GRAPH_ENTITY),
}
_CONTENT_LISTINGS = {
    "captures": (
        f"SELECT VALUE [uuid, {_digest('raw_captures')}] FROM raw_captures"
        " WHERE organization_id = $org"
    ),
    "capture_states": _states(SourceKind.RAW_CAPTURE),
    "capture_associations": _associations(SourceKind.RAW_CAPTURE),
    "published": (
        "SELECT VALUE [promoted_entity_id, candidate_id] FROM eval_consolidations"
        " WHERE organization_id = $org"
    ),
}

# The shared list is "* OMIT ...", so the digest goes in front of what it omits.
_ENTITY_ROWS = (
    f"SELECT {_ENTITY_LIST_FIELDS.replace('*', f'*, {_digest("entity")} AS row_digest', 1)}"
    " FROM entity WHERE uuid IN $uuids"
)
_RELATIONSHIP_ROWS = (
    "SELECT *, in.uuid AS source_uuid, out.uuid AS target_uuid,"
    f" {_digest('relates_to')} AS row_digest"
    " OMIT fact_embedding, attributes.fact_embedding, attributes.embedding"
    " FROM relates_to WHERE uuid IN $uuids"
)
_CAPTURE_ROWS = (
    f"SELECT *, {_digest('raw_captures')} AS row_digest OMIT raw_content, embedding"
    " FROM raw_captures WHERE uuid IN $uuids"
)
# One binding proof reads the full rows, ledgers and edges of a batch in one
# statement. On SurrealDB 4.0 part of a statement's cost grows with the square
# of its lookups, so a whole graph in one statement is slower than in batches.
_BINDING_BATCH_SIZE = 128


@dataclass(frozen=True, slots=True)
class GraphDigests:
    """What every stored row a proof can read held at one refresh, by id."""

    entities: Mapping[str, str] = field(default_factory=dict)
    relationships: Mapping[str, str] = field(default_factory=dict)
    entity_states: Mapping[str, str] = field(default_factory=dict)
    entity_associations: Mapping[str, str] = field(default_factory=dict)
    captures: Mapping[str, str] = field(default_factory=dict)
    capture_states: Mapping[str, str] = field(default_factory=dict)
    capture_associations: Mapping[str, str] = field(default_factory=dict)
    # Captures whose publication rests on a validation run. The run itself is
    # not digested, so what stands on these is settled on every refresh.
    validated: frozenset[str] = frozenset()
    # [graph row, capture] for each row a validation or publication names.
    reviewed: frozenset[tuple[str, str]] = frozenset()
    # Every graph row and capture the publication ledger names.
    published: frozenset[str] = frozenset()
    # How often each row was recalled when the digests were read. A recall
    # alone does not move a graph, so these are as old as the last change.
    recalled: Mapping[str, int] = field(default_factory=dict, compare=False)


type _Capture = tuple[RawMemory, set[str]]


@dataclass(frozen=True, eq=False, slots=True)
class ProvenGraph:
    """Every current row of an organization's graph, before any reader's rules.

    Rows carry no bodies or vectors. A refresh returns another of these and
    never changes one, so a cached view can name the graph it was drawn from.
    """

    organization_id: str
    digests: GraphDigests = field(default_factory=GraphDigests)
    entities: Mapping[str, Entity] = field(default_factory=dict)
    relationships: Mapping[str, Relationship] = field(default_factory=dict)
    captures: Mapping[str, _Capture] = field(default_factory=dict)
    # Rows with a stored association, and edges with a source binding, that
    # their sources and their author's current access back up. Only a yes is
    # kept: a no may be a read that failed, so it is asked again every time.
    backed_entities: frozenset[str] = frozenset()
    backed_relationships: frozenset[str] = frozenset()
    dependencies: Mapping[SourceIdentity, frozenset[SourceIdentity]] = field(default_factory=dict)
    authorities: Mapping[str, Any] = field(default_factory=dict)
    unpublished: frozenset[str] = frozenset()
    # Captures that led to a text which was deleted or redacted since.
    taken_back: frozenset[str] = frozenset()

    def reader_view(self, reader: GraphRowReader) -> GraphSnapshot:
        """The nodes and edges a reader may see, most recently changed first.

        A row is drawn when this reader could open it, and every row that it
        descends from and every capture that it stands on is current and theirs
        to read. An edge needs both of its nodes drawn as well.
        """
        candidates, dependent = _dependent_rows(self.entities)
        allowed: dict[str, Entity] = {}
        legacy: dict[str, Entity] = {}
        for identifier, row in candidates.items():
            associated = identifier in self.digests.entity_associations
            if identifier in self.unpublished or (
                (associated or row.derivation_required) and identifier not in self.backed_entities
            ):
                continue
            # A backed association names its own sources, so metadata supplies
            # ancestry only for rows without one, and those are judged with it.
            if not (associated and identifier in dependent):
                legacy[identifier] = row
            elif graph_metadata_recallable(row.metadata) and reader.may_open(row):
                allowed[identifier] = row
        parents: dict[str, set[str] | None] = {}
        for identifier, row in self.entities.items():
            try:
                parents[identifier] = _parent_ids(row)
            except (TypeError, ValueError):
                parents[identifier] = None
        allowed.update(
            _capture_available_rows(
                _legacy_references(
                    self.organization_id, legacy, parents, self.entities, dependent, reader
                ),
                legacy,
                {identifier: sources for identifier, (_, sources) in self.captures.items()},
                {
                    identifier: memory
                    for identifier, (memory, _) in self.captures.items()
                    if identifier not in self.taken_back
                },
                reader,
            )
        )
        entities = [
            allowed[identifier] for identifier in self.digests.entities if identifier in allowed
        ]
        nodes = {row.id: row for row in entities}
        relationships = [
            edge
            for identifier in self.digests.relationships
            if (edge := self.relationships.get(identifier)) is not None
            and edge.source_id in nodes
            and edge.target_id in nodes
            and (edge.operational_source_binding is None or identifier in self.backed_relationships)
            and reader.may_open(edge)
        ]
        fingerprint = hashlib.sha256()
        for rows, digests in (
            (entities, self.digests.entities),
            (relationships, self.digests.relationships),
        ):
            for identifier in sorted(row.id for row in rows):
                fingerprint.update(f"{identifier} {digests[identifier]}\n".encode())
            fingerprint.update(b"\n")
        return GraphSnapshot(
            entities=entities,
            relationships=relationships,
            entity_by_id=nodes,
            fingerprint=fingerprint.hexdigest(),
            recalled={
                identifier: count
                for identifier in nodes
                if (count := self.digests.recalled.get(identifier))
            },
        )


async def refresh_proven_graph(client: Any, held: ProvenGraph) -> ProvenGraph:
    """Bring a proven graph up to date, or return it as it is when nothing moved.

    An empty ProvenGraph is a valid start: every stored row then counts as
    moved, and one build path serves the first load and every later one.
    """
    organization_id = held.organization_id
    read = GraphReadValidation(organization_id)
    async with content_client.surreal_content_client() as content:
        digests, _ = await asyncio.gather(
            _read_digests(client, content, organization_id),
            _resolve_authorities(read, held.authorities),
        )
        (
            (entities, entity_digests),
            (relationships, relationship_digests),
            (captures, capture_digests),
        ) = await asyncio.gather(
            _current_rows(
                client,
                _ENTITY_ROWS,
                _readable_entity,
                held.entities,
                held.digests.entities,
                digests.entities,
            ),
            _current_rows(
                client,
                _RELATIONSHIP_ROWS,
                _readable_relationship,
                held.relationships,
                held.digests.relationships,
                digests.relationships,
            ),
            _current_rows(
                content,
                _CAPTURE_ROWS,
                _readable_capture,
                held.captures,
                held.digests.captures,
                digests.captures,
            ),
        )
    digests = replace(
        digests,
        entities=entity_digests,
        relationships=relationship_digests,
        captures=capture_digests,
    )
    unsettled_entities, unsettled_relationships = await compute_rows(
        len(digests.entities),
        _unsettled,
        held,
        digests,
        entities,
        relationships,
        read.resolved_authorities() != held.authorities,
    )
    verdicts = await _publication_verdicts(
        organization_id, unsettled_entities, graph_client=client, read=read
    )
    backed_relationships = await _backed_relationships(client, unsettled_relationships, read)
    unpublished = await _unpublished(client, digests, entities, read)
    refreshed = ProvenGraph(
        organization_id=organization_id,
        digests=digests,
        entities=entities,
        relationships=relationships,
        captures=captures,
        backed_entities=frozenset(
            (held.backed_entities & digests.entity_associations.keys()) - unsettled_entities.keys()
        )
        | {identifier for identifier, verdict in verdicts.items() if verdict},
        backed_relationships=frozenset(
            (held.backed_relationships & relationships.keys()) - unsettled_relationships.keys()
        )
        | backed_relationships,
        dependencies=_current_dependencies(held, digests, read),
        authorities=read.resolved_authorities(),
        unpublished=unpublished,
        taken_back=await compute_rows(
            len(captures), taken_back_among, {key: memory for key, (memory, _) in captures.items()}
        ),
    )
    if (
        digests == held.digests
        # A row saved again after it was listed is held under its newer digest
        # in its older place, so the order can move while no digest does.
        and list(entity_digests) == list(held.digests.entities)
        and list(relationship_digests) == list(held.digests.relationships)
        and refreshed.backed_entities == held.backed_entities
        and refreshed.backed_relationships == held.backed_relationships
        and refreshed.authorities == held.authorities
        and refreshed.unpublished == held.unpublished
    ):
        return held
    log.info(
        "graph_proof_refreshed",
        org_id=organization_id,
        entity_count=len(entities),
        relationship_count=len(relationships),
        moved_entity_count=sum(held.entities.get(key) is not row for key, row in entities.items()),
        moved_relationship_count=sum(
            held.relationships.get(key) is not row for key, row in relationships.items()
        ),
        settled_entity_count=len(unsettled_entities),
        settled_relationship_count=len(unsettled_relationships),
    )
    return refreshed


async def _read_digests(client: Any, content: Any, organization_id: str) -> GraphDigests:
    async def listing(source: Any, statement: str) -> list[list[Any]]:
        rows = normalize_records(
            await source.execute_query(f"RETURN {{ rows: ({statement}) }};", org=organization_id)
        )
        listed = rows[0].get("rows") if len(rows) == 1 else None
        if not isinstance(listed, list):
            raise RuntimeError("graph digest listing unavailable")
        return listed

    graph_rows, content_rows = await asyncio.gather(
        _each_batch(client, lambda query: listing(client, query), list(_GRAPH_LISTINGS.values())),
        _each_batch(
            content, lambda query: listing(content, query), list(_CONTENT_LISTINGS.values())
        ),
    )
    listings = dict(
        zip([*_GRAPH_LISTINGS, *_CONTENT_LISTINGS], [*graph_rows, *content_rows], strict=True)
    )
    return await compute_rows(sum(map(len, listings.values())), _indexed_digests, listings)


def _indexed_digests(listings: Mapping[str, list[list[Any]]]) -> GraphDigests:
    def by_id(name: str) -> dict[str, str]:
        return {row[0]: row[1] for row in listings[name]}

    def newest_first(name: str, dates: slice) -> dict[str, str]:
        ordered = sorted(listings[name], key=lambda row: (*row[dates], row[0]), reverse=True)
        return {row[0]: row[1] for row in ordered}

    associations = listings["capture_associations"]
    published = listings["published"]
    reviewed = [(entity, capture) for capture, _, entity, _ in associations] + [
        (entity, capture) for entity, capture in published
    ]
    return GraphDigests(
        entities=newest_first("entities", slice(2, 4)),
        relationships=newest_first("relationships", slice(2, 3)),
        entity_states=by_id("entity_states"),
        entity_associations=by_id("entity_associations"),
        captures=by_id("captures"),
        capture_states=by_id("capture_states"),
        capture_associations=by_id("capture_associations"),
        validated=frozenset(row[0] for row in associations if row[3]),
        reviewed=frozenset((entity, capture) for entity, capture in reviewed if entity),
        published=frozenset(identifier for row in published for identifier in row if identifier),
        recalled={row[0]: row[4] for row in listings["entities"] if row[4]},
    )


async def _resolve_authorities(read: GraphReadValidation, principals: Iterable[str]) -> None:
    """Resolve what each known author may read now, for this pass to share."""
    try:
        resolver = get_source_authority_resolver()
    except RuntimePortUnavailable:
        return
    # A lookup that fails is remembered by the pass, and withholds that
    # author's rows until a later refresh resolves it.
    await asyncio.gather(
        *(
            read.resolve_authority(read.organization_id, principal, resolver)
            for principal in principals
        ),
        return_exceptions=True,
    )


async def _current_rows[T](
    client: Any,
    template: str,
    decode: Callable[[Mapping[str, Any]], T | None],
    held: Mapping[str, T],
    before: Mapping[str, str],
    listed: Mapping[str, str],
) -> tuple[dict[str, T], dict[str, str]]:
    """Held rows whose digest stands, a fresh read of every other one, and what each hashed to.

    A listed row that is gone by the time it is read has neither a row nor a
    digest here, so it counts as new should it come back.
    """
    rows = {key: row for key, row in held.items() if listed.get(key) == before[key]}
    moved = [key for key, digest in listed.items() if before.get(key) != digest]

    async def load(batch: list[str]) -> tuple[dict[str, T], dict[str, str]]:
        lookup, clumps = clumped(template, "uuids", batch)
        records = normalize_records(await client.execute_query(f"RETURN {lookup};", **clumps))
        return await compute_rows(len(records), partial(_decoded, records, decode))

    batches = [
        moved[start : start + _READ_BATCH_SIZE] for start in range(0, len(moved), _READ_BATCH_SIZE)
    ]
    read: dict[str, str] = {}
    for loaded, digests in await _each_batch(client, load, batches):
        rows.update(loaded)
        read.update(digests)
    unread = set(moved) - read.keys()
    return rows, {key: read.get(key, digest) for key, digest in listed.items() if key not in unread}


def _decoded[T](
    records: list[dict[str, Any]], decode: Callable[[Mapping[str, Any]], T | None]
) -> tuple[dict[str, T], dict[str, str]]:
    rows: dict[str, T] = {}
    digests: dict[str, str] = {}
    for record in records:
        digests[record["uuid"]] = record["row_digest"]
        try:
            row = decode(record)
        except (TypeError, ValueError, KeyError) as error:
            # One malformed row is withheld; the rest of the graph is drawn.
            log.warning(
                "graph_proof_row_unreadable",
                row_id=record["uuid"],
                error_type=type(error).__name__,
            )
            continue
        if row is not None:
            rows[record["uuid"]] = row
    return rows, digests


def _readable_entity(record: Mapping[str, Any]) -> Entity:
    return entity_from_surreal_row(record)


def _readable_relationship(record: Mapping[str, Any]) -> Relationship | None:
    """An edge between two stored rows that its own fields do not retire."""
    if (
        not isinstance(record.get("source_uuid"), str)
        or not isinstance(record.get("target_uuid"), str)
        or operational_relationship_row_verdict(record) is False
    ):
        return None
    return readable_relationship_from_surreal_row(record)


def _readable_capture(record: Mapping[str, Any]) -> _Capture | None:
    memory = raw_memory_from_record(record)
    return None if memory.observed_revision is None else (memory, _stored_source_ids(memory))


def _reviewed_dependencies(
    *digests: GraphDigests, organization_id: str
) -> dict[SourceIdentity, set[SourceIdentity]]:
    dependencies: dict[SourceIdentity, set[SourceIdentity]] = {}
    for entity, capture in frozenset().union(*(row.reviewed for row in digests)):
        dependencies.setdefault(
            SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, entity), set()
        ).add(SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, capture))
    return dependencies


def _unsettled(
    held: ProvenGraph,
    digests: GraphDigests,
    entities: Mapping[str, Entity],
    relationships: Mapping[str, Relationship],
    authorities_changed: bool,
) -> tuple[dict[str, Entity], dict[str, Relationship]]:
    """The associated rows and bound edges whose held yes no longer answers."""
    organization_id = held.organization_id
    before = held.digests
    moved: set[SourceIdentity] = {
        SourceIdentity(organization_id, kind, identifier)
        for kind, tables in (
            (
                SourceKind.GRAPH_ENTITY,
                (
                    (before.entities, digests.entities),
                    (before.entity_states, digests.entity_states),
                    (before.entity_associations, digests.entity_associations),
                ),
            ),
            (
                SourceKind.RAW_CAPTURE,
                (
                    (before.captures, digests.captures),
                    (before.capture_states, digests.capture_states),
                    (before.capture_associations, digests.capture_associations),
                ),
            ),
        )
        for old, new in tables
        for identifier, _ in old.items() ^ new.items()
    }
    moved.update(
        SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, capture)
        for capture in digests.validated
    )
    moved.update(
        SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, entity)
        for entity, _ in before.reviewed ^ digests.reviewed
    )
    dependencies: dict[SourceIdentity, Iterable[SourceIdentity]] = dict(held.dependencies)
    for source, captures in _reviewed_dependencies(
        before, digests, organization_id=organization_id
    ).items():
        dependencies[source] = captures.union(dependencies.get(source, ()))

    def stands(sources: Iterable[SourceIdentity]) -> bool:
        return not authorities_changed and not any(
            _affected(dependencies, source, moved) for source in sources
        )

    unsettled_entities = {
        identifier: entities[identifier]
        for identifier in digests.entity_associations
        if identifier in entities
        and not (
            identifier in held.backed_entities
            and stands([SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, identifier)])
        )
    }
    unsettled_relationships = {
        identifier: edge
        for identifier, edge in relationships.items()
        if edge.operational_source_binding is not None
        and not (
            identifier in held.backed_relationships
            and held.relationships.get(identifier) is edge
            and stands(_binding_sources(organization_id, edge))
        )
    }
    return unsettled_entities, unsettled_relationships


def _binding_sources(organization_id: str, edge: Relationship) -> set[SourceIdentity]:
    """What a backed edge's proof read: both nodes, and the capture it came from."""
    binding = edge.operational_source_binding or {}
    return {
        SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, edge.source_id),
        SourceIdentity(organization_id, SourceKind.GRAPH_ENTITY, edge.target_id),
        observation_from_record(binding.get("source")).source,
    }


async def _backed_relationships(
    client: Any, edges: Mapping[str, Relationship], read: GraphReadValidation
) -> set[str]:
    """The bound edges whose stored source generation is still the current one."""
    identifiers = sorted(edges)

    async def prove(batch: list[str]) -> set[str]:
        snapshot = await _snapshot(
            client,
            organization_id=read.organization_id,
            ids={side for key in batch for side in (edges[key].source_id, edges[key].target_id)},
            relationship_ids=batch,
            include_embeddings=False,
        )
        targets = {row["uuid"]: row for row in snapshot["targets"]}
        states = {row["source_id"]: row for row in snapshot["states"]}
        associations = {row["target_id"]: row for row in snapshot["associations"]}

        async def current(row: dict[str, Any]) -> bool:
            try:
                return await operational_relationship_current(
                    row,
                    targets=targets,
                    states=states,
                    associations=associations,
                    organization_id=read.organization_id,
                    read=read,
                )
            except Exception as error:
                log.warning(
                    "graph_proof_binding_failed",
                    relationship_id=row["uuid"],
                    error_type=type(error).__name__,
                )
                return False

        rows = snapshot["relationships"]
        verdicts = await asyncio.gather(*(current(row) for row in rows))
        return {row["uuid"] for row, backed in zip(rows, verdicts, strict=True) if backed}

    batches = [
        identifiers[start : start + _BINDING_BATCH_SIZE]
        for start in range(0, len(identifiers), _BINDING_BATCH_SIZE)
    ]
    return set().union(*await _each_batch(client, prove, batches))


async def _unpublished(
    client: Any,
    digests: GraphDigests,
    entities: Mapping[str, Entity],
    read: GraphReadValidation,
) -> frozenset[str]:
    """Rows a publication names that its ledger does not currently admit.

    The publication ledger is not digested. The few rows it names are asked
    about on every refresh instead.
    """
    named = {
        identifier: row.metadata
        for identifier, row in entities.items()
        if publication_operation(row.metadata)
        or (
            digests.published
            and not digests.published.isdisjoint(_publication_references(identifier, row.metadata))
        )
    }
    if not named:
        return frozenset()
    return frozenset(
        await unavailable_publication_ids(
            read.organization_id, named, graph_client=client, read=read
        )
    )


def _current_dependencies(
    held: ProvenGraph, digests: GraphDigests, read: GraphReadValidation
) -> dict[SourceIdentity, frozenset[SourceIdentity]]:
    """What each associated row or capture was last proven against."""
    associated = {
        SourceKind.GRAPH_ENTITY: digests.entity_associations,
        SourceKind.RAW_CAPTURE: digests.capture_associations,
    }
    return {
        source: frozenset(sources)
        for source, sources in {**held.dependencies, **read.dependencies}.items()
        if source.id in associated[source.kind]
    }


__all__ = [
    "DIGEST_COLUMNS",
    "UNDIGESTED_COLUMNS",
    "GraphDigests",
    "ProvenGraph",
    "refresh_proven_graph",
]
