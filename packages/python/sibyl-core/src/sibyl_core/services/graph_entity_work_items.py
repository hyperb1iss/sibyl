"""Work-item projections and aggregate reads for graph entities."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import Any

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import Epic
from sibyl_core.services.graph_common import normalize_graph_records as normalize_records
from sibyl_core.services.graph_entity_search import _EntitySearchManager
from sibyl_core.services.graph_records import (
    _RELATED_ENTITY_PROJECTION_FIELDS,
    _entity_from_row,
    _entity_select_fields,
    _entity_to_task,
    _int_value,
    _surreal_indexed_field_missing,
    entity_type_literal,
)
from sibyl_core.services.graph_search import count_task_status as _count_task_status
from sibyl_core.services.graph_search import (
    entity_matches_list_filters as _entity_matches_list_filters,
)
from sibyl_core.services.graph_search import finalize_task_progress as _finalize_task_progress
from sibyl_core.services.graph_search import lower_filter_values as _lower_filter_values
from sibyl_core.services.graph_search import lower_sequence_values as _lower_sequence_values
from sibyl_core.services.graph_search import metadata_scalar as _metadata_scalar
from sibyl_core.services.graph_search import new_task_progress as _new_task_progress
from sibyl_core.services.graph_search import task_priority_rank as _task_priority_rank

# A row with neither a scope nor a project is its writer's own. A project's own
# row carries neither and is read through its id. A row from before Sibyl 1.3 may
# name them in a copy of its metadata, which only the row-level rule can read.
_NAMES_NO_AUDIENCE = (
    "(entity_type != 'project'"
    " AND (attributes.memory_scope ?? memory_scope) IN [NONE, NULL]"
    " AND project_id IN [NONE, NULL, ''] AND attributes.project_id IN [NONE, NULL, '']"
    f" AND attributes.{METADATA_COPY_KEY} IN [NONE, NULL])"
)


def _private_memory_clauses(
    *,
    exclude_private_memory: bool,
    private_memory_owner: str | None,
    params: dict[str, object],
) -> list[str]:
    """Keep a reader's own private rows and drop everyone else's in SurrealQL.

    The row-level rule (``memory_metadata_read_allowed``) still runs on what
    comes back; these predicates only remove rows it would deny anyway, so a
    list window arrives mostly visible instead of mostly filtered. Scope and
    owner coalesce ``attributes`` over the column, the way the entity reader
    does. The owner is the principal, or the scope key where no principal is
    stamped, as in that rule. A private row with neither is left for it.
    """
    if exclude_private_memory:
        return [
            "(attributes.memory_scope ?? memory_scope) != 'private'",
            f"NOT {_NAMES_NO_AUDIENCE}",
        ]
    if private_memory_owner is not None:
        params["private_memory_owner"] = private_memory_owner
        return [
            "NOT ((attributes.memory_scope ?? memory_scope) = 'private'"
            " AND (attributes.principal_id ?: attributes.scope_key) != NONE"
            " AND (attributes.principal_id ?: attributes.scope_key) != $private_memory_owner)",
            f"NOT ({_NAMES_NO_AUDIENCE}"
            " AND created_by != $private_memory_owner"
            " AND attributes.created_by != $private_memory_owner)",
        ]
    return []


def _shared_memory_clauses(
    shared_audiences: Collection[Sequence[str]] | None, params: dict[str, object]
) -> list[str]:
    """Drop rows kept for a team, a delegation or a project the reader isn't in.

    ``shared_audiences`` lists the ``(scope, scope key)`` pairs the reader is
    in, as the row-level rule answers for them. As with private rows, that rule
    still decides about what comes back, and a row with no stamped key is left
    for it.
    """
    if shared_audiences is None:
        return []
    params["shared_audiences"] = [list(audience) for audience in shared_audiences]
    return [
        "NOT ((attributes.memory_scope ?? memory_scope) IN ['project', 'team', 'delegated']"
        " AND attributes.scope_key != NONE"
        " AND [attributes.memory_scope ?? memory_scope, attributes.scope_key]"
        " NOT IN $shared_audiences)"
    ]


def _summary_tasks(value: object) -> list[Entity]:
    """A bucket's rows as entities."""
    return [_entity_from_row(dict(row)) for row in _summary_rows(value)]


