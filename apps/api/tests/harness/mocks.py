"""Mock implementations for testing MCP tools.

Provides mock versions of the graph client, EntityManager, and
RelationshipManager so tools can be tested without a real SurrealDB connection.
"""

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sibyl_core.errors import RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph_write_authority import OwnIds


def _merge_metadata(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(current)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_metadata(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


@dataclass
class MockGraphClient:
    """Mock GraphClient for testing.

    Simulates a connected graph client without a live SurrealDB connection.
    """

    _connected: bool = True

    @property
    def connected(self) -> bool:
        """Return connection status."""
        return self._connected

    async def connect(self) -> None:
        """Simulate connection."""
        self._connected = True

    async def disconnect(self) -> None:
        """Simulate disconnection."""
        self._connected = False

    async def execute_query(self, query: str, **params: Any) -> list[Any]:
        """Execute a mock query - returns empty list by default."""
        return []

    async def execute_query_raw(self, query: str, **params: Any) -> list[Any]:
        """Execute a mock raw query - returns empty list by default."""
        return []


@dataclass
class MockEntityManager:
    """Mock EntityManager for testing.

    Stores entities in memory and provides basic CRUD operations.
    Can be pre-populated with test data.
    """

    _entities: dict[str, Entity] = field(default_factory=dict)
    _search_results: list[tuple[Entity, float]] = field(default_factory=list)

    def add_entity(self, entity: Entity) -> None:
        """Add an entity to the mock store."""
        self._entities[entity.id] = entity.model_copy(
            deep=True, update={"observed_revision": entity.revision}
        )

    def set_search_results(self, results: list[tuple[Entity, float]]) -> None:
        """Set results for the next search call."""
        self._search_results = results

    async def create(self, entity: Entity) -> str:
        """Create entity and return ID."""
        entity_id = entity.id or f"entity-{uuid4().hex[:8]}"
        entity.id = entity_id
        self.add_entity(entity)
        return entity_id

    async def create_direct(self, entity: Entity, *, generate_embedding: bool = True) -> str:
        """Create entity directly (same as create for mock)."""
        _ = generate_embedding
        return await self.create(entity)

    async def create_direct_if_absent(
        self, entity: Entity, *, generate_embedding: bool = False
    ) -> tuple[Entity, bool]:
        """Keep the stored row if there is one, and say whether this call wrote it."""
        created = entity.id not in self._entities
        if created:
            await self.create_direct(entity, generate_embedding=generate_embedding)
        return await self.get(entity.id), created

    async def create_direct_bulk_authorized(
        self,
        entities: Sequence[Entity],
        *,
        own_ids: OwnIds,
    ) -> list[Entity]:
        """Store the rows where ``own_ids`` puts them."""

        async def read(entity_id: str) -> Entity | None:
            return self._entities.get(entity_id)

        return [
            await self.get(await self.create_direct(entity.model_copy(update={"id": own})))
            for entity, own in zip(entities, await own_ids(read), strict=True)
        ]

    async def backfill_embeddings_if_current(self, entities: Sequence[Entity]) -> list[str]:
        return [entity.id for entity in entities]

    async def embed_stored(self, entities: Sequence[Entity]) -> None:
        await self.backfill_embeddings_if_current(entities)

    async def get(self, entity_id: str) -> Entity:
        """Get entity by ID."""
        if entity_id not in self._entities:
            from sibyl_core.errors import EntityNotFoundError

            raise EntityNotFoundError("Entity", entity_id)
        return self._entities[entity_id].model_copy(deep=True)

    async def search(
        self,
        query: str,
        entity_types: list[EntityType] | None = None,
        limit: int = 10,
        **kwargs: Any,
    ) -> list[tuple[Entity, float]]:
        """Search entities - returns pre-configured results."""
        results = self._search_results[:limit]

        # Filter by entity type if specified
        if entity_types:
            results = [(e, s) for e, s in results if e.entity_type in entity_types]

        return results

    async def update(
        self,
        entity_id: str,
        updates: dict[str, Any],
        *,
        expected_revision: int | None = None,
        replace_metadata_keys: Sequence[str] = (),
    ) -> Entity | None:
        """Apply a mutation with the same revision fence as the graph store."""
        if entity_id not in self._entities:
            return None
        entity = self._entities[entity_id]
        if not updates:
            return entity.model_copy(deep=True)
        if expected_revision is not None and expected_revision < 1:
            raise ValueError("expected_revision must be at least 1")
        if expected_revision is not None and expected_revision != entity.revision:
            raise RevisionConflictError(entity_id, expected_revision, entity.revision)
        updated = entity.model_copy(deep=True)
        for key, value in updates.items():
            if key == "metadata":
                updated.metadata = _merge_metadata(updated.metadata, value)
                for replaced in replace_metadata_keys:
                    if replaced in value and value[replaced] is not None:
                        updated.metadata[replaced] = deepcopy(value[replaced])
            elif hasattr(updated, key):
                setattr(updated, key, deepcopy(value))
            else:
                updated.metadata[key] = deepcopy(value)
        updated.revision = entity.revision + 1
        updated.observed_revision = updated.revision
        updated.updated_at = datetime.now(UTC)
        self._entities[entity_id] = updated
        return updated.model_copy(deep=True)

    async def delete(self, entity_id: str) -> bool:
        """Delete entity."""
        if entity_id in self._entities:
            del self._entities[entity_id]
            return True
        return False

    async def list_by_type(
        self,
        entity_type: EntityType,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[Entity]:
        """List entities by type."""
        return [e for e in self._entities.values() if e.entity_type == entity_type][:limit]

    async def list_all(
        self,
        limit: int = 100,
        offset: int = 0,
        *,
        include_archived: bool = False,
    ) -> list[Entity]:
        """List all entities with basic pagination."""
        results = list(self._entities.values())
        if not include_archived:
            results = [entity for entity in results if not entity.metadata.get("archived")]
        return results[offset : offset + limit]


@dataclass
class MockRelationshipManager:
    """Mock RelationshipManager for testing.

    Stores relationships in memory and provides basic operations.
    """

    _relationships: dict[str, Relationship] = field(default_factory=dict)

    def add_relationship(self, relationship: Relationship) -> None:
        """Add a relationship to the mock store."""
        rel_id = relationship.id or f"rel-{uuid4().hex[:8]}"
        relationship.id = rel_id
        self._relationships[rel_id] = relationship

    async def create(self, relationship: Relationship) -> str:
        """Create relationship and return ID."""
        rel_id = relationship.id or f"rel-{uuid4().hex[:8]}"
        relationship.id = rel_id
        self._relationships[rel_id] = relationship
        return rel_id

    async def create_bulk(self, relationships: list[Relationship]) -> tuple[int, int]:
        for relationship in relationships:
            await self.create(relationship)
        return len(relationships), 0

    async def get_for_entity(
        self,
        entity_id: str,
        direction: str = "both",
        relationship_types: list[RelationshipType] | None = None,
    ) -> list[Relationship]:
        """Get relationships for an entity."""
        results = []
        for rel in self._relationships.values():
            match = False
            if direction in ("outgoing", "both") and rel.source_id == entity_id:
                match = True
            if direction in ("incoming", "both") and rel.target_id == entity_id:
                match = True

            if match:
                if relationship_types is None or rel.relationship_type in relationship_types:
                    results.append(rel)

        return results

    async def get_related_entities(
        self,
        entity_id: str,
        relationship_types: list[RelationshipType] | None = None,
        limit: int = 50,
        *,
        include_own_passages: bool = True,
    ) -> list[tuple[Entity, Relationship]]:
        """Get entities related to a given entity.

        Returns list of (Entity, Relationship) tuples matching the real implementation.
        """
        results: list[tuple[Entity, Relationship]] = []
        for rel in self._relationships.values():
            # Check source -> target direction
            if rel.source_id == entity_id:
                if relationship_types is None or rel.relationship_type in relationship_types:
                    # Create a minimal Entity for the target
                    entity = Entity(
                        id=rel.target_id,
                        name=f"Entity-{rel.target_id[:8]}",
                        entity_type=EntityType.EPISODE,
                    )
                    results.append((entity, rel))
            # Check target -> source direction
            elif rel.target_id == entity_id:
                if relationship_types is None or rel.relationship_type in relationship_types:
                    entity = Entity(
                        id=rel.source_id,
                        name=f"Entity-{rel.source_id[:8]}",
                        entity_type=EntityType.EPISODE,
                    )
                    results.append((entity, rel))

        return results[:limit]

    async def delete(self, relationship_id: str) -> None:
        """Delete a relationship."""
        if relationship_id in self._relationships:
            del self._relationships[relationship_id]

    async def list_all(
        self,
        relationship_types: list[RelationshipType] | None = None,
        limit: int = 100,
    ) -> list[Relationship]:
        """List all relationships."""
        results = list(self._relationships.values())
        if relationship_types:
            results = [r for r in results if r.relationship_type in relationship_types]
        return results[:limit]


def create_test_entity(
    entity_type: EntityType = EntityType.EPISODE,
    name: str = "Test Entity",
    description: str = "Test description",
    entity_id: str | None = None,
    **kwargs: Any,
) -> Entity:
    """Create a test entity with sensible defaults."""
    return Entity(
        id=entity_id or f"{entity_type.value}-{uuid4().hex[:8]}",
        name=name,
        entity_type=entity_type,
        description=description,
        metadata=kwargs.get("metadata", {}),
        created_at=kwargs.get("created_at", datetime.now(UTC)),
    )


def create_test_relationship(
    source_id: str,
    target_id: str,
    relationship_type: RelationshipType = RelationshipType.RELATED_TO,
    **kwargs: Any,
) -> Relationship:
    """Create a test relationship with sensible defaults."""
    return Relationship(
        id=kwargs.get("id", f"rel-{uuid4().hex[:8]}"),
        source_id=source_id,
        target_id=target_id,
        relationship_type=relationship_type,
        properties=kwargs.get("properties", {}),
        created_at=kwargs.get("created_at", datetime.now(UTC)),
    )
