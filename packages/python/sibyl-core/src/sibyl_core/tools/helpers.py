"""Helper functions and constants for Sibyl MCP tools."""

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

import structlog

from sibyl_core.memory_pipeline.lifecycle import graph_metadata_retired
from sibyl_core.models.entities import EntityType
from sibyl_core.models.tasks import MAX_TITLE_LENGTH as MAX_TITLE_LENGTH
from sibyl_core.services.graph_visibility import GraphRowReader, ReaderByOneRule, ReaderScope

log = structlog.get_logger()

ScopeGuard = Callable[[Any], bool]

VALID_ENTITY_TYPES = {t.value for t in EntityType}
AUTO_LINK_ENTITY_TYPES = (
    EntityType.PATTERN,
    EntityType.RULE,
    EntityType.TEMPLATE,
    EntityType.GUIDE,
    EntityType.TOPIC,
)

# Validation constants
MAX_CONTENT_LENGTH = 50000


class _NamedReader:
    """A reader whose missing name is reported the first time it costs a row.

    Asking for nobody denies every scoped row, so a caller that forgot to
    thread its principal gets an empty result that is indistinguishable from
    having found nothing. An operator browsing anonymously opts out through
    enforce_memory_scope instead.
    """

    def __init__(self, reader: ReaderScope, surface: str) -> None:
        self._reader = reader
        self._surface = surface
        self._reported = reader.user_id is not None

    def may_open(self, row: Any) -> bool:
        return self._report(row, self._reader.may_open(row))

    def can_read(self, row: Any) -> bool:
        return self._report(row, self._reader.can_read(row))

    def could_open(self, row: Any) -> bool:
        return self._report(row, self._reader.could_open(row))

    def _report(self, row: Any, decision: bool) -> bool:
        if not decision and not self._reported:
            self._reported = True
            log.warning(
                f"{self._surface}_scope_filtered_without_principal",
                entity_id=getattr(row, "id", None),
            )
        return decision


def row_reader(
    *,
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
    enforce_memory_scope: bool = True,
    surface: str = "explore",
) -> GraphRowReader:
    """Who a graph navigation answers, by the rule that it shares with search."""
    if not enforce_memory_scope:
        return ReaderByOneRule(lambda _row: True)
    return _NamedReader(
        ReaderScope(
            user_id=principal_id,
            accessible_projects=accessible_projects,
            memory_grants=allowed_memory_scope_keys,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
        ),
        surface,
    )


def memory_scope_guard(**reader: Any) -> ScopeGuard:
    """Whether a row's audience has this reader in it, for a check on a write."""
    return row_reader(**reader).can_read


def _get_field(entity: Any, field: str, default: Any = None) -> Any:
    """Get field from entity object or its metadata, with fallback default."""
    value = getattr(entity, field, None)
    if value is None:
        value = entity.metadata.get(field, default)
    return value if value is not None else default


def _serialize_enum(value: Any) -> Any:
    """Serialize enum value to its string representation."""
    if value is None:
        return None
    return value.value if hasattr(value, "value") else value


def _project_id_for_policy(entity: Any) -> str | None:
    metadata = getattr(entity, "metadata", {}) or {}
    entity_type = _serialize_enum(
        getattr(entity, "entity_type", None) or metadata.get("entity_type")
    )
    if str(entity_type or "").lower() == EntityType.PROJECT.value:
        entity_id = getattr(entity, "id", None) or metadata.get("id")
        return str(entity_id) if entity_id is not None else None

    project_id = getattr(entity, "project_id", None) or metadata.get("project_id")
    # Empty text names no project, as everywhere in the read rule.
    return str(project_id) if project_id not in (None, "") else None


def _build_entity_metadata(entity: Any) -> dict[str, Any]:
    """Build standardized metadata dict from entity with common fields."""
    status = _serialize_enum(_get_field(entity, "status"))
    priority = _serialize_enum(_get_field(entity, "priority"))

    extra = {
        "category": _get_field(entity, "category"),
        "languages": _get_field(entity, "languages"),
        "severity": _get_field(entity, "severity"),
        "template_type": _get_field(entity, "template_type"),
        "status": status,
        "priority": priority,
        "project_id": _get_field(entity, "project_id"),
        "assignees": _get_field(entity, "assignees"),
    }
    return {**entity.metadata, **{k: v for k, v in extra.items() if v is not None}}


def _generate_id(prefix: str, *parts: str) -> str:
    """Generate a deterministic entity ID."""
    combined = ":".join(str(p)[:100] for p in parts)
    hash_bytes = hashlib.sha256(combined.encode()).hexdigest()[:12]
    return f"{prefix}_{hash_bytes}"


# =============================================================================
# Auto-Tagging System
# =============================================================================

