"""Bind operational relationship facts to their retained source generation."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict
from typing import Any

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema_derivations import DERIVATION_TARGET_ID_INDEX
from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WRITE_WITNESS
from sibyl_core.embeddings.provenance import same_vector_identity
from sibyl_core.embeddings.providers import EmbeddingProvider
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind, evidence_hash
from sibyl_core.migrate.source_integrity import encode_record
from sibyl_core.runtime_ports import RuntimePortUnavailable, get_source_authority_resolver
from sibyl_core.services.bookkeeping import EDITED_ENTITY_FIELDS
from sibyl_core.services.graph_derivations import graph_association_current, graph_target_digest
from sibyl_core.services.memory_derivations import observation_from_record, validate_observations
from sibyl_core.services.memory_source_validation import (
    resolve_current_source_authority,
    source_authority_ceiling,
)
from sibyl_core.services.operational_projection import OperationalProjectionSource
from sibyl_core.services.source_observations import (
    GraphSourceSnapshot,
    SourceUnavailableError,
    observe_graph_snapshot,
)
from sibyl_core.services.source_state_store import source_snapshot_from_records

# Every index operand is a client parameter: 4.0 table-scans an operand bound
# by a block LET or a closure argument. Entities, associations and edges are
# looked up in clumps of at most 32 values (in_clumps), past which neither
# planner serves `IN` from an index. An `IN` on the last column of a compound
# index is served by walking the organization and kind prefix on both
# planners, so associations go through the single-column target id index
# (DERIVATION_TARGET_ID_INDEX), hinted because both planners would otherwise
# pick the compound prefix; a namespace whose migration has not run yet
# ignores the hint and reads the same rows by that prefix. Ledger states are
# read by the record key every writer gives them (`source_states:` + sha256
# of [organization, kind, id], as source_state_store loads one), with no
# planner in the way. One statement holding a subquery per id costs 4.0 time
# quadratic in their number, so no lookup is split per id.
#
# Rows are sorted in an outer select, because an ORDER BY beside the IN walks
# the whole index. Each lookup returns rows of a unique identity (entity and
# relates_to uuid, the organization/kind/id of the two ledgers), so the sort
# is total: the rows, their order and so the fingerprint are the ones a
# single IN over each table gives.
#
# An empty list reads nothing (in_clumps), which matters here: most snapshots
# carry no relationship ids.
_TARGET_LOOKUP = "SELECT {fields} FROM entity WHERE group_id=$org AND uuid IN $snapshot_ids"
_STORED_TARGET_LOOKUP = "SELECT * FROM entity WHERE uuid IN $snapshot_ids"
_ASSOCIATION_LOOKUP = (
    f"SELECT * FROM memory_derivations WITH INDEX {DERIVATION_TARGET_ID_INDEX}"
    " WHERE organization_id=$org AND target_kind='graph_entity' AND target_id IN $snapshot_ids"
)
_STATE_LOOKUP = (
    "SELECT * FROM $snapshot_state_identities.map(|$identity|"
    " type::record(string::concat('source_states:', crypto::sha256(type::string($identity)))))"
    " WHERE organization_id=$org AND source_kind='graph_entity'"
)
_RELATIONSHIP_LOOKUP = (
    "SELECT *, in.uuid AS source_uuid, out.uuid AS target_uuid{omit} FROM relates_to"
    " WHERE group_id=$org AND uuid IN $snapshot_relationship_ids"
)
# Retired edges are addressed by record id through the same clumped lookup:
# an UPDATE filtering `uuid IN $list` reads relates_to for an empty list and
# for one past 32 values.
_RETIREMENT_LOOKUP = "SELECT VALUE id FROM relates_to WHERE group_id=$org AND uuid IN $retirements"
_SNAPSHOT_FINGERPRINT = f"""
LET $target_evidence = SELECT {EDITED_ENTITY_FIELDS} FROM $targets;
LET $relationship_evidence = SELECT * OMIT attributes.operational_write_witness FROM $relationships;
LET $operational_snapshot_fingerprint = crypto::sha256(type::string([$target_evidence,$associations,$states,$relationship_evidence]));
"""


def snapshot_statement(
    organization_id: str,
    ids: Iterable[str],
    relationship_ids: Iterable[str],
    *,
    vectors: bool = True,
) -> tuple[str, dict[str, Any]]:
    """The snapshot LETs over `ids` and `relationship_ids`, and the params they name.

    The statement reads `$org` (the caller binds it to `organization_id`)
    and binds `$targets`, `$associations`, `$states` and `$relationships`;
    with vectors it also binds `$operational_snapshot_fingerprint`, which
    covers the vectors of the edges.
    """
    ordered_ids = list(dict.fromkeys(sorted(ids)))
    targets, id_params = clumped(
        _TARGET_LOOKUP.format(fields="*" if vectors else "* OMIT embedding, name_embedding"),
        "snapshot_ids",
        ordered_ids,
    )
    associations, _ = association_rows(ordered_ids)
    relationships, relationship_params = relationship_rows(relationship_ids, vectors=vectors)
    statement = f"""
