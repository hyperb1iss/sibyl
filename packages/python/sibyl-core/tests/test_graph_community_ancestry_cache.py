"""A view's fingerprint names what the reader sees, whatever its order."""

from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph_proof import GraphDigests, ProvenGraph
from sibyl_core.services.graph_visibility import ReaderByOneRule


def fingerprint(order: tuple[str, ...] = ("one", "two"), *, hidden: str = "", **moved: str) -> str:
    """Draw the same two linked rows, listed in an order and at some digest."""
    entities = {key: Entity(id=key, name=key, entity_type=EntityType.TASK) for key in order}
    edge = Relationship(
        id="edge",
        source_id="one",
        target_id="two",
        relationship_type=RelationshipType.RELATED_TO,
    )
    graph = ProvenGraph(
        "org-fingerprint",
        digests=GraphDigests(
            entities={key: moved.get(key, "stored") for key in order},
            relationships={"edge": moved.get("edge", "stored")},
        ),
        entities=entities,
        relationships={"edge": edge},
    )
    return graph.reader_view(ReaderByOneRule(lambda row: row.id != hidden)).fingerprint


def test_view_fingerprint_ignores_order_but_tracks_content() -> None:
    initial = fingerprint()

    assert fingerprint(("two", "one")) == initial
    changed = {
        fingerprint(one="replaced"),
        fingerprint(two="replaced"),
        fingerprint(edge="replaced"),
        fingerprint(hidden="edge"),
        fingerprint(hidden="two"),
    }
    assert len(changed) == 5
    assert initial not in changed