# Domain keywords for auto-tagging
_DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "frontend": [
        "ui",
        "ux",
        "component",
        "react",
        "vue",
        "angular",
        "css",
        "style",
        "layout",
        "responsive",
        "animation",
        "button",
        "modal",
        "form",
        "input",
        "page",
        "view",
        "render",
        "display",
        "browser",
        "dom",
        "jsx",
        "tsx",
        "tailwind",
        "styled",
        "theme",
        "dark mode",
        "light mode",
    ],
    "backend": [
        "api",
        "server",
        "endpoint",
        "route",
        "handler",
        "controller",
        "service",
        "middleware",
        "database",
        "query",
        "model",
        "schema",
        "auth",
        "jwt",
        "token",
        "session",
        "fastapi",
        "flask",
        "django",
        "express",
        "graphql",
        "rest",
        "crud",
    ],
    "database": [
        "database",
        "db",
        "sql",
        "postgres",
        "mysql",
        "mongodb",
        "redis",
        "migration",
        "schema",
        "query",
        "index",
        "table",
        "collection",
        "falkordb",
        "graph",
        "cypher",
        "neo4j",
        "supabase",
    ],
    "devops": [
        "deploy",
        "docker",
        "kubernetes",
        "k8s",
        "ci",
        "cd",
        "pipeline",
        "github actions",
        "terraform",
        "aws",
        "gcp",
        "azure",
        "cloud",
        "nginx",
        "load balancer",
        "scaling",
        "monitoring",
    ],
    "testing": [
        "test",
        "spec",
        "pytest",
        "jest",
        "vitest",
        "unit test",
        "e2e",
        "integration",
        "mock",
        "fixture",
        "coverage",
        "tdd",
        "assertion",
    ],
    "docs": [
        "documentation",
        "readme",
        "docs",
        "comment",
        "docstring",
        "jsdoc",
        "api docs",
        "guide",
        "tutorial",
        "example",
    ],
    "security": [
        "security",
        "auth",
        "authentication",
        "authorization",
        "permission",
        "role",
        "acl",
        "xss",
        "csrf",
        "injection",
        "encrypt",
        "hash",
        "password",
        "secret",
        "vulnerability",
    ],
    "performance": [
        "performance",
        "optimize",
        "cache",
        "lazy",
        "memoize",
        "bundle",
        "minify",
        "compress",
        "speed",
        "latency",
        "profil",
        "benchmark",
    ],
}

# Task type keywords
_TYPE_KEYWORDS: dict[str, list[str]] = {
    "feature": ["add", "implement", "create", "build", "new", "introduce", "support"],
    "bug": ["fix", "bug", "issue", "error", "broken", "crash", "fail", "wrong"],
    "refactor": [
        "refactor",
        "clean",
        "reorganize",
        "restructure",
        "simplify",
        "improve",
        "extract",
        "consolidate",
        "dedup",
    ],
    "chore": [
        "update",
        "upgrade",
        "bump",
        "dependency",
        "deps",
        "config",
        "setup",
        "maintenance",
        "housekeeping",
    ],
    "research": [
        "research",
        "investigate",
        "explore",
        "spike",
        "poc",
        "prototype",
        "experiment",
        "evaluate",
        "compare",
    ],
}


# What a surface fills in, or stores as null, when a save doesn't name it.
_TEXTS = ("content", "description")
_FILLED_IN = (
    "category",
    "languages",
    "tags",
    "status",
    "priority",
    "complexity",
    "technologies",
    "tech_stack",
    "added_at",
)


def unnamed_fields(
    metadata: Mapping[str, Any] | None, *, scope_named: bool, **arguments: Any
) -> frozenset[str]:
    """The fields that a save says nothing about, for ``Entity.unnamed``.

    Null and "" name nothing, as an argument or in the metadata. An empty list
    does: it clears what is stored. A scope that a surface filled in is in the
    metadata like one that the writer chose, so the surface says which it is.
    """
    given = metadata or {}
    return frozenset(
        ([] if scope_named else ["memory_scope", "scope_key"])
        + [field for field in _TEXTS if not arguments.get(field)]
        + [
            field
            for field in _FILLED_IN
            if arguments.get(field) in (None, "") and given.get(field) in (None, "")
        ]
    )