LET $targets = SELECT * FROM {targets} ORDER BY uuid;
LET $associations = SELECT * OMIT validation_write_witness FROM {associations} ORDER BY target_id;
LET $states = SELECT * OMIT validation_write_witness FROM ({_STATE_LOOKUP}) ORDER BY source_id;
LET $relationships = SELECT * FROM {relationships} ORDER BY uuid;
"""
    if vectors:
        statement += _SNAPSHOT_FINGERPRINT
    return statement, {
        **id_params,
        **relationship_params,
        "snapshot_state_identities": _state_identities(organization_id, ordered_ids),
    }


def target_snapshot_statement(
    organization_id: str, ids: Iterable[str]
) -> tuple[str, dict[str, Any]]:
    """The LETs over the stored rows an entity publication replaces, and their params.

    Binds `$targets`, `$associations` and `$states`, and the
    `$target_fingerprint` of the three, and reads `$org` like
    `snapshot_statement`. Entities are looked up whatever their group: uuid is
    unique table-wide, so the upsert would overwrite another group's row, and
    the publisher has to see that row to refuse it.
    """
    ordered_ids = list(dict.fromkeys(sorted(ids)))
    targets, id_params = clumped(_STORED_TARGET_LOOKUP, "snapshot_ids", ordered_ids)
    associations, _ = association_rows(ordered_ids)
    statement = f"""
LET $targets = SELECT * FROM {targets} ORDER BY uuid;
LET $associations = SELECT * FROM {associations} ORDER BY target_id;
LET $states = SELECT * FROM ({_STATE_LOOKUP}) ORDER BY source_id;
LET $target_fingerprint = crypto::sha256(type::string([
    (SELECT {EDITED_ENTITY_FIELDS} FROM $targets), $associations, $states]));
