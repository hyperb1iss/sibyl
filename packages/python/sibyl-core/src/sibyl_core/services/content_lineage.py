"""Content lineage materialization, backfill, and history queries."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.services import content_client
from sibyl_core.services import content_models as models
from sibyl_core.services.content_models import ContentLineageBackfillResult, SurrealRecord

_DERIVED_FROM_LINEAGE_CANDIDATE_QUERY = """
    SELECT id, uuid, organization_id, raw_memory_ids, created_at
    FROM source_imports
    WHERE organization_id = $organization_id
    ORDER BY created_at ASC, uuid ASC
    LIMIT $page_size START $offset;
"""

_DERIVED_FROM_LINEAGE_RELATE_QUERY = """
RETURN {
__ENDPOINTS__
FOR $edge_record IN $edges {
    LET $raw = $raw_captures[$edge_record.raw_memory_id];
    LET $import_id = $source_imports[$edge_record.source_import_id].id;
    IF $raw != NONE AND $import_id != NONE {
        LET $raw_id = $raw.id;
        LET $edge = type::record($edge_record.edge_ref);
        LET $existing_edge = (SELECT VALUE id FROM $edge)[0];
        IF $existing_edge = NONE {
            RELATE $raw_id->$edge->$import_id CONTENT {
                uuid: $edge_record.uuid,
                organization_id: $edge_record.organization_id,
                raw_memory_id: $edge_record.raw_memory_id,
                source_import_id: $edge_record.source_import_id,
                source_id: $raw.source_id,
                created_at: $edge_record.created_at
            };
        } ELSE {
            UPDATE $edge SET
                uuid = $edge_record.uuid,
                organization_id = $edge_record.organization_id,
                raw_memory_id = $edge_record.raw_memory_id,
                source_import_id = $edge_record.source_import_id,
                source_id = $raw.source_id;
        };
    };
};
};
"""

_CHUNK_OF_LINEAGE_CANDIDATE_QUERY = """
    SELECT id, uuid, organization_id, source_id, document_id, created_at
    FROM document_chunks
    WHERE organization_id = $organization_id
        AND document_id != NONE
        AND document_id != ''
    ORDER BY created_at ASC, uuid ASC
    LIMIT $page_size START $offset;
"""

_CHUNK_OF_LINEAGE_RELATE_QUERY = """
RETURN {
__ENDPOINTS__
FOR $edge_record IN $edges {
    LET $chunk_id = $document_chunks[$edge_record.chunk_id].id;
    LET $document_id = $crawled_documents[$edge_record.document_id].id;
    IF $chunk_id != NONE AND $document_id != NONE {
        LET $edge = type::record($edge_record.edge_ref);
        LET $existing_edge = (SELECT VALUE id FROM $edge)[0];
        IF $existing_edge = NONE {
            RELATE $chunk_id->$edge->$document_id CONTENT {
                uuid: $edge_record.uuid,
                organization_id: $edge_record.organization_id,
                chunk_id: $edge_record.chunk_id,
                document_id: $edge_record.document_id,
                source_id: $edge_record.source_id,
                created_at: $edge_record.created_at
            };
        } ELSE {
            UPDATE $edge SET
                uuid = $edge_record.uuid,
                organization_id = $edge_record.organization_id,
                chunk_id = $edge_record.chunk_id,
                document_id = $edge_record.document_id,
                source_id = $edge_record.source_id;
        };
    };
};
};
"""

_SUPERSEDES_LINEAGE_CANDIDATE_QUERY = """
    SELECT id, uuid, organization_id, source_id, metadata, created_at
    FROM raw_captures
    WHERE organization_id = $organization_id
        AND (
            (metadata.supersedes_raw_memory_id != NONE
                AND metadata.supersedes_raw_memory_id != '')
            OR (metadata.superseded_by_source_id != NONE
                AND metadata.superseded_by_source_id != '')
        )
    ORDER BY created_at ASC, uuid ASC
    LIMIT $page_size START $offset;