def auto_tag_task(
    title: str,
    description: str,
    technologies: list[str] | None = None,
    domain: str | None = None,
    explicit_tags: list[str] | None = None,
    project_tags: list[str] | None = None,
) -> list[str]:
    """Generate tags automatically based on task content.

    Analyzes title, description, technologies, and domain to generate
    relevant tags. Prefers existing project tags when applicable.

    Args:
        title: Task title
        description: Task description
        technologies: List of technologies
        domain: Knowledge domain
        explicit_tags: Manually specified tags
        project_tags: Existing tags from project's tasks (for consistency)

    Returns:
        Deduplicated list of tags
    """
    tags: set[str] = set()
    text = f"{title} {description}".lower()

    # Normalize project tags for matching
    existing_tags = {t.lower().strip(): t for t in (project_tags or [])}

    # Start with explicit tags (normalized to lowercase)
    if explicit_tags:
        tags.update(t.lower().strip() for t in explicit_tags if t.strip())

    # Add domain as a tag if provided
    if domain:
        tags.add(domain.lower().strip())

    # Add technology-derived tags
    if technologies:
        for tech in technologies:
            normalized = tech.lower().strip()
            # Common tech name mappings to domains
            tech_tag = {
                "react": "frontend",
                "vue": "frontend",
                "angular": "frontend",
                "next.js": "frontend",
                "nextjs": "frontend",
                "tailwind": "frontend",
                "python": "backend",
                "fastapi": "backend",
                "django": "backend",
                "flask": "backend",
                "typescript": "typescript",
                "javascript": "javascript",
                "postgres": "database",
                "postgresql": "database",
                "mongodb": "database",
                "redis": "database",
                "docker": "devops",
                "kubernetes": "devops",
            }.get(normalized)
            if tech_tag:
                tags.add(tech_tag)
            # Also add the tech itself as a tag if it's short enough
            if len(normalized) <= 15:
                tags.add(normalized)

    # Check existing project tags first - prefer consistency
    for existing_lower in existing_tags:
        # Check if existing tag appears in text
        if existing_lower in text:
            tags.add(existing_lower)

    # Match domain keywords (only if not already matched from project tags)
    for tag, keywords in _DOMAIN_KEYWORDS.items():
        if tag not in tags:
            for keyword in keywords:
                if keyword in text:
                    tags.add(tag)
                    break

    # Match type keywords (only add the first match)
    type_tag = None
    for tag, keywords in _TYPE_KEYWORDS.items():
        for keyword in keywords:
            if keyword in text:
                type_tag = tag
                break
        if type_tag:
            break
    if type_tag:
        tags.add(type_tag)

    # Clean and sort tags
    return sorted(t for t in tags if t and len(t) >= 2)


async def get_project_tags(runtime_or_client: Any, project_id: str) -> list[str]:
    """Fetch all unique tags from a project's existing tasks.

    Args:
        runtime_or_client: Native graph runtime with an entity manager
        project_id: Project ID to get tags from

    Returns:
        List of unique tags used in the project
    """
    try:
        state = getattr(runtime_or_client, "__dict__", {})
        entity_manager = state.get("entity_manager") if isinstance(state, dict) else None
        project_task_tags = getattr(entity_manager, "project_task_tags", None)
        if not callable(project_task_tags):
            return []
        tags = await project_task_tags(project_id)
        return list(tags) if isinstance(tags, list) else []
    except Exception as e:
        log.debug("Failed to fetch project tags", error=str(e))
        return []


async def _auto_discover_links(
    entity_manager: Any,
    title: str,
    content: str,
    technologies: list[str],
    category: str | None,
    exclude_id: str,
    threshold: float = 0.75,
    limit: int = 5,
) -> list[tuple[str, float]]:
    """Discover related entities for auto-linking.

    Searches for patterns, rules, templates, and topics that are
    semantically similar to the new entity.

    Args:
        entity_manager: Entity manager for search.
        title: Entity title.
        content: Entity content.
        technologies: Technologies to include in search.
        category: Category/domain for filtering.
        exclude_id: ID of the new entity, which the results leave out.
        threshold: Minimum similarity score (0-1).
        limit: Maximum links to discover.

    Returns:
        List of (entity_id, score) tuples above threshold.
    """
    # Build search query from title, content summary, and technologies
    tech_str = ", ".join(technologies[:5]) if technologies else ""
    query_parts = [title]
    if content:
        # Take first 200 chars of content
        query_parts.append(content[:200])
    if tech_str:
        query_parts.append(tech_str)
    if category:
        query_parts.append(category)

    query = " ".join(query_parts)

    try:
        if not await _has_auto_link_candidates(entity_manager):
            return []
        # The search embeds the text. The entity's own write waited on the
        # provider, and it may have been retired or deleted in the meantime.
        if graph_metadata_retired((await entity_manager.get(exclude_id)).metadata):
            return []

        results = await entity_manager.search(
            query=query,
            entity_types=AUTO_LINK_ENTITY_TYPES,
            limit=limit * 2,  # Over-fetch to filter by threshold
        )

        # Filter by threshold and exclude self
        links: list[tuple[str, float]] = []
        for entity, score in results:
            if entity.id == exclude_id:
                continue
            if score >= threshold:
                links.append((entity.id, score))
            if len(links) >= limit:
                break

        return links

    except Exception as e:
        log.warning("auto_discover_search_failed", error=str(e))
        return []


async def _has_auto_link_candidates(entity_manager: Any) -> bool:
    has_entities_of_types = getattr(entity_manager, "has_entities_of_types", None)
    if has_entities_of_types is None:
        return True
    try:
        return bool(await has_entities_of_types(AUTO_LINK_ENTITY_TYPES))
    except Exception as e:
        log.debug("auto_discover_candidate_check_failed", error=str(e))
        return True
