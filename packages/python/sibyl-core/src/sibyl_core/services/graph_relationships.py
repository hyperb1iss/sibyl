"""Relationship reads and writes for the native graph."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from surrealdb import RecordID

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.backends.surreal.connection import _is_transient_connection_error
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.embeddings.providers import EmbeddingProvider
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_retired
from sibyl_core.memory_pipeline.quality import expand_memory_quality_storage_metadata
from sibyl_core.memory_pipeline.source_lifecycle import SOURCE_BINDINGS_KEY
from sibyl_core.migrate.source_integrity import ArchiveDatetime, native_archive_parameters
from sibyl_core.models.entities import Entity, Relationship, RelationshipType
from sibyl_core.services.graph_client import (
    SurrealGraphClient,
    mark_graph_schema_dirty,
    prepare_graph_schema,
)
from sibyl_core.services.graph_common import (
    SurrealRecord,
)
from sibyl_core.services.graph_common import (
    execute_graph_transaction as _execute_graph_transaction,
)
from sibyl_core.services.graph_common import (
    normalize_graph_records as normalize_records,
)
from sibyl_core.services.graph_common import (
    select_one as _select_one,
)
from sibyl_core.services.graph_embeddings import (
    _relationships_with_native_embeddings,
    relationship_left_without_a_vector,
    withheld_entity_ids,
)
from sibyl_core.services.graph_records import (
    _metadata_datetime,
    _metadata_float_list,
    _metadata_str,
    _metadata_str_list,
    _related_entity_from_row,
    _related_entity_projection,
    _relationship_fact,
    readable_legacy_relationship_metadata,
    readable_relationship_from_surreal_row,
    relationship_from_surreal_row,
    relationship_weight_predicate,
)

if TYPE_CHECKING:
    from sibyl_core.services.operational_projection import OperationalProjectionSource


# Stored rows are read through client-parameter `IN` lists of at most 32
# uuids (in_clumps), the one lookup SurrealDB 4.0 serves from idx_relates_uuid
# wherever the statement runs. A lookup inside a closure (`WHERE uuid =
# $edge.uuid`, or the bare argument inside a block that also writes) scans
# relates_to once per edge. The rows are keyed by uuid and joined in a SELECT,
# since a closure may read nothing but its own argument. Vectors stay out of
# the lookup: re-evaluating full payloads inside each UPDATE scales poorly even
# when no vector value changes.
_RELATIONSHIP_BULK_STORED = (
    "SELECT id, in, out, group_id, uuid,"
    " (operational_derivation_required = true OR operational_source_binding != NONE)"
    " AS source_bound FROM relates_to WHERE uuid IN $edge_uuids"
)
_RELATIONSHIP_BULK_LOOKUP = """
LET $stored_edges = object::from_entries({stored}.map(|$row| [$row.uuid, $row]));
LET $existing = SELECT VALUE {{ edge: $this, stored: $stored_edges[uuid] }} FROM $edges;
IF array::len($existing.filter(|$entry|
    $entry.stored != NONE AND $entry.stored.group_id != $entry.edge.group_id
)) > 0 {{ THROW 'relationship identity conflicts with current scope'; }};
"""
_RELATIONSHIP_BULK_MUTATIONS = """
LET $matching = $existing.filter(|$entry| $entry.stored != NONE
    AND $entry.stored.in = $entry.edge.src AND $entry.stored.out = $entry.edge.tgt);
LET $remaining = $existing.filter(|$entry| $entry.stored = NONE
    OR $entry.stored.in != $entry.edge.src OR $entry.stored.out != $entry.edge.tgt);
LET $targets = $matching.map(|$entry| $entry.stored.id);
UPDATE $targets CONTENT object::from_entries(array::concat(
    object::entries($this), object::entries($updates[uuid])
));
FOR $entry IN $remaining {
    IF $entry.stored != NONE { DELETE $entry.stored.id; };
};
LET $inserts = SELECT VALUE $rows[edge.index] FROM $remaining;
IF array::len($inserts) > 0 { INSERT RELATION INTO relates_to $inserts; };
"""
_PROTECTED_RELATIONSHIP_WRITE_GUARD = """
IF array::len(SELECT VALUE uuid FROM relates_to WHERE uuid IN $relationship_ids
    AND (operational_derivation_required = true OR operational_source_binding != NONE)) > 0 {
    THROW 'protected operational relationship requires source writer';
};
"""
# The bulk writer reads the same verdict off the rows its lookup already holds.
_PROTECTED_RELATIONSHIP_BULK_GUARD = """
IF array::len($existing.filter(|$entry| $entry.stored.source_bound = true)) > 0 {
    THROW 'protected operational relationship requires source writer';
};
"""


_RETIRE_OR_DELETE_RELATIONSHIPS = """
UPDATE $edge_targets
    SET invalid_at = time::now(), expired_at = time::now()
    WHERE group_id = $group_id
      AND (operational_derivation_required = true OR operational_source_binding != NONE)
      AND invalid_at = NONE AND expired_at = NONE
    RETURN BEFORE;
