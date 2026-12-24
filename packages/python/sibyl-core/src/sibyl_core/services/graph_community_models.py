"""The part of an organization's graph that one reader may see."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from sibyl_core.models.entities import Entity, Relationship


@dataclass
class GraphSnapshot:
    """The rows of one reader's view, most recently changed first."""

    entities: list[Entity]
    relationships: list[Relationship]
    entity_by_id: dict[str, Entity]
    # Names the content of these rows, whatever their order. A caller that
    # holds something drawn from a view compares it to know if it still stands.
    fingerprint: str
    # How often each entity was recalled, for those that were.
    recalled: Mapping[str, int] = field(default_factory=dict, compare=False, repr=False)
