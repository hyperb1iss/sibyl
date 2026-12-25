"""The link targets of a write, checked alike for REST and MCP."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Set
from typing import Any

from sibyl.auth.authorization import may_retire_row
from sibyl.auth.context import AuthContext
from sibyl_core.models.entities import RelationshipType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.relations import declared_relation_targets, parse_relation_declarations
from sibyl_core.services.graph_read_availability import named_entries
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.graph_write_authority import row_project
from sibyl_core.services.memory_policy import (
    _promoted_entity_retirement_allowed,
    _promoted_entity_scope,
)

# Loads the projects that the caller contributes to, and those that they maintain.
type ProjectGrants = Callable[[], Awaitable[tuple[Set[str], Set[str]]]]


class RelatedTargetNotFoundError(ValueError):
    """A relationship target is absent, or the current reader couldn't open it."""

    def __init__(self, target_id: str) -> None:
        self.target_id = target_id
        super().__init__(f"Related entity not found: {target_id}")


class ReplacementRefusedError(ValueError):
    """The caller may read an entry that they want to replace, but not correct it."""

    def __init__(self, target_id: str, *, outside_projects: bool = False) -> None:
        self.target_id = target_id
        those = (
            "the owner and admins of the organization"
            if outside_projects
            else "its author and the maintainers of its project"
        )
        super().__init__(
            f"Replacing {target_id} takes the right to correct it, which {those} have. "
            "Link to it by its ID alone, or ask one of them"
        )


async def validate_replacements(
    entries: Mapping[str, Any],
    related_to: list[str] | None,
    *,
    reader: ReaderScope,
    projects: ProjectGrants,
    ctx: AuthContext | None,
) -> None:
    """Refuse a link that replaces an entry the caller may not correct.

    A replaced entry leaves the recall of whoever can open the new one, as a
    corrected one does, so both take the same right. A correction reaches no
    entry that the whole organization reads, but an edit does, and it can take
    one out of recall. ``entries`` holds the targets, each of them open to the
    caller.
    """
    replaced = [
        declaration.target_id
        for declaration in parse_relation_declarations(related_to)
        if declaration.relationship_type is RelationshipType.SUPERSEDES
    ]
    if not replaced:
        return
    writable, maintained = await projects()
    for target_id in replaced:
        entry = entries[target_id]
        _, scope, _ = _promoted_entity_scope(entry)
        if scope in {MemoryScope.ORGANIZATION, MemoryScope.PUBLIC}:
            if ctx is None or not await may_retire_row(ctx, entry):
                raise ReplacementRefusedError(target_id, outside_projects=not row_project(entry))
        elif not _promoted_entity_retirement_allowed(
            entity=entry,
            principal_id=reader.user_id,
            writable_projects=writable,
            maintained_projects=maintained,
            accessible_teams=reader.accessible_teams,
            accessible_delegations=reader.accessible_delegations,
        ):
            raise ReplacementRefusedError(target_id)


async def validate_relationship_targets(
    *,
    organization_id: str,
    entity_manager: Any,
    related_to: list[str] | None,
    reader: ReaderScope,
    projects: ProjectGrants,
    ctx: AuthContext | None,
) -> None:
    """Refuse a link to an entry that the caller couldn't open or may not replace.

    One that they couldn't open is refused like an ID that names nothing.
    """
    targets = declared_relation_targets(related_to)
    found = await named_entries(organization_id, targets, reader, entity_manager=entity_manager)
    for target_id in targets:
        if target_id not in found:
            raise RelatedTargetNotFoundError(target_id)
    await validate_replacements(found, related_to, reader=reader, projects=projects, ctx=ctx)


__all__ = [
    "ProjectGrants",
    "RelatedTargetNotFoundError",
    "ReplacementRefusedError",
    "validate_relationship_targets",
    "validate_replacements",
]
