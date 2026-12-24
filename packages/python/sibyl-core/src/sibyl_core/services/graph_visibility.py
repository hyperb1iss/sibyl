"""Shared scope and lifecycle predicate for public graph rows."""

from sibyl_core.auth.memory_policy import (
    memory_metadata_read_allowed,
    memory_row_names_audience,
    memory_row_only_reader,
    memory_row_project_id,
    private_scope_granted_for,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import Entity, Relationship


def _row_project_id(row: Entity | Relationship) -> str | None:
    # A task that was only just made has its project beside its metadata.
    return getattr(row, "project_id", None) or memory_row_project_id(
        getattr(row, "metadata", None),
        entity_type=getattr(getattr(row, "entity_type", None), "value", None),
        entity_id=getattr(row, "id", None),
    )


def graph_row_only_reader(row: Entity) -> str | None:
    """The one person who may read a stored row, or None when it has another audience.

    Whoever checks a write to the row passes this on, because what nobody else
    can see is its reader's to change.
    """
    return memory_row_only_reader(
        getattr(row, "metadata", None),
        row_author_id=getattr(row, "created_by", None),
        row_project_id=_row_project_id(row),
    )


def graph_row_scope_allowed(
    row: Entity | Relationship,
    *,
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
) -> bool:
    """Whether this reader is in a graph row's audience.

    An edge that names no audience is read by whoever can read both its ends,
    because an edge records no writer. That half is the caller's: every surface
    returns an edge only between nodes this predicate already admitted.
    """
    metadata = getattr(row, "metadata", None)
    row_project_id = _row_project_id(row)
    if isinstance(row, Relationship) and not memory_row_names_audience(
        metadata, row_project_id=row_project_id
    ):
        return True
    return memory_metadata_read_allowed(
        metadata,
        principal_id=principal_id,
        row_author_id=getattr(row, "created_by", None),
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        private_scope_granted=private_scope_granted_for(
            allowed_memory_scope_keys, principal_id=principal_id
        ),
        row_project_id=row_project_id,
    )


def graph_row_read_allowed(
    entity: Entity | Relationship,
    *,
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
) -> bool:
    # A visualization node carries the entity's label and metadata bag, so a
    # private memory reaches the picture as a readable title unless the same
    # scope rule that governs search is applied here too. Work items are
    # deliberately unstamped, so their project is the channel that gates them.
    return graph_metadata_recallable(getattr(entity, "metadata", None)) and graph_row_scope_allowed(
        entity,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
