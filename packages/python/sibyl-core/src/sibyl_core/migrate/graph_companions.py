"""Typed dates at the public graph companion archive boundary."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.migrate.legacy_graph_archive import (
    episode_from_payload,
    episode_payload_from_node,
    mention_from_payload,
    mention_payload_from_edge,
    parse_backup_datetime,
)
from sibyl_core.migrate.source_integrity import decode_record, encode_record
from sibyl_core.models.entities import Relationship
from sibyl_core.services.graph_records import (
    _metadata_weight,
    _relationship_metadata,
    relationship_from_surreal_row,
)

DATETIME_PATHS = "archive_datetime_paths"


def relationship_from_archive(payload: dict[str, Any]) -> Relationship:
    """Decode declared dates without interpreting ordinary metadata strings.

    Older archives can name the weight only beside the metadata, or hold fields
    only in a copy inside it. Both go into the metadata, where a read of a row
    finds them, because the writer stores neither from where they are.
    """
    record = dict(payload)
    if DATETIME_PATHS in record:
        paths = record.pop(DATETIME_PATHS)
        record = decode_record({"record": record, "datetimes": paths})
    if record.get("created_at"):
        record["created_at"] = parse_backup_datetime(record["created_at"])
    relationship = Relationship.model_validate(record)
    # A weight of 1 is also what a link without one is given.
    beside = {} if relationship.weight == 1 else {"weight": relationship.weight}
    metadata = _relationship_metadata({"attributes": beside | relationship.metadata})
    weight = _metadata_weight(metadata)
    return relationship.model_copy(
        update={
            "metadata": metadata,
            # Metadata that readers refuse is kept as it is, and refused again.
            "weight": weight if weight >= 0 else relationship.weight,
        }
    )


def relationship_payload(row: dict[str, Any]) -> dict[str, Any]:
    """One native relates_to row as its archive payload, dates declared by path."""
    relationship = relationship_from_surreal_row({**row, "record_id": row["archive_record_key"]})
    record = relationship.model_dump(mode="python")
    # A copy inside the one that was just merged counts for no reader.
    record["metadata"].pop(METADATA_COPY_KEY, None)
    if relationship.operational_derivation_required or relationship.operational_source_binding:
        record["operational_derivation_required"] = relationship.operational_derivation_required
        record["operational_source_binding"] = relationship.operational_source_binding
    encoded = encode_record(record)
    return {**encoded["record"], DATETIME_PATHS: encoded["datetimes"]}


def episode_payload(row: dict[str, Any], *, organization_id: str) -> dict[str, Any]:
    return episode_payload_from_node(
        episode_from_payload(row, organization_id=organization_id),
        organization_id=organization_id,
    )


def mention_payload(
    row: dict[str, Any], records: Callable[[str], str], *, organization_id: str
) -> dict[str, Any]:
    """One native mentions row, its endpoints resolved from record keys to uuids."""
    return mention_payload_from_edge(
        mention_from_payload(
            {
                **row,
                "source_id": records(row["source_record_key"]),
                "target_id": records(row["target_record_key"]),
            },
            organization_id=organization_id,
        ),
        organization_id=organization_id,
    )