"""

_SUPERSEDES_LINEAGE_RELATE_QUERY = """
RETURN {
__ENDPOINTS__
FOR $edge_record IN $edges {
    LET $raw = $raw_captures[$edge_record.raw_memory_id];
    LET $superseded_id = $raw_captures[$edge_record.superseded_raw_memory_id].id;
    IF $raw != NONE AND $superseded_id != NONE {
        LET $raw_id = $raw.id;
        LET $edge = type::record($edge_record.edge_ref);
        LET $existing_edge = (SELECT VALUE id FROM $edge)[0];
        IF $existing_edge = NONE {
            RELATE $raw_id->$edge->$superseded_id CONTENT {
                uuid: $edge_record.uuid,
                organization_id: $edge_record.organization_id,
                raw_memory_id: $edge_record.raw_memory_id,
                superseded_raw_memory_id: $edge_record.superseded_raw_memory_id,
                source_id: $raw.source_id,
                created_at: $edge_record.created_at
            };
        } ELSE {
            UPDATE $edge SET
                uuid = $edge_record.uuid,
                organization_id = $edge_record.organization_id,
                raw_memory_id = $edge_record.raw_memory_id,
                superseded_raw_memory_id = $edge_record.superseded_raw_memory_id,
                source_id = $raw.source_id;
        };
    };
};
};
"""

_EXTRACTED_INTO_LINEAGE_CANDIDATE_QUERY = """
    SELECT id, uuid, organization_id, source_id, document_id, entity_ids, created_at
    FROM document_chunks
    WHERE organization_id = $organization_id
        AND entity_ids != NONE
        AND array::len(entity_ids) > 0
    ORDER BY created_at ASC, uuid ASC
    LIMIT $page_size START $offset;
