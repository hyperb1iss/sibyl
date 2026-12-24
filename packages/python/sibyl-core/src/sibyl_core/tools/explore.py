"""Explore tool for navigating the Sibyl knowledge graph."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

import structlog

from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph_read_availability import (
    available_graph_entities,
    available_graph_relationships,
)
from sibyl_core.services.graph_search import (
    entity_matches_list_filters,
    lower_filter_values,
    lower_sequence_values,
)
from sibyl_core.services.graph_view_availability import available_graph_view
from sibyl_core.tools.helpers import (
    VALID_ENTITY_TYPES,
    ScopeGuard,
    _build_entity_metadata,
    _get_field,
    _project_id_for_policy,
    _serialize_enum,
    memory_scope_guard,
)
from sibyl_core.tools.responses import (
    DependencyNode,
    EntitySummary,
    ExploreResponse,
    RelatedEntity,
)

if TYPE_CHECKING:
    pass

log = structlog.get_logger()

# Re-export for backwards compatibility
__all__ = ["DependencyNode", "explore"]


async def get_graph_runtime(group_id: str):
    from sibyl_core.services.graph_runtime import get_surreal_graph_runtime

    return await get_surreal_graph_runtime(group_id)


def _normalize_project_ids(
    project: str | None,
    project_ids: list[str] | None,
) -> list[str] | None:
    """Normalize single- and multi-project filters into a deduplicated list."""
    raw_ids = project_ids or ([project] if project else [])
    if not raw_ids:
        return None

    normalized: list[str] = []
    for project_id in raw_ids:
        if project_id and project_id not in normalized:
            normalized.append(project_id)
    return normalized or None


async def explore(
    mode: Literal["list", "related", "traverse", "dependencies"] = "list",
    types: list[str] | None = None,
    entity_id: str | None = None,
    relationship_types: list[str] | None = None,
    depth: int = 1,
    language: str | None = None,
    category: str | None = None,
    project: str | None = None,
    project_ids: list[str] | None = None,
    accessible_projects: set[str] | None = None,
    epic: str | None = None,
    no_epic: bool = False,
    status: str | None = None,
    priority: str | None = None,
    complexity: str | None = None,
    feature: str | None = None,
    tags: str | None = None,
    include_archived: bool = False,
    limit: int = 50,
    offset: int = 0,
    organization_id: str | None = None,
    principal_id: str | None = None,
    allowed_memory_scope_keys: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
    enforce_memory_scope: bool = True,
) -> ExploreResponse:
    """Navigate and browse the Sibyl knowledge graph structure.

    Use this tool to explore entities and their relationships without
    semantic search. Ideal for browsing, listing, and graph traversal.

    MODES:
    • list: Browse entities by type with optional filters
    • related: Find entities directly connected to a specific entity
    • traverse: Multi-hop graph traversal (1-3 hops) from an entity
    • dependencies: Task dependency chains in topological order

    TASK MANAGEMENT WORKFLOW:
    For task operations, always use project-first approach:
    1. First: explore(mode="list", types=["project"]) - Find relevant project
    2. Then: explore(mode="list", types=["epic"], project="<project_id>") - List epics in project
    3. Then: explore(mode="list", types=["task"], epic="<epic_id>") - List tasks in epic
    Prefer listing tasks with a project or epic filter to keep results focused.

    USE CASES:
    • List projects first: explore(mode="list", types=["project"])
    • List epics in project: explore(mode="list", types=["epic"], project="proj_abc")
    • List tasks in epic: explore(mode="list", types=["task"], epic="epic_abc")
    • List tasks for project: explore(mode="list", types=["task"], project="proj_abc", status="todo")
    • Find related knowledge: explore(mode="related", entity_id="pattern_oauth")
    • Task dependency chain: explore(mode="dependencies", entity_id="task_123")
    • Explore project graph: explore(mode="traverse", entity_id="proj_abc", depth=2)

    Args:
        mode: Exploration mode - list, related, traverse, or dependencies.
        types: Entity types to include. Options: pattern, rule, template, topic,
               episode, task, project, source, document (for list mode).
        entity_id: Starting entity ID (required for related/traverse/dependencies).
        relationship_types: Filter edges by type - DEPENDS_ON, BELONGS_TO, RELATED_TO.
        depth: Traversal depth for traverse mode (1-3, default 1).
        language: Filter by programming language.
        category: Filter by category/domain.
        project: Optional single-project filter (recommended for task/epic listing).
        project_ids: Optional multi-project filter for task/epic listing.
        epic: Optional epic filter (for listing tasks within an epic).
        no_epic: Filter for tasks without an epic (mutually exclusive with epic).
        status: Filter tasks by workflow status (backlog, todo, doing, blocked, review, done).
        priority: Filter tasks by priority (critical, high, medium, low, someday).
        complexity: Filter tasks by complexity (trivial, simple, medium, complex, epic).
        feature: Filter tasks by feature area.
        tags: Filter tasks by tags (comma-separated, matches if task has ANY).
        limit: Maximum results (1-1000, default 50).
        offset: Offset for pagination (default 0).
        principal_id: Reader identity used to authorize scoped memory rows.
        allowed_memory_scope_keys: API-key memory-space grants, when the caller
                                   is a restricted credential.
        enforce_memory_scope: Apply memory-scope filtering. Only an operator
                              tool dumping its own namespace turns this off.

    Returns:
        ExploreResponse with:
        - entities: List of matching entities
        - total: Count returned in this response
        - has_more: True if more results exist beyond limit
        - actual_total: Actual count matching filters (for pagination awareness)
        - next_offset: Offset of the next page when listing one type; a page
          can come back shorter than limit, so pass this back as offset
        - filters: Applied filter criteria

    EXAMPLES:
        explore(mode="list", types=["project"])  # First: find projects
        explore(mode="list", types=["task"], project="proj_abc", status="todo")  # Then: tasks in project
        explore(mode="related", entity_id="pattern_oauth")
        explore(mode="dependencies", entity_id="task_123")
    """
    # Clamp values
    limit = max(1, min(limit, 1000))
    offset = max(0, offset)
    depth = max(1, min(depth, 3))

    log.info(
        "explore",
        mode=mode,
        types=types,
        entity_id=entity_id,
        project=project,
        project_ids=project_ids,
        status=status,
        depth=depth,
    )

    requested_project_ids = _normalize_project_ids(project, project_ids)

    filters = {}
    if types:
        filters["types"] = types
    if language:
        filters["language"] = language
    if category:
        filters["category"] = category
    if entity_id:
        filters["entity_id"] = entity_id
    if requested_project_ids:
        if len(requested_project_ids) == 1:
            filters["project"] = requested_project_ids[0]
        else:
            filters["project_ids"] = requested_project_ids
    if epic:
        filters["epic"] = epic
    if no_epic:
        filters["no_epic"] = True
    if status:
        filters["status"] = status
    if priority:
        filters["priority"] = priority
    if complexity:
        filters["complexity"] = complexity
    if feature:
        filters["feature"] = feature
    if tags:
        filters["tags"] = tags

    if not organization_id:
        raise ValueError("organization_id is required - cannot access graph without org context")

    scope_guard = memory_scope_guard(
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        enforce_memory_scope=enforce_memory_scope,
    )

    try:
        if mode == "dependencies":
            return await _explore_dependencies(
                entity_id=entity_id,
                project=project,
                limit=limit,
                filters=filters,
                group_id=organization_id,
                accessible_projects=accessible_projects,
                scope_guard=scope_guard,
            )
        if mode in ("related", "traverse"):
            return await _explore_related(
                entity_id=entity_id,
                relationship_types=relationship_types,
                depth=depth if mode == "traverse" else 1,
                limit=limit,
                filters=filters,
                mode=mode,
                group_id=organization_id,
                accessible_projects=accessible_projects,
                scope_guard=scope_guard,
            )
        return await _explore_list(
            types=types,
            language=language,
            category=category,
            project=project,
            project_ids=requested_project_ids,
            accessible_projects=accessible_projects,
            epic=epic,
            no_epic=no_epic,
            status=status,
            priority=priority,
            complexity=complexity,
            feature=feature,
            tags=tags,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
            filters=filters,
            group_id=organization_id,
            scope_guard=scope_guard,
        )

    except Exception as e:
        log.warning("explore_failed", error=str(e), mode=mode)
        return ExploreResponse(mode=mode, entities=[], total=0, filters=filters)


def _passes_entity_filters(
    entity: Entity,
    language: str | None,
    category: str | None,
    project: str | None,
    accessible_projects: set[str] | None,
    epic: str | None,
    status: str | None,
    priority: str | None,
    complexity: str | None,
    feature: str | None,
    tags: str | None,
    include_archived: bool,
    project_ids: set[str] | None = None,
    scope_guard: ScopeGuard | None = None,
) -> bool:
    """Check if an entity passes all specified filters."""
    if scope_guard is not None and not scope_guard(entity):
        return False

    # RBAC: Filter by accessible projects
    # Include entities that: have no project_id OR project_id is in accessible set
    entity_project = _project_id_for_policy(entity)
    if (
        accessible_projects is not None
        and entity_project is not None
        and entity_project not in accessible_projects
    ):
        return False

    # Language filter
    if language:
        entity_langs = _get_field(entity, "languages", [])
        if language.lower() not in [lang.lower() for lang in entity_langs]:
            return False

    # Category filter
    if category:
        entity_cat = _get_field(entity, "category", "")
        if category.lower() not in entity_cat.lower():
            return False

    # Project filters apply to project-scoped entities and project entities themselves.
    if project and entity_project != project:
        return False
    if project_ids and entity_project not in project_ids:
        return False

    # Epic filter (for tasks)
    if epic and _get_field(entity, "epic_id") != epic:
        return False

    # Status filter (for tasks) - supports comma-separated values
    if status:
        entity_status = _get_field(entity, "status")
        if entity_status is None:
            return False
        status_val = str(_serialize_enum(entity_status)).lower()
        status_list = [s.strip().lower() for s in status.split(",")]
        if status_val not in status_list:
            return False

    # Priority filter (for tasks) - supports comma-separated values
    if priority:
        entity_priority = _get_field(entity, "priority")
        if entity_priority is None:
            return False
        priority_val = str(_serialize_enum(entity_priority)).lower()
        priority_list = [p.strip().lower() for p in priority.split(",")]
        if priority_val not in priority_list:
            return False

    # Complexity filter (for tasks) - supports comma-separated values
    if complexity:
        entity_complexity = _get_field(entity, "complexity")
        if entity_complexity is None:
            return False
        complexity_val = str(_serialize_enum(entity_complexity)).lower()
        complexity_list = [c.strip().lower() for c in complexity.split(",")]
        if complexity_val not in complexity_list:
            return False

    # Feature filter (for tasks)
    if feature:
        entity_feature = _get_field(entity, "feature")
        if entity_feature is None or entity_feature.lower() != feature.lower():
            return False

    # Tags filter (for tasks) - match if ANY tag matches
    if tags:
        tag_list = [t.strip().lower() for t in tags.split(",")]
        entity_tags = _get_field(entity, "tags", [])
        entity_tags_lower = [str(t).lower() for t in entity_tags]
        if not any(t in entity_tags_lower for t in tag_list):
            return False

    # Archive filter (for projects) - hide archived unless explicitly included
    if not include_archived:
        entity_type = _get_field(entity, "entity_type")
        if entity_type and str(entity_type).lower() == "project":
            entity_status = _get_field(entity, "status")
            if entity_status:
                status_val = _serialize_enum(entity_status)
                if str(status_val).lower() == "archived":
                    return False

    return True


async def _explore_list(
    types: list[str] | None,
    language: str | None,
    category: str | None,
    project: str | None,
    project_ids: list[str] | None,
    accessible_projects: set[str] | None,
    epic: str | None,
    no_epic: bool,
    status: str | None,
    priority: str | None,
    complexity: str | None,
    feature: str | None,
    tags: str | None,
    include_archived: bool,
    limit: int,
    offset: int,
    filters: dict[str, Any],
    group_id: str,
    scope_guard: ScopeGuard | None = None,
) -> ExploreResponse:
    """List entities by type with filters."""
    runtime = await get_graph_runtime(group_id)
    entity_manager = runtime.entity_manager

    # Default to listing all types if none specified
    target_types: list[EntityType] = []
    if types:
        target_types = [EntityType(t.lower()) for t in types if t.lower() in VALID_ENTITY_TYPES]
    else:
        # Default to common browsable types
        target_types = [
            EntityType.PATTERN,
            EntityType.RULE,
            EntityType.TEMPLATE,
            EntityType.TOPIC,
        ]

    # Parse tags into list if provided
    tag_list = [t.strip() for t in tags.split(",")] if tags else None
    requested_project_ids = _normalize_project_ids(project, project_ids)
    project_id_filter = (
        requested_project_ids[0]
        if requested_project_ids and len(requested_project_ids) == 1
        else None
    )
    requested_project_id_set = set(requested_project_ids) if requested_project_ids else None

    def passes_python_filters(entity: Entity) -> bool:
        return _passes_entity_filters(
            entity=entity,
            language=language,
            category=category,
            project=None,  # project already filtered by DB when only one is requested
            project_ids=requested_project_id_set,
            accessible_projects=accessible_projects,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            # The database has already kept only the statuses asked for.
            include_archived=include_archived or bool(status),
            scope_guard=scope_guard,
        )

    if len(target_types) == 1:
        return await _explore_list_window(
            runtime,
            target_types[0],
            project_id_filter=project_id_filter,
            epic=epic,
            no_epic=no_epic,
            status=status,
            priority=priority,
            complexity=complexity,
            feature=feature,
            tag_list=tag_list,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
            filters=filters,
            group_id=group_id,
            scope_guard=scope_guard,
            passes_python_filters=passes_python_filters,
        )

    # Several types share one page, so the offset counts visible rows across
    # the merged list and every page re-reads the rows before it. Only the
    # default browse set lists more than one type; the hot single-type
    # listings take the window path above.
    fetch_limit = limit + offset + 50
    all_entities = []
    # A type whose fetch came back full may have rows past the window that
    # client-side filtering never saw, so has_more cannot trust the filtered
    # count alone in that case.
    window_full = False
    for entity_type in target_types:
        query_project_id = None if entity_type == EntityType.PROJECT else project_id_filter
        entities = await entity_manager.list_by_type(
            entity_type,
            limit=fetch_limit,
            project_id=query_project_id,
            epic_id=epic,
            no_epic=no_epic,
            status=status,
            priority=priority,
            complexity=complexity,
            feature=feature,
            tags=tag_list,
            include_archived=include_archived,
            enrich_epic_progress=entity_type == EntityType.EPIC,
        )
        if len(entities) >= fetch_limit:
            window_full = True
        all_entities.extend(entities)

    filtered_entities = [entity for entity in all_entities if passes_python_filters(entity)]

    from sibyl_core.services.graph_capture_availability import available_capture_projection_rows

    current = await available_capture_projection_rows(
        group_id,
        {entity.id: entity for entity in filtered_entities},
        graph_client=runtime.client,
        source_visible=scope_guard,
    )
    filtered_entities = [entity for entity in filtered_entities if entity.id in current]

    # Apply pagination
    actual_total = len(filtered_entities)
    paginated_entities = filtered_entities[offset : offset + limit]
    has_more = offset + len(paginated_entities) < actual_total or window_full
    results = _entity_summaries(paginated_entities)

    return ExploreResponse(
        mode="list",
        entities=results,
        total=len(results),
        filters=filters,
        limit=limit,
        offset=offset,
        has_more=has_more,
        actual_total=actual_total,
    )


async def _explore_list_window(
    runtime: Any,
    entity_type: EntityType,
    *,
    project_id_filter: str | None,
    epic: str | None,
    no_epic: bool,
    status: str | None,
    priority: str | None,
    complexity: str | None,
    feature: str | None,
    tag_list: list[str] | None,
    include_archived: bool,
    limit: int,
    offset: int,
    filters: dict[str, Any],
    group_id: str,
    scope_guard: ScopeGuard | None,
    passes_python_filters: Callable[[Entity], bool],
) -> ExploreResponse:
    """Page one type over exactly one database window.

    ``offset`` and ``limit`` address the ordered index directly, so page k
    costs one statement of ``limit + 1`` rows wherever it starts. Under the
    visible-row offset every page re-read every row before it, and the task
    board pages through the whole type on each write. Rows the recheck or the
    reader's scope drops shorten the page instead of pulling the next window
    in: ``has_more`` comes from the raw row count and ``next_offset`` says
    where the next window starts, so no row is skipped or repeated.
    """
    query_project_id = None if entity_type == EntityType.PROJECT else project_id_filter
    window = await runtime.entity_manager.list_by_type(
        entity_type,
        limit=limit + 1,
        offset=offset,
        project_id=query_project_id,
        epic_id=epic,
        no_epic=no_epic,
        status=status,
        priority=priority,
        complexity=complexity,
        feature=feature,
        tags=tag_list,
        include_archived=include_archived,
        enrich_epic_progress=entity_type == EntityType.EPIC,
        # A summary carries name, description and metadata; the prose and
        # vectors were most of a 100-task page's bytes.
        include_content=False,
        exact_window=True,
    )
    has_more = len(window) > limit
    status_values = lower_filter_values(status)
    priority_values = lower_filter_values(priority)
    complexity_values = lower_filter_values(complexity)
    tag_values = lower_sequence_values(tag_list)
    candidates = [
        entity
        for entity in window[:limit]
        if entity_matches_list_filters(
            entity,
            project_id=query_project_id,
            epic_id=epic,
            no_epic=no_epic,
            status_values=status_values,
            priority_values=priority_values,
            complexity_values=complexity_values,
            feature=feature,
            tag_values=tag_values,
            include_archived=include_archived,
        )
        and passes_python_filters(entity)
    ]

    from sibyl_core.services.graph_capture_availability import available_capture_projection_rows

    current = await available_capture_projection_rows(
        group_id,
        {entity.id: entity for entity in candidates},
        graph_client=runtime.client,
        source_visible=scope_guard,
    )
    page = [entity for entity in candidates if entity.id in current]
    results = _entity_summaries(page)
    return ExploreResponse(
        mode="list",
        entities=results,
        total=len(results),
        filters=filters,
        limit=limit,
        offset=offset,
        has_more=has_more,
        # Only a single complete window knows its visible total.
        actual_total=None if has_more or offset else len(results),
        next_offset=offset + limit if has_more else None,
    )


def _entity_summaries(entities: list[Entity]) -> list[EntitySummary]:
    return [
        EntitySummary(
            id=entity.id,
            type=entity.entity_type.value,
            name=entity.name,
            description=entity.description[:200] if entity.description else "",
            metadata=_build_entity_metadata(entity),
            revision=getattr(entity, "revision", None),
        )
        for entity in entities
    ]


async def _explore_dependencies(
    entity_id: str | None,
    project: str | None,
    limit: int,
    filters: dict[str, Any],
    group_id: str,
    accessible_projects: set[str] | None = None,
    scope_guard: ScopeGuard | None = None,
) -> ExploreResponse:
    """Traverse task dependency chains with topological sorting.

    Preserves the root-first response order, with dependency depths.
    Detects and reports circular dependencies.
    """
    if not entity_id:
        return ExploreResponse(
            mode="dependencies",
            entities=[],
            total=0,
            filters={**filters, "error": "entity_id required for dependencies mode"},
        )

    runtime = await get_graph_runtime(group_id)
    relationship_manager = runtime.relationship_manager

    def source_is_visible(entity: Any) -> bool:
        if scope_guard is not None and not scope_guard(entity):
            return False
        entity_project = _project_id_for_policy(entity)
        return not (
            accessible_projects is not None
            and entity_project is not None
            and entity_project not in accessible_projects
        )

    def entity_is_visible(entity: Any) -> bool:
        return source_is_visible(entity) and (
            not project or _project_id_for_policy(entity) == project
        )

    seeds = await available_graph_entities(
        group_id, [entity_id], runtime=runtime, source_visible=source_is_visible
    )
    if entity_id not in seeds or not entity_is_visible(seeds[entity_id]):
        return ExploreResponse(mode="dependencies", entities=[], total=0, filters=filters)

    def relationship_is_visible(relationship: Any) -> bool:
        if not graph_metadata_recallable(getattr(relationship, "metadata", None)):
            return False
        if scope_guard is not None and not scope_guard(relationship):
            return False
        edge_project = _project_id_for_policy(relationship)
        return edge_project is None or (
            (not project or edge_project == project)
            and (accessible_projects is None or edge_project in accessible_projects)
        )

    # Retain the discovered paths so a later retirement can remove descendants
    # that are still available individually but no longer reachable from root.
    discovered: set[str] = set()
    followed: dict[str, list[tuple[str, str]]] = {}
    discovered_edges: dict[str, Relationship] = {}

    async def discover_dependencies(task_id: str) -> None:
        if task_id in discovered:
            return
        if task_id != entity_id:
            frontier = await available_graph_entities(
                group_id, [task_id], runtime=runtime, source_visible=source_is_visible
            )
            if task_id not in frontier or not entity_is_visible(frontier[task_id]):
                return
        discovered.add(task_id)
        deps = await relationship_manager.get_related_entities(
            entity_id=task_id,
            relationship_types=[RelationshipType.DEPENDS_ON],
            max_depth=1,
            limit=100,
        )
        edges = await available_graph_relationships(
            group_id, [edge.id for _, edge in deps], runtime=runtime
        )
        endpoints = {task_id}
        for edge in edges.values():
            endpoints.update((edge.source_id, edge.target_id))
        current = await available_graph_entities(
            group_id, sorted(endpoints), runtime=runtime, source_visible=source_is_visible
        )
        current = {key: row for key, row in current.items() if entity_is_visible(row)}
        if task_id not in current:
            return
        followed[task_id] = []
        for candidate, original in deps:
            edge = edges.get(original.id)
            if (
                edge is None
                or edge.source_id != task_id
                or edge.target_id != candidate.id
                or edge.relationship_type != RelationshipType.DEPENDS_ON
                or not relationship_is_visible(edge)
                or edge.target_id not in current
            ):
                continue
            discovered_edges[edge.id] = edge
            followed[task_id].append((edge.id, edge.target_id))
            await discover_dependencies(edge.target_id)

    await discover_dependencies(entity_id)

    current, edges = await available_graph_view(
        group_id,
        sorted(discovered),
        discovered_edges,
        runtime=runtime,
        source_visible=source_is_visible,
    )
    current = {key: row for key, row in current.items() if entity_is_visible(row)}
    if entity_id not in current:
        return ExploreResponse(mode="dependencies", entities=[], total=0, filters=filters)

    visited: set[str] = set()
    in_stack: set[str] = set()
    dependency_order: list[tuple[str, int]] = []
    circular_deps: list[tuple[str, str]] = []

    def order_dependencies(task_id: str, depth: int = 0) -> None:
        if task_id in in_stack:
            circular_deps.append((entity_id or "", task_id))
            return
        if task_id in visited:
            return
        visited.add(task_id)
        in_stack.add(task_id)
        for edge_id, target_id in followed.get(task_id, []):
            edge = edges.get(edge_id)
            if (
                edge is not None
                and edge.source_id == task_id
                and edge.target_id == target_id
                and edge.relationship_type == RelationshipType.DEPENDS_ON
                and relationship_is_visible(edge)
                and target_id in current
            ):
                order_dependencies(target_id, depth + 1)
        in_stack.remove(task_id)
        dependency_order.append((task_id, depth))

    order_dependencies(entity_id)
    dependency_order.reverse()

    results: list[EntitySummary] = []
    for task_id, depth in dependency_order[:limit]:
        entity = current[task_id]
        raw_status = getattr(entity, "status", None) or entity.metadata.get("status")
        status_value = (
            raw_status.value if raw_status and hasattr(raw_status, "value") else raw_status
        )
        results.append(
            EntitySummary(
                id=entity.id,
                type=entity.entity_type.value,
                name=entity.name,
                description=entity.description[:200] if entity.description else "",
                metadata={
                    "status": status_value,
                    "depth": depth,
                    "is_root": entity.id == entity_id,
                    "project_id": getattr(entity, "project_id", None)
                    or entity.metadata.get("project_id"),
                },
                revision=getattr(entity, "revision", None),
            )
        )

    # Add circular dependency warning to filters if detected
    result_filters = {**filters}
    if circular_deps:
        result_filters["circular_dependencies"] = [
            {"from": c[0], "to": c[1]} for c in circular_deps
        ]
        result_filters["warning"] = "Circular dependencies detected"

    return ExploreResponse(
        mode="dependencies",
        entities=results,
        total=len(results),
        filters=result_filters,
    )


async def _explore_related(
    entity_id: str | None,
    relationship_types: list[str] | None,
    depth: int,
    limit: int,
    filters: dict[str, Any],
    mode: str,
    group_id: str,
    accessible_projects: set[str] | None = None,
    scope_guard: ScopeGuard | None = None,
) -> ExploreResponse:
    """Find related entities via graph traversal."""
    if not entity_id:
        return ExploreResponse(
            mode=mode,
            entities=[],
            total=0,
            filters={**filters, "error": "entity_id required for related/traverse mode"},
        )

    runtime = await get_graph_runtime(group_id)
    relationship_manager = runtime.relationship_manager

    def allowed(entity):
        project = _project_id_for_policy(entity)
        return (scope_guard is None or scope_guard(entity)) and (
            accessible_projects is None or project is None or project in accessible_projects
        )

    seeds = await available_graph_entities(
        group_id, [entity_id], runtime=runtime, source_visible=allowed
    )
    if entity_id not in seeds or not allowed(seeds[entity_id]):
        return ExploreResponse(mode=mode, entities=[], total=0, filters=filters)

    # Convert relationship type strings to enum
    rel_types = None
    if relationship_types:
        rel_types = []
        for rt in relationship_types:
            try:
                rel_types.append(RelationshipType(rt.upper()))
            except ValueError:
                log.warning("unknown_relationship_type", type=rt)

    # Get related entities
    raw_results = await relationship_manager.get_related_entities(
        entity_id=entity_id,
        relationship_types=rel_types,
        max_depth=depth,
        limit=limit,
    )

    endpoint_ids = {entity_id}
    for _entity, relationship in raw_results:
        endpoint_ids.update((relationship.source_id, relationship.target_id))
    discovered_relationships = await available_graph_relationships(
        group_id, [relationship.id for _, relationship in raw_results], runtime=runtime
    )
    current, current_relationships = await available_graph_view(
        group_id,
        sorted(endpoint_ids),
        discovered_relationships,
        runtime=runtime,
        source_visible=allowed,
    )
    current = {key: entity for key, entity in current.items() if allowed(entity)}
    if entity_id not in current:
        return ExploreResponse(mode=mode, entities=[], total=0, filters=filters)
    results = []
    for entity, relationship in raw_results:
        if relationship.id not in current_relationships:
            continue
        relationship = current_relationships[relationship.id]
        if not graph_metadata_recallable(getattr(relationship, "metadata", None)) or not allowed(
            relationship
        ):
            continue
        endpoints = {relationship.source_id, relationship.target_id}
        if (
            entity_id not in endpoints
            or entity.id not in endpoints
            or not endpoints <= current.keys()
        ):
            continue
        entity = current[entity.id]

        direction: Literal["outgoing", "incoming"] = (
            "outgoing" if relationship.source_id == entity_id else "incoming"
        )

        results.append(
            RelatedEntity(
                id=entity.id,
                type=entity.entity_type.value,
                name=entity.name,
                relationship=relationship.relationship_type.value,
                direction=direction,
                distance=1,  # Would need path info for multi-hop
            )
        )

    return ExploreResponse(
        mode=mode,
        entities=results,
        total=len(results),
        filters=filters,
    )