DELETE $edge_targets
    WHERE group_id = $group_id
      AND operational_derivation_required != true AND operational_source_binding = NONE
    RETURN BEFORE;
"""


_LINK_TEXTS = (
    "SELECT uuid, group_id, name, fact, source_id, target_id, attributes,"
    " fact_embedding != NONE AS embedded FROM relates_to WHERE uuid IN $uuids"
)
_LINK_KEYS = "SELECT VALUE id FROM relates_to WHERE uuid IN $uuids"
_STORE_FACT_VECTORS = """
SET fact_embedding = $links[uuid].vector ?? NONE,
    attributes.embedding_metadata = $links[uuid].stamp
WHERE group_id = $group_id AND fact_embedding = NONE
    AND name = $links[uuid].name AND fact = $links[uuid].fact
RETURN NONE;
"""


class RelationshipManager:
    def __init__(
        self,
        client: SurrealGraphClient,
        *,
        group_id: str,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._client = client
        self._group_id = group_id
        self._embedding_provider = embedding_provider

    async def publish_operational_relationships(
        self,
        source: OperationalProjectionSource,
        *,
        generate_embeddings: bool = False,
        embedding_batch_size: int = 64,
        retired_ids: tuple[str, ...] = (),
    ) -> list[str]:
        """Publish the deterministic relationship inventory of retained evidence."""
        from sibyl_core.services.operational_relationships import publish_operational_relationships

        return await publish_operational_relationships(
            self._client,
            source,
            group_id=self._group_id,
            embedding_provider=self._embedding_provider if generate_embeddings else None,
            embedding_batch_size=embedding_batch_size,
            retired_ids=retired_ids,
        )

    async def create_bulk(self, relationships: Sequence[Relationship]) -> tuple[int, int]:
        prepared = list(relationships)
        if not prepared:
            return 0, 0
        try:
            created_ids = await self.create_direct_bulk(prepared, generate_embeddings=True)
        except Exception:
            return 0, len(prepared)
        created = len(created_ids)
        return created, len(prepared) - created

    async def create_direct_bulk(
        self,
        relationships: Sequence[Relationship],
        *,
        generate_embeddings: bool = False,
        embedding_batch_size: int = 64,
        write_batch_size: int = 128,
    ) -> list[str]:
        prepared = list(relationships)
        if not prepared:
            return []
        if generate_embeddings:
            size = max(int(embedding_batch_size), 1)
            prepared = [
                relationship
                for start in range(0, len(prepared), size)
                for relationship in await self._embedded(prepared[start : start + size])
            ]
        else:
            prepared = [
                relationship_left_without_a_vector(relationship, self._embedding_provider)
                for relationship in prepared
            ]

        created_ids: list[str] = []
        batch_size = max(int(write_batch_size), 1)
        for index in range(0, len(prepared), batch_size):
            batch = prepared[index : index + batch_size]
            written = await _replace_relationships_bulk(
                self._client, batch, group_id=self._group_id
            )
            created_ids.extend(written)
        return created_ids

    async def _embedded(self, relationships: Sequence[Relationship]) -> list[Relationship]:
        """Embed one batch, keeping back a fact quoted from a memory that is retired by now.

        A correction stamps the entities and leaves their edges alone, so an
        edge is judged by its endpoints as they are stored. An edge without a
        fact is embedded from its ids and type, which quote nothing.
        """
        if self._embedding_provider is None:
            return list(relationships)
        quoting = [edge for edge in relationships if (edge.metadata or {}).get("fact")]
        withheld = await withheld_entity_ids(
            self._client,
            [endpoint for edge in quoting for endpoint in (edge.source_id, edge.target_id)],
            group_id=self._group_id,
            projecting=True,
        )
        return await _relationships_with_native_embeddings(
            relationships,
            self._embedding_provider,
            batch_size=len(relationships),
            withheld={
                edge.id
                for edge in quoting
                if edge.source_id in withheld
                or edge.target_id in withheld
                or graph_metadata_retired(edge.metadata)
            },
        )

    async def embed_stored(
        self, relationship_ids: Sequence[str], *, embedding_batch_size: int = 64
    ) -> list[str]:
        """Give stored links the vectors they are owed, and return those that are still there.

        A queued job can come long after its links were written. By then a link
        may quote another text, or have gone with its entry, so the caller says
        only which links to look at. A vector is stored only beside the fact
        that it was made from.
        """
        unique_ids = list(dict.fromkeys(relationship_ids))
        size = max(int(embedding_batch_size), 1)
        found: list[str] = []
        for start in range(0, len(unique_ids), size):
            lookup, clumps = clumped(_LINK_TEXTS, "uuids", unique_ids[start : start + size])
            rows = [
                row
                for row in normalize_records(
                    await self._client.execute_query(f"RETURN {lookup};", **clumps)
                )
                if row["group_id"] == self._group_id
            ]
            found += [str(row["uuid"]) for row in rows]
            owed = {str(row["uuid"]): row for row in rows if not row.pop("embedded")}
            embedded = await self._embedded(
                [relationship_from_surreal_row(row) for row in owed.values()]
            )
            links = {
                link.id: {
                    "name": owed[link.id]["name"],
                    "fact": owed[link.id]["fact"],
                    "stamp": link.metadata["embedding_metadata"],
                    "vector": link.metadata.get("fact_embedding"),
                }
                for link in embedded
                if link.metadata.get("embedding_metadata")
            }
            if links:
                targets, clumps = clumped(_LINK_KEYS, "uuids", list(links))
                await self._client.execute_query(
                    f"UPDATE {targets} {_STORE_FACT_VECTORS}",
                    links=links,
                    group_id=self._group_id,
                    **clumps,
                )
        return found

    async def create(self, relationship: Relationship) -> str:
        [relationship] = await self._embedded([relationship])
        await _replace_relationship(self._client, relationship, group_id=self._group_id)
        return relationship.id

    async def delete(self, relationship_id: str) -> bool:
        return bool(await self.delete_bulk([relationship_id]))

    async def delete_drawn_from(
        self, entity_ids: Sequence[str], *, captures: Collection[str] = ()
    ) -> int:
        """Delete the links that were drawn from the text of these entries, for they quote it.

        With ``captures`` a link stays when it names other texts than these, as
        one does that was drawn from the text that has taken their place.
        """
        links, clumps = clumped(
            f"SELECT uuid, attributes.{SOURCE_BINDINGS_KEY} AS texts FROM relates_to "
            "WHERE source_id IN $entity_ids AND name = $predicate AND group_id = $group_id "
            "AND attributes.auto_projected = true",
            "entity_ids",
            entity_ids,
        )
        rows = normalize_records(
            await self._client.execute_query(
                f"RETURN {links};",
                predicate=RelationshipType.MENTIONS.value,
                group_id=self._group_id,
                **clumps,
            )
        )
        drawn = []
        for row in rows:
            texts = row.get("texts")
            newer = captures and isinstance(texts, Mapping) and texts.keys().isdisjoint(captures)
            if not (newer and texts):
                drawn.append(str(row["uuid"]))
        return await self.delete_bulk(drawn)

    async def delete_bulk(self, relationship_ids: Sequence[str]) -> int:
        unique_ids = list(
            dict.fromkeys(
                relationship_id for relationship_id in relationship_ids if relationship_id
            )
        )
        if not unique_ids:
            return 0
        # The targets resolve through index-served clumps first (in_clumps) and
        # the DELETE addresses records directly; RETURN BEFORE still yields the
        # deleted rows. The group guard lives on the DELETE, where it evaluates
        # per addressed record.
        edges, clumps = clumped(
            "SELECT VALUE id FROM relates_to WHERE uuid IN $uuids", "uuids", unique_ids
        )
        mentions, _ = clumped(
            "SELECT VALUE id FROM mentions WHERE uuid IN $uuids", "uuids", unique_ids
        )
        rows = await _execute_graph_transaction(
            self._client,
            f"""
            BEGIN TRANSACTION;
            LET $edge_targets = {edges};
            {_RETIRE_OR_DELETE_RELATIONSHIPS}
            LET $mention_targets = {mentions};
            DELETE $mention_targets WHERE group_id = $group_id RETURN BEFORE;
            COMMIT TRANSACTION;
            """,
            group_id=self._group_id,
            **clumps,
        )
        deleted = {str(row.get("uuid")) for row in rows if row.get("uuid") is not None}
        return len(deleted & set(unique_ids))

    async def get(self, relationship_id: str) -> Relationship:
        row = await _select_one(
            self._client,
            """
            SELECT id AS record_id,
                   uuid,
                   name,
                   fact,
                   group_id,
                   episodes,
                   attributes,
                   created_at,
                   expired_at,
                   valid_at,
                   invalid_at,
                   source_id AS source_uuid,
                   target_id AS target_uuid
            FROM relates_to
            WHERE group_id = $group_id AND uuid = $uuid
            LIMIT 1;
            """,
            group_id=self._group_id,
            uuid=relationship_id,
        )
        relationship = readable_relationship_from_surreal_row(row) if row is not None else None
        if relationship is None:
            raise KeyError(relationship_id)
        return relationship

    async def get_for_entity(
        self,
        entity_id: str,
        relationship_types: Sequence[RelationshipType] | None = None,
        direction: str = "both",
    ) -> list[Relationship]:
        type_values = [rel_type.value for rel_type in relationship_types or ()]
        type_clause = " AND name IN $relationship_types" if type_values else ""
        if direction == "outgoing":
            direction_clause = " AND source_id = $entity_id"
        elif direction == "incoming":
            direction_clause = " AND target_id = $entity_id"
        else:
            direction_clause = """
                AND (
                    source_id = $entity_id
                    OR target_id = $entity_id
                )
            """

        rows = normalize_records(
            await self._client.execute_query(
                """
                SELECT id AS record_id,
                       uuid,
                       name,
                       fact,
                       group_id,
                       episodes,
                       attributes,
                       created_at,
                       expired_at,
                       valid_at,
                       invalid_at,
                       source_id AS source_uuid,
                       target_id AS target_uuid
                FROM relates_to
                WHERE group_id = $group_id
                """
                + direction_clause
                + type_clause
                + """
                ORDER BY created_at DESC, uuid DESC;
                """,
                group_id=self._group_id,
                entity_id=entity_id,
                relationship_types=type_values,
            )
        )
        for row in rows:
            if row.get("source_uuid") == entity_id:
                row["direction"] = "outgoing"
            elif row.get("target_uuid") == entity_id:
                row["direction"] = "incoming"
        return [
            relationship
            for row in rows
            if (relationship := readable_relationship_from_surreal_row(row)) is not None
        ]

    async def get_related_entities(
        self,
        entity_id: str,
        relationship_types: Sequence[RelationshipType] | None = None,
        limit: int = 50,
        *,
        include_own_passages: bool = True,
    ) -> list[tuple[Entity, Relationship]]:
        related_by_seed = await self.get_related_entities_batch(
            [entity_id],
            relationship_types=relationship_types,
            limit_per_entity=limit,
            include_own_passages=include_own_passages,
        )
        return related_by_seed.get(entity_id, [])

    async def get_related_entities_batch(
        self,
        entity_ids: Sequence[str],
        relationship_types: Sequence[RelationshipType] | None = None,
        limit_per_entity: int = 50,
        *,
        include_own_passages: bool = True,
    ) -> dict[str, list[tuple[Entity, Relationship]]]:
        """The entities linked to each seed, at most ``limit_per_entity`` of them.

        A long memory has up to 64 passages, all linked to it. A caller that
        wants the memory's links to other things leaves them out here, before
        the limit, or its own passages fill the whole answer. A passage of
        another memory is a link like any other.
        """
        seed_ids = list(dict.fromkeys(str(entity_id) for entity_id in entity_ids if entity_id))
        if not seed_ids:
            return {}

        type_values = [rel_type.value for rel_type in relationship_types or ()]
        type_clause = "AND name IN $relationship_types" if type_values else ""
        per_seed_limit = max(int(limit_per_entity), 1)
        related_rows = await self._get_native_related_entity_rows(
            seed_ids,
            type_clause=type_clause,
            type_values=type_values,
            limit=per_seed_limit,
            include_own_passages=include_own_passages,
        )

        results: dict[str, list[tuple[Entity, Relationship]]] = {
            seed_id: [] for seed_id in seed_ids
        }
        seen_by_seed: dict[str, set[tuple[str, object]]] = {seed_id: set() for seed_id in seed_ids}
        for row in related_rows:
            seed_id = row.get("seed_uuid")
            if not isinstance(seed_id, str) or seed_id not in results:
                continue
            seed_results = results[seed_id]
            if len(seed_results) >= per_seed_limit:
                continue
            entity = _related_entity_from_row(row)
            if entity is None:
                continue
            relationship = readable_relationship_from_surreal_row(row)
            if relationship is None:
                continue
            key = (relationship.id, row.get("direction"))
            if key in seen_by_seed[seed_id]:
                continue
            seen_by_seed[seed_id].add(key)
            seed_results.append((entity, relationship))
        return results

    async def _get_native_related_entity_rows(
        self,
        seed_ids: Sequence[str],
        *,
        type_clause: str,
        type_values: Sequence[str],
        limit: int,
        include_own_passages: bool,
    ) -> list[SurrealRecord]:
        def side_clause(related_side: str) -> str:
            if include_own_passages:
                return type_clause
            return f"""{type_clause} AND !({related_side}.entity_type = 'passage'
                AND {related_side}.attributes.parent_entity_id = $entity_id)"""

        outgoing_rows, incoming_rows = await asyncio.gather(
            self._get_native_related_entity_direction_rows(
                seed_ids,
                endpoint_field="source_id",
                endpoint_alias="source_uuid",
                related_side="out",
                direction="outgoing",
                type_clause=side_clause("out"),
                type_values=type_values,
                limit=limit,
            ),
            self._get_native_related_entity_direction_rows(
                seed_ids,
                endpoint_field="target_id",
                endpoint_alias="target_uuid",
                related_side="in",
                direction="incoming",
                type_clause=side_clause("in"),
                type_values=type_values,
                limit=limit,
            ),
        )

        rows: list[SurrealRecord] = []
        seen: set[str] = set()
        for row in [*outgoing_rows, *incoming_rows]:
            key = ":".join(
                str(value)
                for value in (
                    row.get("seed_uuid"),
                    row.get("direction"),
                    row.get("uuid") or row.get("record_id") or id(row),
                )
            )
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
        return rows

    async def _get_native_related_entity_direction_rows(
        self,
        seed_ids: Sequence[str],
        *,
        endpoint_field: str,
        endpoint_alias: str,
        related_side: str,
        direction: str,
        type_clause: str,
        type_values: Sequence[str],
        limit: int,
    ) -> list[SurrealRecord]:
        readable_metadata = await readable_legacy_relationship_metadata(
            self._client,
            f"group_id = $group_id AND {endpoint_field} IN $seed_ids "
            f"AND {related_side}.group_id = $group_id {type_clause}",
            group_id=self._group_id,
            seed_ids=list(seed_ids),
            relationship_types=list(type_values),
        )
        # Keep each SELECT top-level so SurrealDB can push ORDER/LIMIT into
        # the composite endpoint index instead of sorting inside a closure.
        statement = (
            f"""
            SELECT id AS record_id,
                   uuid,
                   name,
                   fact,
                   group_id,
                   episodes,
                   attributes,
                   created_at,
                   expired_at,
                   valid_at,
                   invalid_at,
                   source_id AS source_uuid,
                   target_id AS target_uuid,
                   {endpoint_field} AS seed_uuid,
                   {_related_entity_projection(related_side)}
            FROM relates_to
            WHERE group_id = $group_id
              AND {endpoint_field} = $entity_id
              AND {related_side}.group_id = $group_id
            """
            + type_clause
            + relationship_weight_predicate(self._client)
            + """
            ORDER BY created_at DESC, uuid DESC
            LIMIT $limit;
            """
        )

        async def get_batch_rows(batch: Sequence[str]) -> list[SurrealRecord]:
            query = "\n".join(
                statement.replace("$entity_id", f"$seed_{index}") for index in range(len(batch))
            )
            return normalize_records(
                await self._client.execute_query_batch(
                    query,
                    group_id=self._group_id,
                    relationship_types=type_values,
                    limit=limit,
                    readable_relationship_metadata=readable_metadata,
                    nan_relationship_weight=float("nan"),
                    **{f"seed_{index}": seed_id for index, seed_id in enumerate(batch)},
                )
            )

        if not seed_ids:
            return []
        capacity = self._client.pool_size
        batch_size = max(1, (len(seed_ids) + capacity - 1) // capacity)
        batches = (
            seed_ids[index : index + batch_size] for index in range(0, len(seed_ids), batch_size)
        )
        rows = [
            row
            for batch in await asyncio.gather(*(get_batch_rows(batch) for batch in batches))
            for row in batch
        ]
        for row in rows:
            row["direction"] = direction
            row.setdefault("seed_uuid", row.get(endpoint_alias))
        return rows

    async def list_all(
        self,
        relationship_types: Sequence[RelationshipType] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Relationship]:
        if limit <= 0:
            return []
        type_values = [rel_type.value for rel_type in relationship_types or ()]
        type_clause = "AND name IN $relationship_types" if type_values else ""
        readable_metadata = await readable_legacy_relationship_metadata(
            self._client,
            f"group_id = $group_id {type_clause}",
            group_id=self._group_id,
            relationship_types=type_values,
        )
        rows = normalize_records(
            await self._client.execute_query(
                """
                SELECT id AS record_id,
                       uuid,
                       name,
                       fact,
                       group_id,
                       episodes,
                       attributes,
                       created_at,
                       expired_at,
                       valid_at,
                       invalid_at,
                       source_id AS source_uuid,
                       target_id AS target_uuid
                FROM relates_to
                WHERE group_id = $group_id
                """
                + type_clause
                + relationship_weight_predicate(self._client)
                + """
                ORDER BY created_at DESC, uuid DESC
                LIMIT $limit START $offset;
                """,
                group_id=self._group_id,
                relationship_types=type_values,
                limit=max(int(limit), 1),
                offset=max(int(offset), 0),
                readable_relationship_metadata=readable_metadata,
                nan_relationship_weight=float("nan"),
            )
        )
        return [
            relationship
            for row in rows
            if (relationship := readable_relationship_from_surreal_row(row)) is not None
        ]

    async def find_between(
        self,
        source_id: str,
        target_id: str,
        *,
        relationship_type: RelationshipType | None = None,
    ) -> list[Relationship]:
        type_clause = "AND name = $relationship_type" if relationship_type else ""
        rows = normalize_records(
            await self._client.execute_query(
                """
                SELECT id AS record_id,
                       uuid,
                       name,
                       fact,
                       group_id,
                       episodes,
                       attributes,
                       created_at,
                       expired_at,
                       valid_at,
                       invalid_at,
                       source_id AS source_uuid,
                       target_id AS target_uuid
                FROM relates_to
                WHERE group_id = $group_id
                  AND (
                    (source_id = $source_id AND target_id = $target_id)
                    OR (source_id = $target_id AND target_id = $source_id)
                  )
                """
                + type_clause
                + """
                ORDER BY created_at DESC, uuid DESC;
                """,
                group_id=self._group_id,
                source_id=source_id,
                target_id=target_id,
                relationship_type=relationship_type.value if relationship_type else None,
            )
        )
        return [
            relationship
            for row in rows
            if (relationship := readable_relationship_from_surreal_row(row)) is not None
        ]

    async def delete_between(
        self,
        source_id: str,
        target_id: str,
        relationship_type: RelationshipType,
    ) -> int:
        rows = await _execute_graph_transaction(
            self._client,
            """
            BEGIN TRANSACTION;
            LET $edge_targets = SELECT VALUE id FROM relates_to
                WHERE group_id = $group_id
                  AND source_id = $source_id AND target_id = $target_id
                  AND name = $relationship_type;
            """
            + _RETIRE_OR_DELETE_RELATIONSHIPS
            + "COMMIT TRANSACTION;",
            group_id=self._group_id,
            source_id=source_id,
            target_id=target_id,
            relationship_type=relationship_type.value,
        )
        return len(rows)


async def _replace_relationship(
    client: SurrealGraphClient,
    relationship: Relationship,
    *,
    group_id: str,
) -> None:
    src = await _record_id(client, relationship.source_id)
    tgt = await _record_id(client, relationship.target_id)
    if src is None or tgt is None:
        raise ValueError(
            "relates_to endpoint not found: "
            f"{relationship.source_id!r} -> {relationship.target_id!r}"
        )
    payload = _relationship_record(relationship, group_id=group_id)
    await client.execute_query(
        "BEGIN TRANSACTION;"
        + _PROTECTED_RELATIONSHIP_WRITE_GUARD
        + """
        DELETE FROM relates_to WHERE uuid = $uuid AND (in != $src OR out != $tgt);
        LET $updated = (UPDATE relates_to SET
            in = $src,
            out = $tgt,
            uuid = $uuid,
            name = $name,
            fact = $fact,
            fact_embedding = $fact_embedding,
            group_id = $group_id,
            source_id = $source_id,
            target_id = $target_id,
            episodes = $episodes,
            attributes = $attributes,
            created_at = $created_at,
            expired_at = $expired_at,
            valid_at = $valid_at,
            invalid_at = $invalid_at
        WHERE uuid = $uuid RETURN id);
        IF array::len($updated) = 0 THEN
            RELATE $src->$rel->$tgt SET
                uuid = $uuid,
                name = $name,
                fact = $fact,
                fact_embedding = $fact_embedding,
                group_id = $group_id,
                source_id = $source_id,
                target_id = $target_id,
                episodes = $episodes,
                attributes = $attributes,
                created_at = $created_at,
                expired_at = $expired_at,
                valid_at = $valid_at,
                invalid_at = $invalid_at;
        END;
        COMMIT TRANSACTION;
        """,
        relationship_ids=[relationship.id],
        src=src,
        tgt=tgt,
        rel=RecordID("relates_to", relationship.id),
        **native_archive_parameters(payload),
    )


async def _record_id(client: SurrealGraphClient, uuid: str) -> object | None:
    row = await _select_one(
        client,
        "SELECT id AS record_id FROM entity WHERE uuid = $uuid LIMIT 1;",
        uuid=uuid,
    )
    return row.get("record_id") if row else None


async def _record_ids(
    client: SurrealGraphClient,
    uuids: Sequence[str],
    *,
    group_id: str,
) -> dict[str, object]:
    unique = list(dict.fromkeys(uuid for uuid in uuids if uuid))
    if not unique:
        return {}
    # uuid is unique table-wide, so the lookup names nothing but the uuid
    # index and the group guard is applied to the returned rows.
    endpoints, clumps = clumped(
        "SELECT uuid, group_id, id AS record_id FROM entity WHERE uuid IN $uuids", "uuids", unique
    )
    rows = normalize_records(await client.execute_query(f"RETURN {endpoints};", **clumps))
    resolved: dict[str, object] = {}
    for row in rows:
        uuid = row.get("uuid")
        record_id = row.get("record_id")
        if isinstance(uuid, str) and record_id is not None and row.get("group_id") == group_id:
            resolved[uuid] = record_id
    return resolved


async def _replace_relationships_bulk(
    client: SurrealGraphClient,
    relationships: Sequence[Relationship],
    *,
    group_id: str,
) -> list[str]:
    if not relationships:
        return []
    endpoint_uuids = [
        endpoint
        for relationship in relationships
        for endpoint in (relationship.source_id, relationship.target_id)
    ]
    record_ids = await _record_ids(client, endpoint_uuids, group_id=group_id)

    rows: list[SurrealRecord] = []
    written_ids: list[str] = []
    for relationship in relationships:
        src = record_ids.get(relationship.source_id)
        tgt = record_ids.get(relationship.target_id)
        if src is None or tgt is None:
            continue
        payload = _relationship_record(relationship, group_id=group_id)
        payload["in"] = src
        payload["out"] = tgt
        rows.append(payload)
        written_ids.append(relationship.id)

    if not rows:
        return []

    statements, parameters = _relationship_bulk_upsert(rows, guard_protected=True)
    query = "BEGIN TRANSACTION;\n" + statements + "COMMIT TRANSACTION;"
    try:
        await client.execute_query(query, **parameters)
    except Exception as exc:
        if not _is_transient_connection_error(exc):
            raise
        mark_graph_schema_dirty(client.group_id)
        await prepare_graph_schema(client)
        await client.execute_query(query, **parameters)
    return written_ids


def _relationship_datetime(value: object) -> datetime | None:
    """Preserve column precision without changing the original metadata value."""
    parsed = _metadata_datetime(value)
    if parsed is not None and isinstance(value, str):
        return ArchiveDatetime.parse(value)
    return parsed


def _relationship_bulk_payloads(rows: Sequence[SurrealRecord]) -> dict[str, Any]:
    """Prepare one indexed batch, preserving last-body-wins duplicate updates."""
    unique: dict[str, SurrealRecord] = {}
    for row in rows:
        uuid = str(row["uuid"])
        previous = unique.get(uuid)
        if previous is not None and any(
            previous.get(key) != row.get(key)
            for key in ("in", "out", "group_id", "source_id", "target_id")
        ):
            raise ValueError("conflicting relationship endpoints in one batch")
        unique[uuid] = row
    selected = list(unique.values())
    fields = (
        "name",
        "fact",
        "fact_embedding",
        "group_id",
        "source_id",
        "target_id",
        "episodes",
        "attributes",
        "created_at",
        "expired_at",
        "valid_at",
        "invalid_at",
        "operational_derivation_required",
        "operational_source_binding",
    )
    updates = {}
    for uuid, row in unique.items():
        update = {key: row.get(key) for key in fields}
        for key, default in (
            ("attributes", {}),
            ("operational_derivation_required", False),
        ):
            if update[key] is None:
                update[key] = default
        updates[uuid] = update
    return native_archive_parameters({"rows": selected, "updates": updates})


def _relationship_bulk_parameters(rows: Sequence[SurrealRecord]) -> dict[str, Any]:
    payloads = _relationship_bulk_payloads(rows)
    payloads["edges"] = [
        {
            "uuid": row["uuid"],
            "src": row["in"],
            "tgt": row["out"],
            "group_id": row["group_id"],
            "index": index,
        }
        for index, row in enumerate(payloads["rows"])
    ]
    return payloads


def _relationship_bulk_upsert(
    rows: Sequence[SurrealRecord], *, guard_protected: bool = False
) -> tuple[str, dict[str, Any]]:
    """The statements that upsert `rows` by uuid, and the parameters they name.

    They run as top-level statements of a transaction or inside a block.
    `guard_protected` refuses a batch that names a source-bound edge.
    """
    parameters = _relationship_bulk_parameters(rows)
    uuids = [str(edge["uuid"]) for edge in parameters["edges"]]
    stored, clumps = clumped(_RELATIONSHIP_BULK_STORED, "edge_uuids", uuids)
    statements = _RELATIONSHIP_BULK_LOOKUP.format(stored=stored)
    if guard_protected:
        statements += _PROTECTED_RELATIONSHIP_BULK_GUARD
    return statements + _RELATIONSHIP_BULK_MUTATIONS, {**parameters, **clumps}


def _relationship_record(
    relationship: Relationship, *, group_id: str, archive_binding: bool = False
) -> SurrealRecord:
    if not archive_binding and (
        relationship.operational_derivation_required
        or relationship.operational_source_binding is not None
    ):
        raise ValueError("protected operational relationship requires source writer")
    metadata = expand_memory_quality_storage_metadata(relationship.metadata or {})
    fact = _metadata_str(metadata, "fact") or _relationship_fact(relationship)
    fact_embedding = _metadata_float_list(
        metadata.get("fact_embedding") or metadata.get("embedding")
    )
    attributes = {
        key: value
        for key, value in metadata.items()
        if key not in {"fact_embedding", "embedding", METADATA_COPY_KEY}
    }
    return {
        "operational_derivation_required": relationship.operational_derivation_required,
        "operational_source_binding": relationship.operational_source_binding,
        "uuid": relationship.id,
        "name": relationship.relationship_type.value,
        "fact": fact,
        "fact_embedding": fact_embedding,
        "group_id": group_id,
        "source_id": relationship.source_id,
        "target_id": relationship.target_id,
        "episodes": _metadata_str_list(metadata.get("episodes")) or [],
        "attributes": attributes,
        "created_at": relationship.created_at,
        "expired_at": _relationship_datetime(metadata.get("expired_at")),
        "valid_at": _relationship_datetime(metadata.get("valid_at") or metadata.get("valid_from")),
        "invalid_at": _relationship_datetime(
            metadata.get("invalid_at") or metadata.get("valid_to")
        ),
    }


__all__ = ["RelationshipManager"]