"""

_EXTRACTED_INTO_LINEAGE_RELATE_QUERY = """
RETURN {
__ENDPOINTS__
FOR $edge_record IN $edges {
    LET $chunk_id = $document_chunks[$edge_record.chunk_id].id;
    IF $chunk_id != NONE {
        LET $entity_id = type::record($edge_record.entity_ref);
        UPSERT $entity_id SET
            uuid = $edge_record.entity_id,
            organization_id = $edge_record.organization_id,
            updated_at = time::now();
        LET $edge = type::record($edge_record.edge_ref);
        LET $existing_edge = (SELECT VALUE id FROM $edge)[0];
        IF $existing_edge = NONE {
            RELATE $entity_id->$edge->$chunk_id CONTENT {
                uuid: $edge_record.uuid,
                organization_id: $edge_record.organization_id,
                entity_id: $edge_record.entity_id,
                chunk_id: $edge_record.chunk_id,
                document_id: $edge_record.document_id,
                source_id: $edge_record.source_id,
                created_at: $edge_record.created_at
            };
        } ELSE {
            UPDATE $edge SET
                uuid = $edge_record.uuid,
                organization_id = $edge_record.organization_id,
                entity_id = $edge_record.entity_id,
                chunk_id = $edge_record.chunk_id,
                document_id = $edge_record.document_id,
                source_id = $edge_record.source_id;
        };
    };
};
};
"""

_EXTRACTED_INTO_ENTITY_ANCHOR_QUERY = """
RETURN {
__ENDPOINTS__
FOR $edge_record IN $edges {
    LET $chunk_id = $document_chunks[$edge_record.chunk_id].id;
    IF $chunk_id != NONE {
        LET $entity_id = type::record($edge_record.entity_ref);
        UPSERT $entity_id SET
            uuid = $edge_record.entity_id,
            organization_id = $edge_record.organization_id,
            updated_at = time::now();
    };
};
};
"""


# For each kind of link the two fields that name its ends, and the tables that
# those ends are looked up in. An entity gets its anchor with the link.
_LINK_ENDS: dict[str, tuple[str, str]] = {
    "derived_from": ("raw_memory_id", "source_import_id"),
    "chunk_of": ("chunk_id", "document_id"),
    "supersedes": ("raw_memory_id", "superseded_raw_memory_id"),
    "extracted_into": ("entity_id", "chunk_id"),
}
_LINK_ENDPOINTS: dict[str, dict[str, tuple[str, ...]]] = {
    "derived_from": {"raw_captures": ("raw_memory_id",), "source_imports": ("source_import_id",)},
    "chunk_of": {"document_chunks": ("chunk_id",), "crawled_documents": ("document_id",)},
    "supersedes": {"raw_captures": ("raw_memory_id", "superseded_raw_memory_id")},
    "extracted_into": {"document_chunks": ("chunk_id",)},
}
_LINK_QUERIES = {
    "derived_from": _DERIVED_FROM_LINEAGE_RELATE_QUERY,
    "chunk_of": _CHUNK_OF_LINEAGE_RELATE_QUERY,
    "supersedes": _SUPERSEDES_LINEAGE_RELATE_QUERY,
    "extracted_into": _EXTRACTED_INTO_LINEAGE_RELATE_QUERY,
}


def lineage_edge_id(prefix: str, organization_id: str, *parts: str) -> str:
    digest = hashlib.sha256(":".join((organization_id, *parts)).encode()).hexdigest()
    return f"{prefix}_{digest}"


def lineage_record_ref(table: str, record_id: str) -> str:
    escaped = record_id.replace("\\", "\\\\").replace("`", "\\`")
    return f"{table}:`{escaped}`"


def _lineage_edge_batches(
    edges: Sequence[SurrealRecord],
    *,
    batch_size: int = content_client.DEFAULT_BATCH_SIZE,
) -> list[list[SurrealRecord]]:
    return [list(edges[index : index + batch_size]) for index in range(0, len(edges), batch_size)]


async def _existing_lineage_edge_ids(
    client: SurrealContentClient,
    table: str,
    edge_ids: Sequence[str],
) -> set[str]:
    existing: set[str] = set()
    for batch in content_client.value_batches(edge_ids):
        rows = await content_client.select_many(
            client,
            f"SELECT uuid FROM {table} WHERE uuid INSIDE $edge_ids;",
            edge_ids=batch,
        )
        existing.update(models.coerce_str(row.get("uuid")) for row in rows)
    return existing


async def _existing_content_uuids(
    client: SurrealContentClient,
    table: str,
    *,
    organization_id: str,
    values: Sequence[str],
) -> set[str]:
    existing: set[str] = set()
    for batch in content_client.value_batches(values):
        rows = await content_client.select_many(
            client,
            f"""
            SELECT uuid FROM {table}
            WHERE organization_id = $organization_id
                AND uuid INSIDE $values;
            """,
            organization_id=organization_id,
            values=batch,
        )
        existing.update(models.coerce_str(row.get("uuid")) for row in rows)
    return existing


async def _pending_lineage_edges(
    client: SurrealContentClient,
    table: str,
    edges: Sequence[SurrealRecord],
) -> list[SurrealRecord]:
    deduped: list[SurrealRecord] = []
    seen: set[str] = set()
    for edge in edges:
        edge_id = models.coerce_str(edge.get("uuid"))
        if not edge_id or edge_id in seen:
            continue
        seen.add(edge_id)
        deduped.append(edge)
    existing = await _existing_lineage_edge_ids(
        client,
        table,
        [models.coerce_str(edge.get("uuid")) for edge in deduped],
    )
    return [edge for edge in deduped if models.coerce_str(edge.get("uuid")) not in existing]


async def _write_lineage_edges(
    client: SurrealContentClient,
    query: str,
    *,
    edges: Sequence[SurrealRecord],
    endpoints: Mapping[str, Sequence[str]],
    organization_id: str,
) -> None:
    """Write edges in batches, each one statement that reads its endpoints up front.

    `endpoints` maps a table to the edge fields that name its rows. The query
    finds those rows in an object named after the table, keyed by uuid: a
    lookup per edge would name a `FOR` variable, which SurrealDB 4.0 answers
    by scanning the table.
    """
    for batch in _lineage_edge_batches(edges):
        reads: list[str] = []
        lookups: dict[str, list] = {}
        for table, fields in endpoints.items():
            rows, clumps = clumped(
                f"SELECT id, uuid, source_id FROM {table}"
                f" WHERE organization_id = $organization_id AND uuid IN ${table}_ids",
                f"{table}_ids",
                [models.coerce_str(edge.get(field)) for edge in batch for field in fields],
            )
            reads.append(
                f"LET ${table} = object::from_entries({rows}.map(|$row| [$row.uuid, $row]));"
            )
            lookups |= clumps
        await content_client.select_many_raw(
            client,
            query.replace("__ENDPOINTS__", "\n".join(reads)),
            organization_id=organization_id,
            edges=batch,
            **lookups,
        )


async def _lineage_total_count(
    client: SurrealContentClient,
    table: str,
    *,
    organization_id: str,
) -> int:
    rows = await content_client.select_many(
        client,
        f"""
        SELECT count() AS total
        FROM {table}
        WHERE organization_id = $organization_id
        GROUP ALL;
        """,
        organization_id=organization_id,
    )
    if not rows:
        return 0
    return models.coerce_int(rows[0].get("total", rows[0].get("count")))


async def _materialize_derived_from_lineage(
    client: SurrealContentClient,
    *,
    organization_id: str,
    limit: int,
) -> int:
    remaining = limit
    offset = 0
    page_size = min(max(limit, 1), content_client.DEFAULT_BATCH_SIZE)
    while remaining > 0:
        rows = await content_client.select_many(
            client,
            _DERIVED_FROM_LINEAGE_CANDIDATE_QUERY,
            organization_id=organization_id,
            page_size=page_size,
            offset=offset,
        )
        if not rows:
            break
        offset += len(rows)
        edges: list[SurrealRecord] = []
        for row in rows:
            source_import_id = models.coerce_str(row.get("uuid"))
            for raw_memory_id in models.coerce_str_list(row.get("raw_memory_ids")):
                edge_uuid = lineage_edge_id(
                    "derived_from",
                    organization_id,
                    raw_memory_id,
                    source_import_id,
                )
                edges.append(
                    {
                        "uuid": edge_uuid,
                        "edge_ref": lineage_record_ref("derived_from", edge_uuid),
                        "organization_id": organization_id,
                        "raw_memory_id": raw_memory_id,
                        "source_import_id": source_import_id,
                        "source_id": None,
                        "created_at": models.utcnow(),
                    }
                )
        existing_raw_ids = await _existing_content_uuids(
            client,
            "raw_captures",
            organization_id=organization_id,
            values=[models.coerce_str(edge.get("raw_memory_id")) for edge in edges],
        )
        edges = [
            edge
            for edge in edges
            if models.coerce_str(edge.get("raw_memory_id")) in existing_raw_ids
        ]
        pending = await _pending_lineage_edges(client, "derived_from", edges)
        batch = pending[:remaining]
        if batch:
            await _write_lineage_edges(
                client,
                _LINK_QUERIES["derived_from"],
                edges=batch,
                endpoints=_LINK_ENDPOINTS["derived_from"],
                organization_id=organization_id,
            )
            remaining -= len(batch)
    return await _lineage_total_count(client, "derived_from", organization_id=organization_id)


async def _materialize_chunk_of_lineage(
    client: SurrealContentClient,
    *,
    organization_id: str,
    limit: int,
) -> int:
    remaining = limit
    offset = 0
    page_size = min(max(limit, 1), content_client.DEFAULT_BATCH_SIZE)
    while remaining > 0:
        rows = await content_client.select_many(
            client,
            _CHUNK_OF_LINEAGE_CANDIDATE_QUERY,
            organization_id=organization_id,
            page_size=page_size,
            offset=offset,
        )
        if not rows:
            break
        offset += len(rows)
        edges: list[SurrealRecord] = [
            {
                "uuid": edge_uuid,
                "edge_ref": lineage_record_ref("chunk_of", edge_uuid),
                "organization_id": organization_id,
                "chunk_id": models.coerce_str(row.get("uuid")),
                "document_id": models.coerce_str(row.get("document_id")),
                "source_id": models.coerce_optional_str(row.get("source_id")),
                "created_at": models.utcnow(),
            }
            for row in rows
            for edge_uuid in [
                lineage_edge_id(
                    "chunk_of",
                    organization_id,
                    models.coerce_str(row.get("uuid")),
                    models.coerce_str(row.get("document_id")),
                )
            ]
        ]
        existing_document_ids = await _existing_content_uuids(
            client,
            "crawled_documents",
            organization_id=organization_id,
            values=[models.coerce_str(edge.get("document_id")) for edge in edges],
        )
        edges = [
            edge
            for edge in edges
            if models.coerce_str(edge.get("document_id")) in existing_document_ids
        ]
        pending = await _pending_lineage_edges(client, "chunk_of", edges)
        batch = pending[:remaining]
        if batch:
            await _write_lineage_edges(
                client,
                _LINK_QUERIES["chunk_of"],
                edges=batch,
                endpoints=_LINK_ENDPOINTS["chunk_of"],
                organization_id=organization_id,
            )
            remaining -= len(batch)
    return await _lineage_total_count(client, "chunk_of", organization_id=organization_id)


async def _materialize_supersedes_lineage(
    client: SurrealContentClient,
    *,
    organization_id: str,
    limit: int,
) -> int:
    remaining = limit
    offset = 0
    page_size = min(max(limit, 1), content_client.DEFAULT_BATCH_SIZE)
    while remaining > 0:
        rows = await content_client.select_many(
            client,
            _SUPERSEDES_LINEAGE_CANDIDATE_QUERY,
            organization_id=organization_id,
            page_size=page_size,
            offset=offset,
        )
        if not rows:
            break
        offset += len(rows)
        edges: list[SurrealRecord] = []
        for row in rows:
            metadata = models.coerce_dict(row.get("metadata"))
            superseded_id = models.coerce_optional_str(metadata.get("supersedes_raw_memory_id"))
            raw_memory_id = models.coerce_str(row.get("uuid"))
            if not superseded_id:
                replacement_id = models.coerce_optional_str(metadata.get("superseded_by_source_id"))
                if replacement_id:
                    superseded_id = raw_memory_id
                    raw_memory_id = replacement_id
            if not superseded_id:
                continue
            edge_uuid = lineage_edge_id(
                "supersedes",
                organization_id,
                raw_memory_id,
                superseded_id,
            )
            edges.append(
                {
                    "uuid": edge_uuid,
                    "edge_ref": lineage_record_ref("supersedes", edge_uuid),
                    "organization_id": organization_id,
                    "raw_memory_id": raw_memory_id,
                    "superseded_raw_memory_id": superseded_id,
                    "source_id": models.coerce_optional_str(row.get("source_id")),
                    "created_at": models.utcnow(),
                }
            )
        existing_superseded_ids = await _existing_content_uuids(
            client,
            "raw_captures",
            organization_id=organization_id,
            values=[models.coerce_str(edge.get("superseded_raw_memory_id")) for edge in edges],
        )
        existing_raw_ids = await _existing_content_uuids(
            client,
            "raw_captures",
            organization_id=organization_id,
            values=[models.coerce_str(edge.get("raw_memory_id")) for edge in edges],
        )
        edges = [
            edge
            for edge in edges
            if models.coerce_str(edge.get("superseded_raw_memory_id")) in existing_superseded_ids
            and models.coerce_str(edge.get("raw_memory_id")) in existing_raw_ids
        ]
        pending = await _pending_lineage_edges(client, "supersedes", edges)
        batch = pending[:remaining]
        if batch:
            await _write_lineage_edges(
                client,
                _LINK_QUERIES["supersedes"],
                edges=batch,
                endpoints=_LINK_ENDPOINTS["supersedes"],
                organization_id=organization_id,
            )
            remaining -= len(batch)
    return await _lineage_total_count(client, "supersedes", organization_id=organization_id)


async def _materialize_extracted_into_lineage(
    client: SurrealContentClient,
    *,
    organization_id: str,
    limit: int,
) -> int:
    remaining = limit
    offset = 0
    page_size = min(max(limit, 1), content_client.DEFAULT_BATCH_SIZE)
    while remaining > 0:
        rows = await content_client.select_many(
            client,
            _EXTRACTED_INTO_LINEAGE_CANDIDATE_QUERY,
            organization_id=organization_id,
            page_size=page_size,
            offset=offset,
        )
        if not rows:
            break
        offset += len(rows)
        edges: list[SurrealRecord] = []
        for row in rows:
            chunk_id = models.coerce_str(row.get("uuid"))
            for entity_id in models.coerce_str_list(row.get("entity_ids")):
                edge_uuid = lineage_edge_id(
                    "extracted_into",
                    organization_id,
                    entity_id,
                    chunk_id,
                )
                edges.append(
                    {
                        "uuid": edge_uuid,
                        "edge_ref": lineage_record_ref("extracted_into", edge_uuid),
                        "entity_ref": lineage_record_ref("entity", entity_id),
                        "organization_id": organization_id,
                        "entity_id": entity_id,
                        "chunk_id": chunk_id,
                        "document_id": models.coerce_str(row.get("document_id")),
                        "source_id": models.coerce_optional_str(row.get("source_id")),
                        "created_at": models.utcnow(),
                    }
                )
        if edges:
            await _write_lineage_edges(
                client,
                _EXTRACTED_INTO_ENTITY_ANCHOR_QUERY,
                edges=edges,
                endpoints={"document_chunks": ("chunk_id",)},
                organization_id=organization_id,
            )
        pending = await _pending_lineage_edges(client, "extracted_into", edges)
        batch = pending[:remaining]
        if batch:
            await _write_lineage_edges(
                client,
                _LINK_QUERIES["extracted_into"],
                edges=batch,
                endpoints=_LINK_ENDPOINTS["extracted_into"],
                organization_id=organization_id,
            )
            remaining -= len(batch)
    return await _lineage_total_count(client, "extracted_into", organization_id=organization_id)


async def restore_content_links(
    client: SurrealContentClient, table: str, rows: Sequence[SurrealRecord]
) -> None:
    """Write the links of an archive between the rows as this store has them.

    A link is stored with the record ids of its two ends, which differ from
    store to store, so both are looked up by the ids that stay the same. A link
    is left out if one of its ends isn't here.
    """
    by_organization: dict[str, list[SurrealRecord]] = {}
    for row in rows:
        organization_id = models.coerce_str(row.get("organization_id"))
        start, end = (models.coerce_str(row.get(name)) for name in _LINK_ENDS[table])
        if not (organization_id and start and end):
            continue
        edge_uuid = lineage_edge_id(table, organization_id, start, end)
        by_organization.setdefault(organization_id, []).append(
            {
                "uuid": edge_uuid,
                "edge_ref": lineage_record_ref(table, edge_uuid),
                "organization_id": organization_id,
                **dict(zip(_LINK_ENDS[table], (start, end), strict=True)),
                "document_id": models.coerce_str(row.get("document_id")),
                "source_id": models.coerce_optional_str(row.get("source_id")),
                "created_at": row.get("created_at") or models.utcnow(),
                "entity_ref": lineage_record_ref("entity", start),
            }
        )
    if table == "extracted_into" and by_organization:
        # An import by an earlier release copied anchors under other record ids.
        # No link leads to them, and an entity id has one anchor in the store, so
        # they would keep the right ones out, also those of another organization.
        await client.execute_query("DELETE entity WHERE record::id(id) != uuid;")
    for organization_id, edges in by_organization.items():
        await _write_lineage_edges(
            client,
            _LINK_QUERIES[table],
            edges=edges,
            endpoints=_LINK_ENDPOINTS[table],
            organization_id=organization_id,
        )


async def materialize_content_lineage(
    client: SurrealContentClient,
    *,
    organization_id: str,
    limit: int = 500,
) -> ContentLineageBackfillResult:
    bounded_limit = max(int(limit), 0)
    if not organization_id or bounded_limit <= 0:
        return ContentLineageBackfillResult()

    derived_from_count = await _materialize_derived_from_lineage(
        client,
        organization_id=organization_id,
        limit=bounded_limit,
    )
    chunk_of_count = await _materialize_chunk_of_lineage(
        client,
        organization_id=organization_id,
        limit=bounded_limit,
    )
    supersedes_count = await _materialize_supersedes_lineage(
        client,
        organization_id=organization_id,
        limit=bounded_limit,
    )
    extracted_into_count = await _materialize_extracted_into_lineage(
        client,
        organization_id=organization_id,
        limit=bounded_limit,
    )
    return ContentLineageBackfillResult(
        derived_from=derived_from_count,
        chunk_of=chunk_of_count,
        supersedes=supersedes_count,
        extracted_into=extracted_into_count,
    )


async def backfill_content_lineage(
    *,
    organization_id: str,
    limit: int = 500,
) -> ContentLineageBackfillResult:
    async with content_client.surreal_content_client() as client:
        return await materialize_content_lineage(
            client,
            organization_id=organization_id,
            limit=limit,
        )


async def get_raw_memory_lineage(
    *,
    organization_id: str,
    memory_id: str,
) -> dict[str, list[SurrealRecord]]:
    async with content_client.surreal_content_client() as client:
        derived_from = await content_client.select_many(
            client,
            """
            SELECT uuid, raw_memory_id, source_import_id, source_id, created_at
            FROM derived_from
            WHERE organization_id = $organization_id
                AND raw_memory_id = $memory_id
            ORDER BY created_at ASC, uuid ASC;
            """,
            organization_id=organization_id,
            memory_id=memory_id,
        )
        supersessions = await content_client.select_many(
            client,
            """
            SELECT uuid, raw_memory_id, superseded_raw_memory_id, source_id, created_at
            FROM supersedes
            WHERE organization_id = $organization_id
                AND (
                    raw_memory_id = $memory_id
                    OR superseded_raw_memory_id = $memory_id
                )
            ORDER BY created_at ASC, uuid ASC;
            """,
            organization_id=organization_id,
            memory_id=memory_id,
        )
    return {
        "derived_from": derived_from,
        "supersessions": supersessions,
    }
