"""Shared scope and lifecycle predicate for public graph rows."""

from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
from typing import Any, Protocol, Self

from sibyl_core.auth.memory_policy import (
    UNREADABLE_PROJECT_ID,
    memory_metadata_read_allowed,
    memory_row_names_audience,
    memory_row_only_reader,
    memory_row_project_id,
    private_scope_granted_for,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import Entity, Relationship
from sibyl_core.models.memory_scope import MemoryScope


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
    accessible_projects: Set[str] | None,
    allowed_memory_scope_keys: Set[str] | None,
    accessible_teams: Set[str] | None = None,
    accessible_delegations: Set[str] | None = None,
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
    accessible_projects: Set[str] | None,
    allowed_memory_scope_keys: Set[str] | None,
    accessible_teams: Set[str] | None = None,
    accessible_delegations: Set[str] | None = None,
) -> bool:
    """Whether this reader could open a row, as far as the row itself says.

    Its project has to be open to them whatever its audience is, as on its own
    page: a team's memory in a project is for those of the team who are in the
    project too. Nobody is in a project that isn't text, so there the audience
    alone decides, and it closes a row that names no other one.
    """
    return (
        _row_project_open(entity, accessible_projects)
        and graph_metadata_recallable(getattr(entity, "metadata", None))
        and graph_row_scope_allowed(
            entity,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
        )
    )


def _row_project_open(row: Entity | Relationship, accessible_projects: Set[str] | None) -> bool:
    project_id = _row_project_id(row)
    return project_id in (None, UNREADABLE_PROJECT_ID) or project_id in (accessible_projects or ())


class GraphRowReader(Protocol):
    """Who an answer is for, as the check on its rows asks about them."""

    def may_open(self, row: Any) -> bool:
        """Whether they could open the row, as far as the row itself says."""
        ...

    def can_read(self, row: Any) -> bool:
        """Whether they are among a row's readers.

        A row is made from others, and this is all that is asked about those.
        An entry that was moved to another project still stands on a memory in
        the old one, which nobody has to be able to open there.
        """
        ...

    def could_open(self, row: Any) -> bool:
        """Whether they could open the row, were it not retired."""
        ...


@dataclass(frozen=True, slots=True)
class ReaderScope:
    """One snapshot of what a caller may read, taken before anything is written.

    Resolving membership per entry let a mid-request change make sibling order
    matter, and re-resolving after persistence meant an auth-store failure
    could raise with rows already in the graph.
    """

    user_id: str | None
    accessible_projects: Set[str] | None
    memory_grants: Set[str] | None
    accessible_teams: Set[str] | None = None
    accessible_delegations: Set[str] | None = None

    @classmethod
    def granted(
        cls,
        principal_id: str | None,
        *,
        accessible_projects: Iterable[str] | None,
        accessible_teams: Iterable[str] | None,
        accessible_delegations: Iterable[str] | None,
        allowed_memory_scope_keys: Iterable[str] | None,
    ) -> Self:
        """The reader that the grants given to a memory service describe."""
        return cls(
            user_id=principal_id,
            accessible_projects=None
            if accessible_projects is None
            else frozenset(accessible_projects),
            memory_grants=None
            if allowed_memory_scope_keys is None
            else frozenset(allowed_memory_scope_keys),
            accessible_teams=frozenset(accessible_teams or ()),
            accessible_delegations=frozenset(accessible_delegations or ()),
        )

    def may_open(self, row: Any) -> bool:
        return graph_row_read_allowed(
            row,
            principal_id=self.user_id,
            accessible_projects=self.accessible_projects,
            allowed_memory_scope_keys=self.memory_grants,
            accessible_teams=self.accessible_teams,
            accessible_delegations=self.accessible_delegations,
        )

    def can_read(self, row: Any) -> bool:
        """Whether the caller is among a row's readers, retired rows included."""
        return graph_row_scope_allowed(
            row,
            principal_id=self.user_id,
            accessible_projects=self.accessible_projects,
            allowed_memory_scope_keys=self.memory_grants,
            accessible_teams=self.accessible_teams,
            accessible_delegations=self.accessible_delegations,
        )

    def could_open(self, row: Any) -> bool:
        return _row_project_open(row, self.accessible_projects) and self.can_read(row)


@dataclass(frozen=True, slots=True)
class ReaderByOneRule:
    """A reader whose one rule decides about a row and about what it was made from."""

    rule: Callable[[Any], bool]

    def may_open(self, row: Any) -> bool:
        return self.rule(row)

    def can_read(self, row: Any) -> bool:
        return self.rule(row)

    def could_open(self, row: Any) -> bool:
        return self.rule(row)


def every_reader_may_open(row: Entity, other: Entity) -> bool:
    """Whether everybody among the readers of ``row`` could open ``other`` too.

    Asks for somebody who is in the audience that ``row`` names and was given
    nothing else, as far as the two rows say.
    """
    metadata = row.metadata or {}
    scope, key = metadata.get("memory_scope"), str(metadata.get("scope_key"))
    project = _row_project_id(row)
    reader = ReaderScope(
        user_id="any-reader",
        accessible_projects={project} if project else set(),
        memory_grants=None,
        accessible_teams={key} if scope == MemoryScope.TEAM else set(),
        accessible_delegations={key} if scope == MemoryScope.DELEGATED else set(),
    )
    return reader.can_read(row) and reader.may_open(other)