def _summary_rows(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


# Takes rows by id and returns the ones a reader may see.
RowsReadable = Callable[[Mapping[str, Entity]], Awaitable[Mapping[str, Entity]]]

# Status is read as the entity reader reads it (attributes over the column)
# where it is displayed or grouped, and as the plain column where it selects
# rows, so each bucket stays on idx_entity_type_status_updated or
# idx_entity_type_project_updated instead of filtering the whole project.
# A bucket's rows carry what the read rule judges a row by.
_SUMMARY_TASK_FIELDS = (
    ", ".join(f"{column} AS {alias}" for column, alias in _RELATED_ENTITY_PROJECTION_FIELDS)
    + " OMIT attributes.content"
)
_SUMMARY_TASK_SCOPE = "group_id = $group_id AND entity_type = 'task' AND project_id = $project_id"
_SUMMARY_OPEN = "(status IS NONE OR status NOT IN ['done', 'archived'])"
_SUMMARY_BUCKETS = {
    "doing": ("status = 'doing'", "$actionable_limit"),
    "blocked": ("status = 'blocked'", "$actionable_limit"),
    "review": ("status = 'review'", "$actionable_limit"),
    "recent": (
        "(status IS NONE OR status NOT IN ['doing', 'blocked', 'review'])",
        "$actionable_limit",
    ),
    "critical": (f"{_SUMMARY_OPEN} AND priority = 'critical'", "$critical_limit"),
    "high": (f"{_SUMMARY_OPEN} AND priority = 'high'", "$critical_limit"),
    "flagged": (
        f"{_SUMMARY_OPEN} AND (priority IS NONE OR priority NOT IN ['critical', 'high'])"
        " AND string::contains(string::uppercase(name), 'CRITICAL')",
        "$critical_limit",
    ),
}
_SUMMARY_STATUS_COUNTS = (
    "SELECT attributes.status ?? status AS status, count() AS n FROM entity"
    f" WHERE {_SUMMARY_TASK_SCOPE} GROUP BY status"
)


def _project_summary_selects(reader_clauses: Sequence[str]) -> dict[str, str]:
    """The selects of a project summary, by the key each answers under.

    ``reader_clauses`` narrow the buckets, which name tasks. The counts name
    nothing and cover the whole project for every reader.
    """
    narrowed = "".join(f" AND {clause}" for clause in reader_clauses)
    return {
        "status_counts": _SUMMARY_STATUS_COUNTS,
        **{
            bucket: f"SELECT {_SUMMARY_TASK_FIELDS} FROM entity"
            f" WHERE {_SUMMARY_TASK_SCOPE} AND {condition}{narrowed}"
            f" ORDER BY updated_at DESC LIMIT {limit}"
            for bucket, (condition, limit) in _SUMMARY_BUCKETS.items()
        },
    }


class _EntityWorkItemManager(_EntitySearchManager):
    async def list_epics_for_project(
        self,
        project_id: str,
        status: str | None = None,
        limit: int = 50,
        enrich_progress: bool = False,
        exclude_private_memory: bool = False,
        private_memory_owner: str | None = None,
        shared_audiences: Collection[Sequence[str]] | None = None,
    ) -> list[Entity]:
        return await self.list_by_type(
            EntityType.EPIC,
            project_id=project_id,
            status=status,
            limit=limit,
            enrich_epic_progress=enrich_progress,
            exclude_private_memory=exclude_private_memory,
            private_memory_owner=private_memory_owner,
            shared_audiences=shared_audiences,
        )

    async def get_epic_progress(self, epic_id: str, *, readable: RowsReadable) -> dict[str, Any]:
        """How far an epic's tasks are, counting the ones that ``readable`` returns."""
        rows = await self._client.execute_query(
            f"SELECT {_SUMMARY_TASK_FIELDS} FROM entity WHERE group_id = $group_id"
            " AND entity_type = 'task' AND parent_task_id = $epic_id;",
            group_id=self._group_id,
            epic_id=epic_id,
        )
        tasks = _summary_tasks(normalize_records(rows))
        counters = _new_task_progress()
        for task in (await readable({task.id: task for task in tasks})).values():
            _count_task_status(counters, _metadata_scalar(task, "status"))
        return _finalize_task_progress(counters)

    async def list_subtasks(
        self,
        parent_task_id: str,
        *,
        status: str | None = None,
        limit: int = 100,
        include_archived: bool = True,
    ) -> list[Entity]:
        """List the child tasks of a parent task (a task with children is an epic)."""
        return await self.list_by_type(
            EntityType.TASK,
            parent_task_id=parent_task_id,
            status=status,
            limit=limit,
            include_archived=include_archived,
        )

    async def derive_epic_from_task(self, parent_task_id: str) -> Epic | None:
        """View a task-with-children as an epic, status derived from its subtasks.

        Returns ``None`` when the parent task does not exist. This is a read-only
        projection (W14): it never writes, leaves the stored Epic entity and
        ``epic_id`` untouched, and reuses the U1 subtask query for the children.
        """
        try:
            parent = await self.get(parent_task_id)
        except KeyError:
            return None
        children = await self.list_subtasks(parent_task_id)
        return Epic.derived_from_task(
            _entity_to_task(parent),
            [_entity_to_task(child) for child in children],
        )

    async def get_project_summary(
        self,
        project_id: str,
        *,
        readable: RowsReadable,
        exclude_private_memory: bool = False,
        private_memory_owner: str | None = None,
        shared_audiences: Collection[Sequence[str]] | None = None,
        actionable_limit: int = 5,
        critical_limit: int = 3,
        epic_limit: int = 3,
    ) -> dict[str, Any]:
        """Roll a project's tasks up to counts and a few actionable rows.

        One statement answers it: status counts grouped in the database, and
        each actionable bucket (doing, blocked, review, the rest) and each
        critical bucket as its own ordered, limited select on the project
        index. This used to page every task of the project with SELECT *
        and reduce the rows in Python; the hub project paid 1,150 rows over
        three restarted pages to fill five slots.

        A task or an epic is named only when ``readable`` returns it. The other
        reader arguments narrow the statements as in ``list_by_type``, so that
        rows the reader may not see take no slot from ones they may. Counts and
        epic progress cover every task, whoever asks.
        """
        params: dict[str, object] = {}
        selects = _project_summary_selects(
            [
                *_private_memory_clauses(
                    exclude_private_memory=exclude_private_memory,
                    private_memory_owner=private_memory_owner,
                    params=params,
                ),
                *_shared_memory_clauses(shared_audiences, params),
            ]
        )
        statement = ", ".join(f"{key}: ({select})" for key, select in selects.items())
        rows = normalize_records(
            await self._client.execute_query(
                f"RETURN {{ {statement} }};",
                group_id=self._group_id,
                project_id=project_id,
                actionable_limit=max(int(actionable_limit), 1),
                critical_limit=max(int(critical_limit), 1),
                **params,
            )
        )
        payload: dict[str, Any] = rows[0] if rows else {}

        # Keyed the way count_by_status keys its counts: a status-less task is
        # todo and the key is lowercase, so the summary and the completion
        # counters the write path maintains read one task the same way.
        status_counts: dict[str, int] = {}
        for row in _summary_rows(payload.get("status_counts")):
            status_value = str(row.get("status") or "todo").lower()
            status_counts[status_value] = status_counts.get(status_value, 0) + _int_value(
                row.get("n")
            )

        buckets = {name: _summary_tasks(payload.get(name)) for name in _SUMMARY_BUCKETS}
        listed_epics = await self.list_epics_for_project(
            project_id,
            limit=epic_limit,
            enrich_progress=False,
            exclude_private_memory=exclude_private_memory,
            private_memory_owner=private_memory_owner,
            shared_audiences=shared_audiences,
        )
        named = [task for tasks in buckets.values() for task in tasks] + listed_epics
        shown = await readable({entity.id: entity for entity in named}) if named else {}

        def task_infos(*names: str) -> list[dict[str, Any]]:
            """The buckets' tasks in order, each once."""
            tasks = {
                task.id: {
                    "id": task.id,
                    "name": task.name,
                    "status": str(_metadata_scalar(task, "status") or "todo"),
                    "priority": str(_metadata_scalar(task, "priority") or ""),
                }
                for name in names
                for task in buckets[name]
                if task.id in shown
            }
            return list(tasks.values())

        actionable = task_infos("doing", "blocked", "review", "recent")[:actionable_limit]
        critical_tasks = task_infos("critical", "high", "flagged")
        critical_tasks.sort(key=_task_priority_rank)

        epics: list[dict[str, Any]] = []
        shown_epics = [epic for epic in listed_epics if epic.id in shown]
        epic_progress = (
            await self._epic_progress_map({epic.id for epic in shown_epics}, project_id=project_id)
            if shown_epics
            else {}
        )
        for epic in shown_epics:
            progress = epic_progress.get(epic.id, {})
            total_tasks = int(progress.get("total_tasks", 0))
            completed_tasks = int(progress.get("completed_tasks", 0))
            epics.append(
                {
                    "id": epic.id,
                    "name": epic.name,
                    "status": (epic.metadata or {}).get("status") or "planning",
                    "progress_pct": round(
                        (completed_tasks / total_tasks * 100) if total_tasks > 0 else 0,
                        1,
                    ),
                    "total_tasks": total_tasks,
                }
            )

        total = sum(status_counts.values())
        done = status_counts.get("done", 0)
        return {
            "status_counts": status_counts,
            "total_tasks": total,
            "progress_pct": round((done / total * 100) if total > 0 else 0, 1),
            "actionable_tasks": actionable,
            "critical_tasks": critical_tasks[:critical_limit],
            "epics": epics,
        }

    async def count_by_status(
        self,
        entity_type: EntityType,
        *,
        project_id: str | None = None,
        epic_id: str | None = None,
    ) -> dict[str, int]:
        """Count rows of one type per status in a single aggregate statement.

        Archived rows are included and a row without a status counts as todo,
        the same reading list_by_type's callers apply to task metadata. The
        scope filters are exact column matches, the same predicates
        list_by_type uses, so the aggregate stays on the compound
        (entity_type, project_id, ...) indexes; rows written before the
        columns existed were promoted by graph migrations 7 and 36.
        """
        where_clauses = [
            "group_id = $group_id",
            "entity_type = $entity_type",
        ]
        query_params: dict[str, object] = {
            "group_id": self._group_id,
            "entity_type": entity_type.value,
        }
        if project_id is not None:
            where_clauses.append("project_id = $project_id")
            query_params["project_id"] = project_id
        if epic_id is not None:
            where_clauses.append("(parent_task_id = $parent_task_id OR epic_id = $epic_id)")
            query_params["epic_id"] = epic_id
            query_params["parent_task_id"] = epic_id
        rows = normalize_records(
            await self._client.execute_query(
                f"""
                SELECT status, count() AS total
                FROM entity
                WHERE {" AND ".join(where_clauses)}
                GROUP BY status;
                """,
                **query_params,
            )
        )
        counts: dict[str, int] = {}
        for row in rows:
            status = str(row.get("status") or "todo").lower()
            total = row.get("total")
            counts[status] = counts.get(status, 0) + (
                int(total) if isinstance(total, int | float) and not isinstance(total, bool) else 0
            )
        return counts

    async def list_by_type(
        self,
        entity_type: EntityType,
        *,
        limit: int = 100,
        offset: int = 0,
        project_id: str | None = None,
        epic_id: str | None = None,
        no_epic: bool = False,
        parent_task_id: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        complexity: str | None = None,
        feature: str | None = None,
        tags: Sequence[str] | None = None,
        include_archived: bool = False,
        enrich_epic_progress: bool = False,
        include_content: bool = True,
        exact_window: bool = False,
        exclude_private_memory: bool = False,
        private_memory_owner: str | None = None,
        shared_audiences: Collection[Sequence[str]] | None = None,
    ) -> list[Entity]:
        """List one type newest-first, with ``offset`` counting visible rows.

        Every column filter is an exact predicate, so the database page is the
        page; only the Python-side tag filter restarts the walk at ``START 0``
        to keep the visible offset exact. ``exact_window``
        instead addresses the ordered index directly: one statement of
        ``limit`` rows from ``START offset``, no recheck, no fill. A caller
        paging a large type reads O(limit) per page that way and runs the
        recheck on the rows it gets back. ``exclude_private_memory`` and
        ``private_memory_owner`` push the reader's private-scope rule into
        the statement (see ``_private_memory_clauses``), and
        ``shared_audiences`` the scopes of teams, delegations and projects
        (see ``_shared_memory_clauses``).
        """
        if limit <= 0:
            return []

        status_values = _lower_filter_values(status)
        priority_values = _lower_filter_values(priority)
        complexity_values = _lower_filter_values(complexity)
        tag_values = _lower_sequence_values(tags)
        # Every filter below is an exact column predicate, so the database
        # page is the page: only tags (Python-only) force a restart from the
        # first row. The old "or missing" branches admitted rows the recheck
        # then dropped, which also pushed the planner off the compound
        # (entity_type, project_id, ...) index onto a walk of every row of
        # the type.
        requires_recheck = bool(tag_values)
        target_count = max(int(offset), 0) + max(int(limit), 1) if requires_recheck else limit
        query_offset = 0 if requires_recheck else max(int(offset), 0)
        page_size = min(max(target_count, 1), 1000)
        entities: list[Entity] = []
        seen_entity_ids: set[str] = set()
        seen_pages: set[tuple[str | None, ...]] = set()
        where_clauses = [
            "group_id = $group_id",
            "entity_type = $entity_type",
        ]
        query_params: dict[str, object] = {
            "group_id": self._group_id,
            "entity_type": entity_type.value,
        }

        if project_id is not None:
            where_clauses.append("project_id = $project_id")
            query_params["project_id"] = project_id
        if epic_id is not None:
            where_clauses.append("(parent_task_id = $parent_task_id OR epic_id = $epic_id)")
            query_params["epic_id"] = epic_id
            query_params["parent_task_id"] = epic_id
        if no_epic:
            where_clauses.append(
                "("
                + _surreal_indexed_field_missing("parent_task_id")
                + " AND "
                + _surreal_indexed_field_missing("epic_id")
                + ")"
            )
        if parent_task_id is not None:
            where_clauses.append("parent_task_id = $parent_task_id")
            query_params["parent_task_id"] = parent_task_id
        if status_values:
            where_clauses.append("status IN $status_values")
            query_params["status_values"] = status_values
        if priority_values:
            where_clauses.append("priority IN $priority_values")
            query_params["priority_values"] = priority_values
        if complexity_values:
            where_clauses.append("complexity IN $complexity_values")
            query_params["complexity_values"] = complexity_values
        if feature:
            where_clauses.append("feature = $feature")
            query_params["feature"] = feature.lower()
        # A status filter already says whether archived rows are wanted.
        if not include_archived and not status_values:
            where_clauses.append("(status IS NONE OR status = '' OR status != 'archived')")
        where_clauses.extend(
            _private_memory_clauses(
                exclude_private_memory=exclude_private_memory,
                private_memory_owner=private_memory_owner,
                params=query_params,
            )
        )
        where_clauses.extend(_shared_memory_clauses(shared_audiences, query_params))
        select_fields = _entity_select_fields(include_content)
        statement = f"""
            SELECT {select_fields}
            FROM entity
            WHERE {" AND ".join(where_clauses)}
            ORDER BY updated_at DESC, created_at DESC, uuid DESC
            LIMIT $limit START $offset;
            """

        if exact_window:
            rows = normalize_records(
                await self._client.execute_query(
                    statement,
                    **query_params,
                    limit=max(int(limit), 1),
                    offset=max(int(offset), 0),
                )
            )
            entities = [_entity_from_row(row) for row in rows]
            if entity_type == EntityType.EPIC and enrich_epic_progress:
                return await self._with_epic_progress(entities, project_id=project_id)
            return entities

        while len(entities) < target_count:
            rows = normalize_records(
                await self._client.execute_query(
                    statement,
                    **query_params,
                    limit=page_size,
                    offset=query_offset,
                )
            )
            if not rows:
                break

            page_signature = tuple(
                row_uuid if isinstance(row_uuid := row.get("uuid"), str) else None for row in rows
            )
            if page_signature in seen_pages:
                break
            seen_pages.add(page_signature)

            for row in rows:
                entity = _entity_from_row(row)
                if entity.id in seen_entity_ids:
                    continue
                if not _entity_matches_list_filters(
                    entity,
                    project_id=project_id,
                    epic_id=epic_id,
                    no_epic=no_epic,
                    parent_task_id=parent_task_id,
                    status_values=status_values,
                    priority_values=priority_values,
                    complexity_values=complexity_values,
                    feature=feature,
                    tag_values=tag_values,
                    include_archived=include_archived,
                ):
                    continue

                seen_entity_ids.add(entity.id)
                entities.append(entity)
                if len(entities) >= target_count:
                    break

            query_offset += len(rows)
            if len(rows) < page_size:
                break

        if requires_recheck:
            start = max(int(offset), 0)
            entities = entities[start : start + max(int(limit), 1)]
        else:
            entities = entities[: max(int(limit), 1)]

        if entity_type == EntityType.EPIC and enrich_epic_progress:
            return await self._with_epic_progress(entities, project_id=project_id)
        return entities

    async def list_all(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        include_archived: bool = False,
        include_content: bool = True,
        exact_window: bool = False,
        exclude_private_memory: bool = False,
        private_memory_owner: str | None = None,
    ) -> list[Entity]:
        """List every type newest-first; the keyword contract matches list_by_type."""
        if limit <= 0:
            return []
        target_count = max(int(offset), 0) + max(int(limit), 1) if not include_archived else limit
        query_offset = 0 if not include_archived else max(int(offset), 0)
        page_size = min(max(target_count, 1), 1000)
        entities: list[Entity] = []
        seen_entity_ids: set[str] = set()
        seen_pages: set[tuple[str | None, ...]] = set()
        where_clauses = ["group_id = $group_id"]
        query_params: dict[str, object] = {"group_id": self._group_id}
        if not include_archived:
            where_clauses.append(
                "string::lowercase(<string>(status ?? attributes.status ?? '')) != 'archived'"
            )
        where_clauses.extend(
            _private_memory_clauses(
                exclude_private_memory=exclude_private_memory,
                private_memory_owner=private_memory_owner,
                params=query_params,
            )
        )
        select_fields = _entity_select_fields(include_content)
        statement = f"""
            SELECT {select_fields}
            FROM entity
            WHERE {" AND ".join(where_clauses)}
            ORDER BY updated_at DESC, created_at DESC, uuid DESC
            LIMIT $limit START $offset;
            """

        if exact_window:
            rows = normalize_records(
                await self._client.execute_query(
                    statement,
                    **query_params,
                    limit=max(int(limit), 1),
                    offset=max(int(offset), 0),
                )
            )
            return [_entity_from_row(row) for row in rows]

        while len(entities) < target_count:
            rows = normalize_records(
                await self._client.execute_query(
                    statement,
                    **query_params,
                    limit=page_size,
                    offset=query_offset,
                )
            )
            if not rows:
                break

            page_signature = tuple(
                row_uuid if isinstance(row_uuid := row.get("uuid"), str) else None for row in rows
            )
            if page_signature in seen_pages:
                break
            seen_pages.add(page_signature)

            for row in rows:
                entity = _entity_from_row(row)
                if entity.id in seen_entity_ids:
                    continue
                if (
                    not include_archived
                    and str(_metadata_scalar(entity, "status") or "").lower() == "archived"
                ):
                    continue
                seen_entity_ids.add(entity.id)
                entities.append(entity)
                if len(entities) >= target_count:
                    break

            query_offset += len(rows)
            if len(rows) < page_size:
                break

        if not include_archived:
            start = max(int(offset), 0)
            return entities[start : start + max(int(limit), 1)]
        return entities[: max(int(limit), 1)]

    async def count_by_type(self, *, include_archived: bool = False) -> dict[str, int]:
        # Every row of an organization namespace shares group_id, so that
        # predicate only disabled the count optimisation: with it, or with a
        # GROUP BY, the 3.x planner scans and decodes the whole table. One
        # single-column equality per type plans as an IndexCountScan, and the
        # archived rows come from one scan of the status index.
        types = list(EntityType)
        # Literal types, not parameters: bound, the equality plans as an
        # Aggregate over an IndexScan of the type's rows (2,754 rows, 34 ms
        # for tasks on the dev namespace); literal, it is an IndexCountScan.
        statements = [
            "SELECT count() AS entity_count FROM entity "
            f"WHERE entity_type = {entity_type_literal(entity_type)} GROUP ALL;"
            for entity_type in types
        ]
        if not include_archived:
            statements.append(
                "SELECT entity_type, count() AS entity_count FROM entity "
                "WHERE status = 'archived' GROUP BY entity_type;"
            )
        results = await self._client.execute_query_batch("\n".join(statements))
        if not isinstance(results, list) or len(results) != len(statements):
            raise RuntimeError("entity type counts returned an unexpected statement set")
        counts: dict[str, int] = {}
        for entity_type, result in zip(types, results[: len(types)], strict=True):
            rows = normalize_records(result)
            counts[entity_type.value] = _int_value(rows[0].get("entity_count")) if rows else 0
        if not include_archived:
            for row in normalize_records(results[-1]):
                entity_type_value = row.get("entity_type")
                if isinstance(entity_type_value, str) and entity_type_value in counts:
                    counts[entity_type_value] = max(
                        counts[entity_type_value] - _int_value(row.get("entity_count")), 0
                    )
        return counts

    async def has_entities_of_types(self, entity_types: Sequence[EntityType]) -> bool:
        """Whether any row of the given types exists, without counting anything.

        One type per statement: a multi-type `IN` list makes the planner
        materialise every branch before the limit applies, while a single
        equality with no residual filter pushes LIMIT 1 into the index scan
        and reads one row. Archived rows count as existing; the reads that
        follow a positive answer apply their own archived filter.
        """
        for entity_type in entity_types:
            rows = normalize_records(
                await self._client.execute_query(
                    "SELECT uuid FROM entity WHERE entity_type = $entity_type LIMIT 1;",
                    entity_type=entity_type.value,
                )
            )
            if rows:
                return True
        return False

    async def project_task_tags(self, project_id: str) -> list[str]:
        """Every tag on a project's tasks, archived ones included, lowercased and sorted.

        The server reads the project's tasks through the type and project index
        and returns only their distinct tag lists, so no task row reaches Python.
        Rows match on the promoted ``project_id`` column; tags prefer attributes,
        as entity reads do.
        """
        tag_lists = await self._client.execute_query(
            """
            RETURN array::distinct((
                SELECT VALUE attributes.tags ?? tags
                FROM entity
                WHERE group_id = $group_id
                  AND entity_type = $entity_type
                  AND project_id = $project_id
            ));
            """,
            group_id=self._group_id,
            entity_type=EntityType.TASK.value,
            project_id=project_id,
        )
        tags: set[str] = set()
        for tag_list in tag_lists if isinstance(tag_lists, list) else []:
            if isinstance(tag_list, list):
                tags.update(tag.lower() for tag in tag_list if isinstance(tag, str) and tag)
        return sorted(tags)

    async def _with_epic_progress(
        self, epics: list[Entity], *, project_id: str | None = None
    ) -> list[Entity]:
        progress_by_epic = await self._epic_progress_map(
            {epic.id for epic in epics},
            project_id=project_id,
        )
        enriched: list[Entity] = []
        for epic in epics:
            progress = progress_by_epic.get(epic.id, _finalize_task_progress(_new_task_progress()))
            enriched.append(
                epic.model_copy(
                    update={
                        "metadata": {
                            **(epic.metadata or {}),
                            "total_tasks": progress.get("total_tasks", 0),
                            "completed_tasks": progress.get("completed_tasks", 0),
                            "in_progress_tasks": progress.get("in_progress_tasks", 0),
                            "blocked_tasks": progress.get("blocked_tasks", 0),
                            "in_review_tasks": progress.get("in_review_tasks", 0),
                            "completion_pct": progress.get("completion_pct", 0.0),
                        }
                    }
                )
            )
        return enriched

    async def _epic_progress_map(
        self,
        epic_ids: set[str],
        *,
        project_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        progress = {epic_id: _new_task_progress() for epic_id in epic_ids}
        if not progress:
            return {}

        epic_id_list = sorted(epic_ids)
        # One equality per epic binds the (entity_type, parent_task_id, ...)
        # compound index exactly. An `IN` list over the epics made the planner
        # walk every task of the type, and hinting the single-column parent
        # index turned the grouped read into a table scan. Values that older
        # rows kept only in attributes were promoted into parent_task_id by
        # migrations 7 and 36, so no attribute-level read remains.
        project_clause = " AND project_id = $project_id" if project_id is not None else ""
        statements = [
            "SELECT status, count() AS task_count FROM entity "
            "WHERE group_id = $group_id AND entity_type = 'task' "
            f"AND parent_task_id = $epic_{index}{project_clause} GROUP BY status;"
            for index in range(len(epic_id_list))
        ]
        params: dict[str, Any] = {
            "group_id": self._group_id,
            **{f"epic_{index}": epic_id for index, epic_id in enumerate(epic_id_list)},
        }
        if project_id is not None:
            params["project_id"] = project_id
        results = await self._client.execute_query_batch("\n".join(statements), **params)
        if not isinstance(results, list) or len(results) != len(statements):
            raise RuntimeError("epic progress returned an unexpected statement set")
        for epic_id, result in zip(epic_id_list, results, strict=True):
            counters = progress[epic_id]
            for row in normalize_records(result):
                _count_task_status(
                    counters, row.get("status"), count=_int_value(row.get("task_count"))
                )

        return {
            epic_id: _finalize_task_progress(counters) for epic_id, counters in progress.items()
        }
