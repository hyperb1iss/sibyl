"""The link targets of a write, checked alike for REST and MCP."""

from __future__ import annotations

from typing import Any

from sibyl_core.models.relations import declared_relation_targets
from sibyl_core.services.graph_read_availability import named_entries
from sibyl_core.services.graph_visibility import ReaderScope


class RelatedTargetNotFoundError(ValueError):
    """A relationship target is absent, or the current reader couldn't open it."""

    def __init__(self, target_id: str) -> None:
        self.target_id = target_id
        super().__init__(f"Related entity not found: {target_id}")


async def validate_relationship_targets(
    *,
    organization_id: str,
    entity_manager: Any,
    related_to: list[str] | None,
    reader: ReaderScope,
) -> None:
    """Refuse a target that is absent and one the caller couldn't open with the same error."""
    targets = declared_relation_targets(related_to)
    found = await named_entries(organization_id, targets, reader, entity_manager=entity_manager)
    for target_id in targets:
        if target_id not in found:
            raise RelatedTargetNotFoundError(target_id)


__all__ = ["RelatedTargetNotFoundError", "validate_relationship_targets"]
