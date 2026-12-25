"""Who can open one row, asked about everybody who reads another."""

from __future__ import annotations

from typing import Any

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_visibility import every_reader_may_open


def row(**metadata: Any) -> Entity:
    return Entity(
        id="row", entity_type=EntityType.TASK, name="Row", created_by="ada", metadata=metadata
    )


LANES, DOCKS = {"project_id": "lanes"}, {"project_id": "docks"}
IN_LANES = {**LANES, "memory_scope": "project", "scope_key": "lanes"}
TEAM = {"memory_scope": "team", "scope_key": "crew"}
OTHER_TEAM = {"memory_scope": "team", "scope_key": "guests"}
HANDED = {"memory_scope": "delegated", "scope_key": "errand"}
EVERYONE = {"memory_scope": "organization"}
ADAS = {"memory_scope": "private", "principal_id": "ada"}


@pytest.mark.parametrize(
    ("readers_of", "other", "expected"),
    [
        (LANES, LANES, True),
        (IN_LANES, LANES, True),
        (LANES, DOCKS, False),
        (LANES, {**LANES, **ADAS}, False),
        (LANES, {**LANES, **TEAM}, False),
        (LANES, {**LANES, "excluded_from_recall": True}, False),
        (LANES, EVERYONE, True),
        (TEAM, TEAM, True),
        (TEAM, OTHER_TEAM, False),
        (TEAM, LANES, False),
        ({**LANES, **TEAM}, LANES, True),
        (HANDED, HANDED, True),
        (HANDED, TEAM, False),
        (EVERYONE, LANES, False),
        ({**LANES, "memory_scope": "nonsense"}, LANES, False),
    ],
)
def test_every_reader_of_one_row_can_open_the_other(
    readers_of: dict[str, Any], other: dict[str, Any], expected: bool
) -> None:
    assert every_reader_may_open(row(**readers_of), row(**other)) is expected
