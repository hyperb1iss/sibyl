"""Conditions that make the database read only the rows a search can answer with.

A search reads the best few rows, and the checks in Python then drop what wasn't
asked for or what the reader may not open. If only they did, the rows of other
projects could take every place, and a search in one project would find nothing.

Each condition lets through every row that the checks would keep, and maybe more.
The checks still decide.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.memory_pipeline.lifecycle import (
    RECALL_EXCLUDED_LIFECYCLE_STATES,
    RECALL_EXCLUDED_REVIEW_STATES,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.tasks import TaskStatus
from sibyl_core.services.graph_visibility import GraphRowReader, ReaderScope

# Plain comparisons only. On SurrealDB 3.2.4, `!field`, `??` and `?:` are not
# pushed into the scan and decode every row they test: on 5,000 rows they cost
# 2 to 27 times the same test written with `=` and `IN`, and turned a 12 ms
# expansion hydration into 336 ms. Absent and empty are spelled out instead,
# since the read rule treats NONE, NULL and '' alike.
_ABSENT = "[NONE, NULL]"
_BLANK = "[NONE, NULL, '']"
# Rows from before Sibyl 1.3 can have their metadata in a copy, which only Python
# reads. What such a row lacks, the copy may have.
_HAS_COPY = f"attributes.{METADATA_COPY_KEY} NOT IN {_ABSENT}"
# Rows with one of these are for the people that they name, in whatever project
# they are.
_CLOSED_MEMORY_SCOPES = (
    MemoryScope.PRIVATE.value,
    MemoryScope.TEAM.value,
    MemoryScope.DELEGATED.value,
)
_KEYED_MEMORY_SCOPES = (
    MemoryScope.PROJECT.value,
    MemoryScope.TEAM.value,
    MemoryScope.DELEGATED.value,
)


@dataclass(frozen=True, slots=True)
class RowFilter:
    """A condition on rows of `entity`, with its parameters."""

    where: str = "true"
    params: Mapping[str, Any] = field(default_factory=dict)
    # The table, or the records that an index finds and that are the same rows and
    # more. For a read that would otherwise go through the whole table.
    source: str = "entity"

    def also(self, condition: str, **params: Any) -> RowFilter:
        return replace(
            self, where=f"{self.where} AND {condition}", params={**self.params, **params}
        )


EVERY_ROW = RowFilter()
# One OR over the same conditions makes the server read the whole table.
_BY_PROJECT = "array::distinct(array::flatten([{}]))".format(
    ", ".join(
        f"(SELECT VALUE id FROM entity WHERE {condition})"
        for condition in (
            "project_id IN $project_ids",
            "project_id = NONE",
            "project_id = ''",
            "uuid IN $project_ids",
        )
    )
)


# A row that a correction or a newer text took out of recall. No search returns it.
_CURRENT = (
    "attributes.lifecycle_state NOT IN $retired_states"
    " AND attributes.review_state NOT IN $retired_reviews"
)


def _row_scope_is(test: str) -> str:
    """The row's scope passes `test`: the bag's stamp, else the column."""
    return (
        f"(attributes.memory_scope {test}"
        f" OR (attributes.memory_scope IN {_ABSENT} AND memory_scope {test}))"
    )


def rows_of_projects(
    project_ids: Iterable[str] | None, *, owner: str | None, scope_keys: Iterable[str]
) -> RowFilter:
    """Narrow a read to these projects, or to any, without losing project-less rows.

    A row addressed to a project, by its column, its bag, or a project row's own
    id, is read when it is one of these, unless it is kept for somebody else: a
    private row or one of a team can be in a project too. A project-less row has
    no project to narrow by, so it is read when the read rule could admit it: the
    reader's own private row, a row they wrote that carries no scope, a row keyed
    to one of their projects, teams or delegations, a page kept for the whole
    organization, or a row from before Sibyl 1.3 that may name its readers in a
    copy of its metadata, which only the gate can read. Narrowing by project
    alone hid all of them from every reader holding a project, while a reader
    holding none got no narrowing and saw them.

    Everything else stays out of the pool, another member's private row above
    all, so it can neither take a lane slot from a readable row nor depend on
    the Python gate alone to stay hidden. So does a row that was archived, or
    replaced by a newer one. The gate still decides; this clause only has to
    never drop a row it would admit.
    """
    params: dict[str, Any] = {
        "closed_memory_scopes": list(_CLOSED_MEMORY_SCOPES),
        "retired_states": sorted(RECALL_EXCLUDED_LIFECYCLE_STATES),
        "retired_reviews": sorted(RECALL_EXCLUDED_REVIEW_STATES),
    }
    scopeless = f"attributes.memory_scope IN {_ABSENT} AND memory_scope IN {_ABSENT}"
    readable = [
        _row_scope_is(f"= '{MemoryScope.ORGANIZATION.value}'"),
        # The copy counts for every key that the row's metadata lacks.
        f"({_HAS_COPY} AND attributes.memory_scope IN {_ABSENT})",
    ]
    if owner:
        # An unscoped row belongs to its writer: the column, or the bag when the
        # column is empty, the same fallback Entity.created_by takes.
        readable.append(
            "((created_by = $projectless_owner"
            f" OR (created_by IN {_BLANK} AND attributes.created_by = $projectless_owner))"
            f" AND {scopeless})"
        )
        # A private row's owner is principal_id, or scope_key when that is
        # empty, the same fallback memory_metadata_read_allowed takes.
        private = _row_scope_is(f"= '{MemoryScope.PRIVATE.value}'")
        readable.append(
            "((attributes.principal_id = $projectless_owner"
            f" OR (attributes.principal_id IN {_BLANK}"
            f" AND attributes.scope_key = $projectless_owner)) AND {private})"
        )
        params["projectless_owner"] = owner
    if keys := list(scope_keys):
        keyed = _row_scope_is("IN $keyed_memory_scopes")
        readable.append(f"(attributes.scope_key IN $projectless_scope_keys AND {keyed})")
        params["keyed_memory_scopes"] = list(_KEYED_MEMORY_SCOPES)
        params["projectless_scope_keys"] = keys
    for_the_reader = " OR ".join(readable)
    for_everybody = (
        f"(attributes.memory_scope NOT IN {_ABSENT}"
        " AND attributes.memory_scope NOT IN $closed_memory_scopes)"
        f" OR (attributes.memory_scope IN {_ABSENT}"
        " AND memory_scope NOT IN $closed_memory_scopes)"
    )
    project_row = EntityType.PROJECT.value
    in_none = (
        f"project_id IN {_BLANK} AND attributes.project_id IN {_BLANK}"
        f" AND entity_type != '{project_row}'"
    )
    in_a_project = f"!({in_none})"
    source = EVERY_ROW.source
    if project_ids is not None:
        params["project_ids"] = named = list(project_ids)
        in_a_project = (
            "project_id IN $project_ids OR attributes.project_id IN $project_ids"
            f" OR (uuid IN $project_ids AND entity_type = '{project_row}')"
        )
        # The rows of many projects are most of the table, and reading them one
        # by one takes longer than the table does.
        if len(named) == 1:
            source = _BY_PROJECT
    return RowFilter(
        where=(
            f"((({in_a_project}) AND ({for_everybody} OR {for_the_reader}))"
            f" OR ({in_none} AND ({for_the_reader}))) AND {_CURRENT}"
        ),
        params=params,
        source=source,
    )


def rows_open_to(reader: GraphRowReader, *, project: str | None = None) -> RowFilter:
    """The rows that this reader could open, in one project if it is named."""
    if not isinstance(reader, ReaderScope):
        return EVERY_ROW
    projects = reader.accessible_projects if project is None else {project}
    return rows_of_projects(
        None if projects is None else sorted(projects),
        owner=reader.user_id,
        scope_keys=sorted(
            {
                *(projects or ()),
                *(reader.accessible_teams or ()),
                *(reader.accessible_delegations or ()),
            }
        ),
    )


def rows_open_to_writer(entry: Entity) -> RowFilter:
    """The rows that whoever wrote this entry could open, in whatever project they are.

    Which projects those are isn't known where an entry is stored.
    """
    audience = {str(key) for key in (entry.metadata.get("scope_key"),) if key}
    return rows_open_to(
        ReaderScope(
            user_id=str(entry.metadata.get("principal_id") or entry.created_by or "") or None,
            accessible_projects=None,
            memory_grants=None,
            accessible_teams=audience,
        )
    )


def _mentions(value: str, param: str) -> str:
    """A text, or one text in a list, has this one in it, in any case.

    A cast takes whatever the field holds, and a list becomes one text.
    """
    return f"string::contains(string::lowercase(<string>({value})), ${param})"


def _plain(text: str | None) -> str | None:
    """The text in small letters, if the database compares it as Python does."""
    if not text or not text.isascii() or not text.isprintable() or set(text) & set("'\"\\"):
        return None
    return text.lower()


def rows_asked_for(
    rows: RowFilter,
    *,
    status: str | None = None,
    category: str | None = None,
    language: str | None = None,
    assignee: str | None = None,
    source: str | None = None,
    since: datetime | None = None,
    as_of: datetime | None = None,
) -> RowFilter:
    """Add what else a search was asked for to the rows that it reads."""
    if status := _plain(status):
        stored = "attributes.status ?? status ?? ''"
        asked = [part.strip() for part in status.split(",")]
        ways = [f"string::lowercase(<string>({stored})) IN $asked_statuses", _HAS_COPY]
        params: dict[str, Any] = {"asked_statuses": asked}
        if TaskStatus.TODO in asked:
            # A task whose status is none of the known ones reads as to do.
            ways.append(f"(entity_type = 'task' AND ({stored}) NOT IN $task_statuses)")
            params["task_statuses"] = [known.value for known in TaskStatus]
        rows = rows.also(f"({' OR '.join(ways)})", **params)
    for key, text in (("category", category), ("languages", language), ("assignees", assignee)):
        if wanted := _plain(text):
            param = f"asked_{key}"
            rows = rows.also(
                f"({_mentions(f"attributes.{key} ?? ''", param)} OR {_HAS_COPY})", **{param: wanted}
            )
    if source:
        rows = rows.also(
            f"(source_id = $asked_source OR attributes.source_id = $asked_source OR {_HAS_COPY})",
            asked_source=source,
        )
    if since:
        rows = rows.also("created_at >= $asked_since", asked_since=since)
    if as_of:
        rows = rows.also("created_at <= $asked_as_of", asked_as_of=as_of)
    return rows
