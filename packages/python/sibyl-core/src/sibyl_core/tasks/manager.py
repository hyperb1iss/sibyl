"""Task manager for creating and querying tasks with knowledge integration."""

import asyncio
import uuid
from typing import Any

import structlog

from sibyl_core.auth.memory_policy import (
    memory_metadata_read_allowed,
    memory_row_project_id,
    private_scope_granted_for,
)
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.tasks import (
    SimilarTaskInfo,
    Task,
    TaskEstimate,
    TaskKnowledgeSuggestion,
    TaskStatus,
)

log = structlog.get_logger()


class TaskManager:
    """Manages task creation and knowledge integration."""

    def __init__(self, entity_manager: Any, relationship_manager: Any) -> None:
        """Initialize task manager with graph managers."""
        self._entity_manager = entity_manager
        self._relationship_manager = relationship_manager

    async def create_task_with_knowledge_links(
        self, task: Task, auto_link_threshold: float = 0.75
    ) -> str:
        """Create task and automatically link to relevant knowledge.

        Args:
            task: Task to create
            auto_link_threshold: Minimum similarity score for auto-linking

        Returns:
            Task UUID
        """
        log.info("Creating task with knowledge links", title=task.title)

        # Create task entity
        task_id = await self._entity_manager.create(task)

        # Build search query from task
        search_query = f"{task.title} {task.description} {' '.join(task.technologies)}"

        # Find related knowledge
        related = await self._entity_manager.search(
            query=search_query,
            entity_types=[
                EntityType.PATTERN,
                EntityType.RULE,
                EntityType.TEMPLATE,
                EntityType.PROCEDURE,
                EntityType.EPISODE,
            ],
            limit=10,
        )

        # Auto-link high-relevance items
        links_created = 0
        for entity, score in related:
            if score >= auto_link_threshold:
                rel_type = self._determine_relationship_type(entity.entity_type)
                await self._relationship_manager.create(
                    Relationship(
                        id=str(uuid.uuid4()),
                        source_id=task_id,
                        target_id=entity.id,
                        relationship_type=rel_type,
                        weight=score,
                        metadata={"auto_created": True, "confidence": score},
                    )
                )
                links_created += 1

        # Link to domain topic if specified
        if task.domain:
            topic_entities = await self._entity_manager.search(
                query=task.domain, entity_types=[EntityType.TOPIC], limit=1
            )
            if topic_entities:
                await self._relationship_manager.create(
                    Relationship(
                        id=str(uuid.uuid4()),
                        source_id=task_id,
                        target_id=topic_entities[0][0].id,
                        relationship_type=RelationshipType.PART_OF,
                        weight=1.0,
                    )
                )
                links_created += 1

        # Link to project
        if task.project_id:
            await self._relationship_manager.create(
                Relationship(
                    id=str(uuid.uuid4()),
                    source_id=task_id,
                    target_id=task.project_id,
                    relationship_type=RelationshipType.BELONGS_TO,
                    weight=1.0,
                )
            )

        log.info("Task created with knowledge links", task_id=task_id, links_created=links_created)
        return task_id

    async def suggest_task_knowledge(
        self,
        task_title: str,
        task_description: str,
        technologies: list[str],
        limit: int = 5,
        *,
        principal_id: str | None = None,
        accessible_projects: set[str] | None = None,
        allowed_memory_scope_keys: set[str] | None = None,
    ) -> TaskKnowledgeSuggestion:
        """Suggest relevant knowledge for a new task.

        Args:
            task_title: Task title
            task_description: Task description
            technologies: Technologies involved
            limit: Max suggestions per category

        Returns:
            Knowledge suggestions
        """
        log.info("Suggesting knowledge for task", title=task_title)

        query = f"{task_title} {task_description} {' '.join(technologies)}"

        # Search across all knowledge types in parallel
        patterns, rules, templates, procedures, episodes, error_patterns = await asyncio.gather(
            self._entity_manager.search(
                query=query, entity_types=[EntityType.PATTERN], limit=limit
            ),
            self._entity_manager.search(query=query, entity_types=[EntityType.RULE], limit=limit),
            self._entity_manager.search(
                query=query, entity_types=[EntityType.TEMPLATE], limit=limit
            ),
            self._entity_manager.search(
                query=query, entity_types=[EntityType.PROCEDURE], limit=limit
            ),
            self._entity_manager.search(
                query=query, entity_types=[EntityType.EPISODE], limit=limit
            ),
            self._entity_manager.search(
                query=query, entity_types=[EntityType.ERROR_PATTERN], limit=limit
            ),
        )

        def _visible(results: list[tuple[Any, float]]) -> list[tuple[str, float]]:
            # Suggestions name knowledge rows by id, which is enough to
            # enumerate private memories to whoever asks for a hint.
            return [
                (entity.id, score)
                for entity, score in results
                if memory_metadata_read_allowed(
                    getattr(entity, "metadata", None),
                    principal_id=principal_id,
                    row_author_id=getattr(entity, "created_by", None),
                    accessible_projects=accessible_projects,
                    allowed_memory_scope_keys=allowed_memory_scope_keys,
                    private_scope_granted=private_scope_granted_for(
                        allowed_memory_scope_keys, principal_id=principal_id
                    ),
                    row_project_id=memory_row_project_id(
                        getattr(entity, "metadata", None),
                        entity_type=getattr(getattr(entity, "entity_type", None), "value", None),
                        entity_id=getattr(entity, "id", None),
                    ),
                )
            ]

        return TaskKnowledgeSuggestion(
            patterns=_visible(patterns),
            rules=_visible(rules),
            templates=_visible(templates),
            procedures=_visible(procedures),
            past_learnings=_visible(episodes),
            error_patterns=_visible(error_patterns),
        )

    async def find_similar_tasks(
        self,
        task: Task,
        status_filter: list[TaskStatus] | None = None,
        limit: int = 10,
        *,
        principal_id: str | None = None,
        accessible_projects: set[str] | None = None,
        allowed_memory_scope_keys: set[str] | None = None,
    ) -> list[tuple[Task, float]]:
        """Find tasks similar to the given task.

        Args:
            task: Reference task
            status_filter: Filter by task status
            limit: Max results

        Returns:
            List of (similar_task, similarity_score)
        """
        log.info("Finding similar tasks", task_id=task.id)

        # Search using task content as query
        query = f"{task.title} {task.description} {task.domain or ''}"

        similar = await self._entity_manager.search(
            query=query,
            entity_types=[EntityType.TASK],
            limit=limit * 2,  # Get extra for filtering
        )

        # Filter and convert to Task objects
        results = []
        for entity, score in similar:
            # This search spans the organization rather than the seed task's
            # project, so each candidate answers to the caller before its
            # title reaches an estimate.
            if not memory_metadata_read_allowed(
                getattr(entity, "metadata", None),
                principal_id=principal_id,
                row_author_id=getattr(entity, "created_by", None),
                accessible_projects=accessible_projects,
                allowed_memory_scope_keys=allowed_memory_scope_keys,
                private_scope_granted=private_scope_granted_for(
                    allowed_memory_scope_keys, principal_id=principal_id
                ),
                row_project_id=memory_row_project_id(
                    getattr(entity, "metadata", None),
                    entity_type=getattr(getattr(entity, "entity_type", None), "value", None),
                    entity_id=getattr(entity, "id", None),
                ),
            ):
                continue
            # Skip self
            if entity.id == task.id:
                continue

            # Convert to Task (simplified)
            task_entity = self._entity_to_task(entity)

            # Filter by status
            if status_filter and task_entity.status not in status_filter:
                continue

            results.append((task_entity, score))

            if len(results) >= limit:
                break

        log.info("Found similar tasks", count=len(results))
        return results

    async def estimate_task_effort(
        self,
        task: Task,
        *,
        principal_id: str | None = None,
        accessible_projects: set[str] | None = None,
        allowed_memory_scope_keys: set[str] | None = None,
    ) -> TaskEstimate:
        """Estimate task effort based on similar completed tasks.

        Args:
            task: Task to estimate

        Returns:
            Effort estimate
        """
        log.info("Estimating task effort", task_id=task.id)

        # Find similar completed tasks
        similar = await self.find_similar_tasks(
            task,
            status_filter=[TaskStatus.DONE],
            limit=20,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )

        if not similar:
            return TaskEstimate(
                estimated_hours=None, confidence=0.0, reason="No similar completed tasks found"
            )

        # Extract actual hours from similar tasks
        efforts: list[tuple[float, float, str, str]] = []
        for similar_task, similarity in similar:
            if similar_task.actual_hours:
                efforts.append(
                    (
                        float(similar_task.actual_hours),
                        float(similarity),
                        similar_task.id,
                        similar_task.title,
                    )
                )

        if not efforts:
            return TaskEstimate(
                estimated_hours=None,
                confidence=0.0,
                reason="Similar tasks found but none have time tracking",
            )

        # Weighted average
        total_weight = sum(weight for _, weight, _, _ in efforts)
        weighted_avg = sum(hours * weight for hours, weight, _, _ in efforts) / total_weight

        # Confidence based on number of samples and avg similarity
        avg_similarity = total_weight / len(efforts)
        confidence = min(1.0, (len(efforts) / 10) * avg_similarity)

        return TaskEstimate(
            estimated_hours=round(weighted_avg, 1),
            confidence=round(confidence, 2),
            based_on_tasks=len(efforts),
            similar_tasks=[
                SimilarTaskInfo(
                    task_id=task_id,
                    title=title,
                    actual_hours=hours,
                    similarity_score=weight,
                )
                for hours, weight, task_id, title in efforts[:5]
            ],
        )

    async def get_task_dependencies(self, task_id: str) -> list[tuple[Task, str]]:
        """Get tasks that this task depends on.

        Args:
            task_id: Task UUID

        Returns:
            List of (dependency_task, relationship_type)
        """
        log.debug("Getting task dependencies", task_id=task_id)

        # Get dependency relationships
        relationships = await self._relationship_manager.get_for_entity(
            task_id, relationship_types=[RelationshipType.DEPENDS_ON], direction="outgoing"
        )

        if not relationships:
            return []

        # Fetch all task entities in parallel
        entities = await asyncio.gather(
            *[self._entity_manager.get(rel.target_id) for rel in relationships],
            return_exceptions=True,
        )

        # Build result, skipping any failed fetches
        dependencies = []
        for rel, entity in zip(relationships, entities, strict=True):
            if isinstance(entity, BaseException):
                log.warning(
                    "Failed to fetch dependency", target_id=rel.target_id, error=str(entity)
                )
                continue
            dep_task = self._entity_to_task(entity)
            dependencies.append((dep_task, rel.relationship_type.value))

        return dependencies

    async def get_blocking_tasks(self, task_id: str) -> list[Task]:
        """Get tasks that are blocked by this task.

        Args:
            task_id: Task UUID

        Returns:
            List of tasks blocked by this task
        """
        log.debug("Getting blocked tasks", task_id=task_id)

        # Get incoming DEPENDS_ON relationships (tasks that depend on this one)
        relationships = await self._relationship_manager.get_for_entity(
            task_id, relationship_types=[RelationshipType.DEPENDS_ON], direction="incoming"
        )

        if not relationships:
            return []

        # Fetch all task entities in parallel
        entities = await asyncio.gather(
            *[self._entity_manager.get(rel.source_id) for rel in relationships],
            return_exceptions=True,
        )

        # Build result, skipping any failed fetches
        blocked_tasks = []
        for rel, entity in zip(relationships, entities, strict=True):
            if isinstance(entity, BaseException):
                log.warning(
                    "Failed to fetch blocked task", source_id=rel.source_id, error=str(entity)
                )
                continue
            blocked_task = self._entity_to_task(entity)
            blocked_tasks.append(blocked_task)

        return blocked_tasks

    def _determine_relationship_type(self, entity_type: EntityType) -> RelationshipType:
        """Determine appropriate relationship type for task-knowledge link.

        Args:
            entity_type: Type of knowledge entity

        Returns:
            Relationship type to use
        """
        mapping = {
            EntityType.PATTERN: RelationshipType.REFERENCES,
            EntityType.RULE: RelationshipType.REQUIRES,
            EntityType.TEMPLATE: RelationshipType.REFERENCES,
            EntityType.PROCEDURE: RelationshipType.USES_PROCEDURE,
            EntityType.EPISODE: RelationshipType.REFERENCES,
            EntityType.ERROR_PATTERN: RelationshipType.REFERENCES,
        }
        return mapping.get(entity_type, RelationshipType.RELATED_TO)

    def _entity_to_task(self, entity: Entity) -> Task:
        """Convert Entity to Task model.

        Args:
            entity: Entity from graph

        Returns:
            Task instance
        """
        if isinstance(entity, Task):
            return entity
        # This is simplified - real implementation would properly deserialize
        # task-specific fields from entity.metadata
        return Task(
            id=entity.id,
            entity_type=EntityType.TASK,
            title=entity.name,
            description=entity.description,
            name=entity.name,
            content=entity.content,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            # Task-specific fields from metadata
            status=TaskStatus(entity.metadata.get("status", "todo")),
            priority=entity.metadata.get("priority", "medium"),
            task_order=entity.metadata.get("task_order", 0),
            project_id=entity.metadata.get("project_id"),
            feature=entity.metadata.get("feature"),
            sprint=entity.metadata.get("sprint"),
            assignees=entity.metadata.get("assignees", []),
            due_date=entity.metadata.get("due_date"),
            estimated_hours=entity.metadata.get("estimated_hours"),
            actual_hours=entity.metadata.get("actual_hours"),
            domain=entity.metadata.get("domain"),
            technologies=entity.metadata.get("technologies", []),
            complexity=entity.metadata.get("complexity", "medium"),
            branch_name=entity.metadata.get("branch_name"),
            commit_shas=entity.metadata.get("commit_shas", []),
            pr_url=entity.metadata.get("pr_url"),
            learnings=entity.metadata.get("learnings", ""),
            blockers_encountered=entity.metadata.get("blockers_encountered", []),
            started_at=entity.metadata.get("started_at"),
            completed_at=entity.metadata.get("completed_at"),
            reviewed_at=entity.metadata.get("reviewed_at"),
        )