"""
    return statement, {
        **id_params,
        "snapshot_state_identities": _state_identities(organization_id, ordered_ids),
    }


def _state_identities(organization_id: str, ids: Iterable[str]) -> list[list[str]]:
    return [[organization_id, "graph_entity", identity] for identity in ids]


def association_rows(target_ids: Iterable[str]) -> tuple[str, dict[str, list]]:
    """An array of the stored associations of `$org` with these targets, and its params."""
    return clumped(_ASSOCIATION_LOOKUP, "snapshot_ids", list(target_ids))


def relationship_rows(
    relationship_ids: Iterable[str], *, vectors: bool = True
) -> tuple[str, dict[str, list]]:
    """An array of the stored edges of `$org` with their endpoint uuids, and its params."""
    return clumped(
        _RELATIONSHIP_LOOKUP.format(omit="" if vectors else " OMIT fact_embedding"),
        "snapshot_relationship_ids",
        sorted(relationship_ids),
    )


_ENDPOINT_WRITE_WITNESS = (
    "LET $source_states_to_fence = $states;"
    + SOURCE_STATE_WRITE_WITNESS
    + """
    FOR $association IN $associations {
        UPDATE $association.id SET validation_write_witness = type::string(rand::uuid());
    };
    """
)

# Completion writes a manifest rather than its supporting edges. Enlist those
# rows too; the changing field is bookkeeping, never publication authority.
OPERATIONAL_SNAPSHOT_WRITE_WITNESS = (
    _ENDPOINT_WRITE_WITNESS
    + """
    FOR $relationship IN $relationships {
        UPDATE $relationship.id
            SET attributes.operational_write_witness = type::string(rand::uuid());
    };
    """
)


def relationship_body_digest(row: dict[str, Any]) -> str:
    """Hash canonical relationship evidence, excluding storage-only fields."""
    from sibyl_core.services.graph_records import relationship_from_surreal_row

    fields = (
        "uuid",
        "name",
        "fact",
        "group_id",
        "source_id",
        "target_id",
        "episodes",
        "attributes",
        "expired_at",
        "valid_at",
        "invalid_at",
    )
    native = {key: row.get(key) for key in fields}
    native["episodes"] = row.get("episodes") or []
    relationship = relationship_from_surreal_row(native)
    metadata = {
        key: value
        for key, value in relationship.metadata.items()
        if key
        not in {
            "record_id",
            "fact_embedding",
            "embedding",
            "embedding_metadata",
            "operational_write_witness",
        }
    }
    body = {
        "id": relationship.id,
        "type": relationship.relationship_type.value,
        "source_id": relationship.source_id,
        "target_id": relationship.target_id,
        "weight": relationship.weight,
        "metadata": metadata,
    }
    return evidence_hash({"version": 1, "body": encode_record(body)})


async def _snapshot(
    client, *, organization_id, ids, relationship_ids, include_embeddings: bool = True
):
    """Read endpoint rows, their ledgers and the edges in one statement.

    Callers that only compare rows pass include_embeddings=False: the rows
    come back without vectors and without the write fingerprint, which
    covers the vectors of the edges and so cannot be computed from them.
    """
    statement, lookups = snapshot_statement(
        organization_id, ids, relationship_ids, vectors=include_embeddings
    )
    returned = "relationships:$relationships"
    if include_embeddings:
        returned += ", fingerprint:$operational_snapshot_fingerprint"
    rows = normalize_records(
        await client.execute_query(
            "RETURN {"
            + statement
            + "RETURN {targets:$targets, associations:$associations, states:$states, "
            + returned
            + "}; };",
            org=organization_id,
            **lookups,
        )
    )
    if len(rows) != 1:
        raise SourceUnavailableError()
    return rows[0]


async def publish_operational_relationships(
    client,
    source: OperationalProjectionSource,
    *,
    group_id: str,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_batch_size: int = 64,
    retired_ids: tuple[str, ...] = (),
) -> list[str]:
    """Write only the recomputed deterministic inventory and protected binding."""
    from sibyl_core.services.graph_relationships import (
        _relationship_bulk_upsert,
        _relationship_record,
    )

    if source.observation.source.organization_id != group_id:
        raise SourceUnavailableError()
    projection = await source.projection()
    relationships = projection.relationships
    if not relationships and not retired_ids:
        return []
    ids = {endpoint for row in relationships for endpoint in (row.source_id, row.target_id)}
    relationship_ids = [row.id for row in relationships]
    if set(retired_ids).intersection(relationship_ids):
        raise SourceUnavailableError()
    captured_relationship_ids = sorted(set(relationship_ids).union(retired_ids))
    snapshot = await _snapshot(
        client, organization_id=group_id, ids=ids, relationship_ids=captured_relationship_ids
    )
    retirements = []
    for old in snapshot["relationships"]:
        if old["uuid"] not in retired_ids:
            continue
        binding = old.get("operational_source_binding")
        if old.get("operational_derivation_required") is not True or not isinstance(binding, dict):
            raise SourceUnavailableError()
        previous = observation_from_record(binding.get("source"))
        if (
            old.get("group_id") != group_id
            or binding.get("body_sha256") != relationship_body_digest(old)
            or previous.source != source.observation.source
            or previous.effective_incarnation != source.observation.effective_incarnation
            or previous.generation > source.observation.generation
        ):
            raise SourceUnavailableError()
        if old.get("invalid_at") is None and old.get("expired_at") is None:
            retirements.append(old["uuid"])
    targets = {r["uuid"]: r for r in snapshot["targets"]}
    associations = {r["target_id"]: r for r in snapshot["associations"]}
    states = {r["source_id"]: r for r in snapshot["states"]}
    old_edges = {r["uuid"]: r for r in snapshot["relationships"]}
    legacy = (
        await source.legacy_adoption_proof(client)
        if any(
            row.get("operational_derivation_required") is not True
            and row.get("operational_source_binding") is None
            for row in old_edges.values()
        )
        else None
    )
    endpoint_observations = {}
    for identity in ids:
        endpoint_source = SourceIdentity(group_id, SourceKind.GRAPH_ENTITY, identity)
        observed = source_snapshot_from_records(
            endpoint_source, targets.get(identity), states.get(identity)
        )
        association = associations.get(identity)
        if not isinstance(observed, GraphSourceSnapshot) or not isinstance(association, dict):
            raise SourceUnavailableError()
        observation = observe_graph_snapshot(observed, endpoint_source, source.authority)
        if (
            not await graph_association_current(observed.entity, association)
            or association.get("body_sha256") != graph_target_digest(observed.entity)
            or not isinstance(association.get("observations"), list)
            or len(association["observations"]) != 1
            or not observation_from_record(association["observations"][0]).same_evidence(
                source.observation
            )
        ):
            raise SourceUnavailableError()
        endpoint_observations[identity] = observation
    rows = []
    for relationship in relationships:
        old = old_edges.get(relationship.id)
        if old is not None:
            binding = old.get("operational_source_binding")
            adopting = (
                old.get("operational_derivation_required") is not True
                and binding is None
                and legacy is not None
                and legacy.permits_relationship(old)
            )
            if not adopting:
                if (
                    old.get("operational_derivation_required") is not True
                    or not isinstance(binding, dict)
                    or observation_from_record(binding.get("source")).source
                    != source.observation.source
                    or old.get("source_uuid") != relationship.source_id
                    or old.get("target_uuid") != relationship.target_id
                ):
                    raise SourceUnavailableError()
                # Explicit retraction survives replay. A new authoritative
                # observation may regenerate this deterministic relationship.
                if (
                    old.get("invalid_at") is not None or old.get("expired_at") is not None
                ) and observation_from_record(binding.get("source")).same_evidence(
                    source.observation
                ):
                    raise SourceUnavailableError()
        row = _relationship_record(relationship, group_id=group_id)
        row["in"] = targets[relationship.source_id]["id"]
        row["out"] = targets[relationship.target_id]["id"]
        if old is not None:
            row["created_at"] = old["created_at"]
        row["operational_derivation_required"] = True
        row["operational_source_binding"] = {
            "version": 1,
            "body_sha256": relationship_body_digest(row),
            "principal_id": source.authority.principal_id,
            "authority_ceiling": source.authority.ceiling_metadata(),
            "source": asdict(source.observation),
            "endpoints": [
                asdict(endpoint_observations[relationship.source_id]),
                asdict(endpoint_observations[relationship.target_id]),
            ],
        }
        rows.append(row)
    # Reuse current vectors for exact replay, including a later deferred call.
    # Provider metadata is storage bookkeeping, not relationship evidence.
    prepared = []
    for relationship, row in zip(relationships, rows, strict=True):
        old = old_edges.get(relationship.id)
        metadata = dict(relationship.metadata)
        if old is not None and relationship_body_digest(old) == relationship_body_digest(row):
            attributes = old.get("attributes") or {}
            vector = old.get("fact_embedding")
            if vector and (
                embedding_provider is None
                or same_vector_identity(
                    attributes.get("embedding_metadata"), embedding_provider.metadata.to_dict()
                )
            ):
                metadata["fact_embedding"] = vector
                metadata["embedding_metadata"] = attributes.get("embedding_metadata")
        prepared.append(relationship.model_copy(update={"metadata": metadata}))
    await source.current()
    from sibyl_core.services.graph_embeddings import _relationships_with_native_embeddings

    prepared = await _relationships_with_native_embeddings(
        prepared,
        embedding_provider,
        batch_size=embedding_batch_size,
    )
    for relationship, row in zip(prepared, rows, strict=True):
        embedded = _relationship_record(relationship, group_id=group_id)
        row["fact_embedding"] = embedded["fact_embedding"]
        row["attributes"] = embedded["attributes"]
    await source.current()
    fence, lookups = snapshot_statement(group_id, ids, captured_relationship_ids)
    upsert, upsert_params = _relationship_bulk_upsert(rows)
    retirement = ""
    retirement_params: dict[str, list] = {}
    if retirements:
        retiring, retirement_params = clumped(_RETIREMENT_LOOKUP, "retirements", retirements)
        retirement = f"UPDATE {retiring} SET invalid_at=time::now(),expired_at=time::now();"
    await client.execute_query(
        "RETURN {"
        + fence
        + """
        IF $operational_snapshot_fingerprint != $fingerprint {
            THROW 'operational relationship source changed before publication';
        };
        """
        + _ENDPOINT_WRITE_WITNESS
        + upsert
        + retirement
        + "RETURN true; };",
        org=group_id,
        **lookups,
        **retirement_params,
        fingerprint=snapshot["fingerprint"],
        **upsert_params,
    )
    await source.current()
    return relationship_ids


def operational_relationship_row_verdict(row) -> bool | None:
    """The verdict the stored row decides alone, or None when its binding must be proven.

    Pure: it reads only the row, so a worker thread can settle every
    unbound or malformed edge before the loop proves the bound ones.
    """
    binding = row.get("operational_source_binding")
    required = row.get("operational_derivation_required") is True
    attributes = row.get("attributes") or {}
    if not required and binding is None:
        # Unbound operational projections cannot inherit a current generation
        # merely because their stable endpoint IDs have been republished.
        return attributes.get("category") != "operational_experience"
    if (
        not required
        or row.get("invalid_at") is not None
        or row.get("expired_at") is not None
        or not isinstance(binding, dict)
        or binding.get("version") != 1
        or binding.get("body_sha256") != relationship_body_digest(row)
    ):
        return False
    return None


async def operational_relationship_current(
    row, *, targets, states, associations, organization_id, read=None
) -> bool:
    """Validate native provenance without accepting caller metadata as authority."""
    verdict = operational_relationship_row_verdict(row)
    if verdict is not None:
        return verdict
    return await operational_relationship_binding_current(
        row,
        targets=targets,
        states=states,
        associations=associations,
        organization_id=organization_id,
        read=read,
    )


async def operational_relationship_binding_current(
    row, *, targets, states, associations, organization_id, read=None
) -> bool:
    """The binding proof for a row operational_relationship_row_verdict left open."""
    binding = row["operational_source_binding"]
    principal = binding.get("principal_id")
    ceiling = source_authority_ceiling(binding.get("authority_ceiling"), principal)
    if ceiling is None:
        return False
    try:
        resolver = get_source_authority_resolver()
    except RuntimePortUnavailable:
        return False
    authority = await resolve_current_source_authority(
        ceiling,
        organization_id,
        (lambda org, principal: read.resolve_authority(org, principal, resolver))
        if read is not None
        else resolver,
    )
    if authority is None:
        return False
    try:
        source = observation_from_record(binding.get("source"))
        values = binding.get("endpoints")
        if (
            source.source.kind is not SourceKind.RAW_CAPTURE
            or source.source.organization_id != organization_id
            or not isinstance(values, list)
            or len(values) != 2
        ):
            return False
        endpoints = [observation_from_record(v) for v in values]
        if [o.source.id for o in endpoints] != [row.get("source_uuid"), row.get("target_uuid")]:
            return False
        for observation in endpoints:
            if (
                observation.source.kind is not SourceKind.GRAPH_ENTITY
                or observation.source.organization_id != organization_id
            ):
                return False
            current = source_snapshot_from_records(
                observation.source,
                targets.get(observation.source.id),
                states.get(observation.source.id),
            )
            if not isinstance(current, GraphSourceSnapshot) or not observation.same_evidence(
                observe_graph_snapshot(current, observation.source, authority)
            ):
                return False
            association = associations.get(observation.source.id)
            if (
                not isinstance(association, dict)
                or association.get("organization_id") != organization_id
                or association.get("target_kind") != SourceKind.GRAPH_ENTITY.value
                or association.get("target_id") != observation.source.id
                or not await graph_association_current(current.entity, association, read=read)
                or not isinstance(association.get("observations"), list)
                or len(association["observations"]) != 1
                or not observation_from_record(association["observations"][0]).same_evidence(source)
            ):
                return False
        return await validate_observations(
            [source], authority, organization_id=organization_id, read=read
        )
    except (SourceUnavailableError, ValueError, TypeError):
        return False


async def operational_relationship_inventory_current(
    source: OperationalProjectionSource, snapshot: dict[str, Any]
) -> bool:
    """Check the exact deterministic inventory before its owner's final CAS.

    The caller must fence this same snapshot before recording completion.
    Successful validation alone does not reserve the captured graph rows.
    """
    from sibyl_core.services.graph_relationships import _relationship_record

    projection = await source.projection()
    expected = {edge.id: edge for edge in projection.relationships}
    rows = snapshot["relationships"]
    if len(rows) != len(expected) or {row["uuid"] for row in rows} != set(expected):
        return False
    targets = {row["uuid"]: row for row in snapshot["targets"]}
    states = {row["source_id"]: row for row in snapshot["states"]}
    associations = {row["target_id"]: row for row in snapshot["associations"]}
    org = source.observation.source.organization_id
    for row in rows:
        binding = row.get("operational_source_binding")
        if not isinstance(binding, dict):
            return False
        try:
            if not observation_from_record(binding.get("source")).same_evidence(source.observation):
                return False
        except (TypeError, ValueError):
            return False
        projected = _relationship_record(expected[row["uuid"]], group_id=org)
        if relationship_body_digest(projected) != relationship_body_digest(row):
            return False
        if not await operational_relationship_current(
            row, targets=targets, states=states, associations=associations, organization_id=org
        ):
            return False
    await source.current()
    return True
