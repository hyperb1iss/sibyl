"""Entity creation and update jobs.

These jobs handle async entity operations via SurrealDB, allowing
the API to return quickly while background processing continues.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from sibyl.api.event_types import WSEvent
from sibyl.persistence.auth_runtime import log_memory_audit_event
from sibyl_core.auth import MemoryPolicyContext, OrganizationRole, authorize_memory_write
from sibyl_core.auth.memory_policy import MemoryPolicyAction, MemoryPolicyDecision
from sibyl_core.embeddings.providers import (
    capture_embedding_usage,
    configured_embedding_provider,
)
from sibyl_core.memory_pipeline.lifecycle import (
    graph_metadata_recallable,
    graph_metadata_retired,
)
from sibyl_core.projection import (
    project_entity_passages,
    project_memory_entities,
    project_memory_entity,
    reproject_entity_passages,
    restamp_entity_passages,
    scope_bearing_entity_update,
)
from sibyl_core.projection.reconcile import prewrite_capture_stamp, reconcile_with_capture
from sibyl_core.services.graph import get_surreal_graph_runtime
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.surreal_content import MemoryScope
from sibyl_core.tasks.distillation import build_learning_episode, build_learning_procedure

log = structlog.get_logger()

_EMBEDDING_BACKFILL_MAX_ATTEMPTS = 4
_EMBEDDING_BACKFILL_RETRY_BASE_SECONDS = 0.25


def _operational_manifest_state(current: Any, expected: Any) -> str:
    if current is None:
        return "missing"
    if current.derivation_required:
        return "stale"
    current_metadata = current.metadata
    expected_metadata = expected.metadata
    identity_keys = (
        "operational_source_id",
        "operational_schema_version",
        "operational_content_hash",
        "project_id",
    )
    if current.id != expected.id or any(
        current_metadata.get(key) != expected_metadata.get(key) for key in identity_keys
    ):
        return "stale"
    for inventory_key in ("expected_entity_ids", "expected_relationship_ids"):
        if set(current_metadata.get(inventory_key) or ()) != set(
            expected_metadata.get(inventory_key) or ()
        ):
            return "stale"
    state = str(current_metadata.get("operational_projection_state") or "")
    if state == "complete":
        return "complete"
    if state == "embedding_pending":
        return "pending"
    return "stale"


async def _load_operational_manifest_state(entity_manager: Any, expected: Any) -> str:
    try:
        current = await entity_manager.get(expected.id)
    except KeyError:
        current = None
    return _operational_manifest_state(current, expected)


async def _complete_operational_manifest(
    entity_manager: Any,
    expected: Any,
    *,
    group_id: str,
) -> str:
    from sibyl.locks import entity_lock

    async with entity_lock(group_id, expected.id, blocking=True):
        return await entity_manager.complete_embedding_manifest(expected)


def serialize_memory_policy_context(
    policy_context: MemoryPolicyContext | None,
) -> dict[str, Any] | None:
    if policy_context is None:
        return None
    organization_role = policy_context.organization_role
    return {
        "actor_user_id": policy_context.actor_user_id,
        "organization_id": policy_context.organization_id,
        "organization_role": organization_role.value
        if isinstance(organization_role, OrganizationRole)
        else organization_role,
        "accessible_projects": sorted(policy_context.accessible_projects)
        if policy_context.accessible_projects is not None
        else None,
        "accessible_delegations": sorted(policy_context.accessible_delegations)
        if policy_context.accessible_delegations is not None
        else None,
        "delegated_authority": policy_context.delegated_authority,
        "agent_id": policy_context.agent_id,
        "project_id": policy_context.project_id,
        "memory_space": policy_context.memory_space,
        "scope_key": policy_context.scope_key,
        "source_surface": policy_context.source_surface,
    }


def deserialize_memory_policy_context(
    payload: dict[str, Any] | None,
) -> MemoryPolicyContext | None:
    if payload is None:
        return None
    return MemoryPolicyContext(
        actor_user_id=payload.get("actor_user_id"),
        organization_id=payload.get("organization_id"),
        organization_role=payload.get("organization_role"),
        accessible_projects=payload.get("accessible_projects"),
        accessible_delegations=payload.get("accessible_delegations"),
        delegated_authority=payload.get("delegated_authority"),
        agent_id=payload.get("agent_id"),
        project_id=payload.get("project_id"),
        memory_space=payload.get("memory_space"),
        scope_key=payload.get("scope_key"),
        source_surface=payload.get("source_surface") or "job",
    )


def _policy_context_project_id(policy_context: MemoryPolicyContext) -> str | None:
    if policy_context.project_id:
        return policy_context.project_id
    if policy_context.memory_space == MemoryScope.PROJECT.value:
        return policy_context.scope_key
    return None


def _is_retryable_surreal_write_conflict(exc: BaseException) -> bool:
    from sibyl_core.backends.surreal.dedicated_client import is_retryable_transaction_conflict

    return is_retryable_transaction_conflict(exc)


async def _retry_surreal_write_conflict[T](
    operation: str,
    callback: Callable[[], Awaitable[T]],
) -> T:
    for attempt in range(1, _EMBEDDING_BACKFILL_MAX_ATTEMPTS + 1):
        try:
            return await callback()
        except Exception as exc:
            if (
                attempt >= _EMBEDDING_BACKFILL_MAX_ATTEMPTS
                or not _is_retryable_surreal_write_conflict(exc)
            ):
                raise
            delay_seconds = _EMBEDDING_BACKFILL_RETRY_BASE_SECONDS * attempt
            log.warning(
                "entity_embedding_backfill_write_conflict_retry",
                operation=operation,
                attempt=attempt,
                max_attempts=_EMBEDDING_BACKFILL_MAX_ATTEMPTS,
                delay_seconds=delay_seconds,
                error=str(exc),
            )
            await asyncio.sleep(delay_seconds)
    msg = f"{operation} retry loop exhausted without returning"
    raise RuntimeError(msg)


async def _safe_broadcast(event: str, data: dict[str, Any], *, org_id: str | None) -> None:
    """Broadcast event via Redis pub/sub (worker runs in separate process)."""
    try:
        from sibyl.api.pubsub import publish_event

        await publish_event(event, data, org_id=org_id)
    except Exception:
        log.debug("Broadcast failed (Redis unavailable)", event=event)


async def _inherited_knowledge_links(
    relationship_manager: Any,
    *,
    source_id: str,
    task_id: str,
) -> list[Any]:
    """The REFERENCES edges a derived learning artifact inherits from its task."""
    from sibyl_core.models.entities import Relationship, RelationshipType

    task_relationships = await relationship_manager.get_for_entity(
        task_id,
        relationship_types=[
            RelationshipType.REQUIRES,
            RelationshipType.REFERENCES,
            RelationshipType.PART_OF,
        ],
    )
    return [
        Relationship(
            id=f"rel_{source_id}_{rel.target_id}",
            source_id=source_id,
            target_id=rel.target_id,
            relationship_type=RelationshipType.REFERENCES,
            metadata={"inherited_from_task": task_id},
        )
        for rel in task_relationships
    ]


async def _persist_learning_links(
    relationship_manager: Any,
    links: list[Any],
    *,
    log_event: str,
) -> set[str]:
    """Write a learning artifact's edges in one bulk write; return what landed.

    Each edge used to cost two endpoint reads, a transaction and an embedding
    call of its own. A failure is logged per batch rather than per edge, and
    the artifact itself is already stored, so the caller reports the count.
    """
    if not links:
        return set()
    try:
        written = await relationship_manager.create_direct_bulk(links, generate_embeddings=True)
    except Exception as exc:
        log.warning(log_event, error=str(exc), failed=len(links))
        return set()
    return set(written)


async def _persist_job_relationships(
    relationship_manager: Any,
    relationships: list[Any],
    *,
    generate_embeddings: bool,
    log_event: str,
) -> int:
    if not relationships:
        return 0

    create_direct_bulk = getattr(relationship_manager, "create_direct_bulk", None)
    if callable(create_direct_bulk):
        try:
            created_ids = await create_direct_bulk(
                relationships,
                generate_embeddings=generate_embeddings,
            )
            return len(created_ids)
        except Exception as exc:
            log.warning(log_event, error=str(exc), failed=len(relationships))

    created = 0
    for relationship in relationships:
        try:
            await relationship_manager.create(relationship)
            created += 1
        except Exception as exc:
            log.warning(log_event, error=str(exc), relationship_id=relationship.id)
    return created


async def _log_learning_job_audit(
    *,
    action: str,
    group_id: str,
    task_id: str,
    project_id: str | None,
    policy_context: MemoryPolicyContext | None,
    decision: MemoryPolicyDecision,
    derived_id: str | None = None,
) -> None:
    try:
        await log_memory_audit_event(
            action=action,
            user_id=policy_context.actor_user_id if policy_context else None,
            organization_id=group_id,
            request=None,
            memory_scope=decision.memory_scope.value,
            scope_key=decision.scope_key,
            project_id=project_id,
            source_surface="job",
            source_ids=[task_id],
            derived_ids=[derived_id] if derived_id else [],
            policy_allowed=decision.allowed,
            policy_reason=decision.reason,
            details={
                "job": action,
                "task_id": task_id,
                "source_policy_surface": policy_context.source_surface if policy_context else None,
            },
        )
    except Exception as exc:
        log.warning("learning_job_audit_failed", action=action, error=str(exc), exc_info=True)


async def _authorize_learning_job_write(
    *,
    action: str,
    task_id: str,
    project_id: str | None,
    group_id: str,
    policy_context_payload: dict[str, Any] | None,
) -> tuple[MemoryPolicyDecision, MemoryPolicyContext | None]:
    policy_context = deserialize_memory_policy_context(policy_context_payload)
    memory_scope = MemoryScope.PROJECT if project_id else MemoryScope.PRIVATE
    if policy_context is not None and policy_context.organization_id != str(group_id):
        decision = MemoryPolicyDecision(
            action=MemoryPolicyAction.WRITE,
            allowed=False,
            reason="organization_mismatch",
            memory_scope=memory_scope,
            scope_key=project_id,
            policy_context=policy_context,
        )
        await _log_learning_job_audit(
            action=action,
            group_id=group_id,
            task_id=task_id,
            project_id=project_id,
            policy_context=policy_context,
            decision=decision,
        )
        raise ValueError(f"Learning job denied: {decision.reason}")
    if policy_context is not None:
        policy_project_id = _policy_context_project_id(policy_context)
        if policy_project_id != project_id:
            decision = MemoryPolicyDecision(
                action=MemoryPolicyAction.WRITE,
                allowed=False,
                reason="project_mismatch",
                memory_scope=MemoryScope.PROJECT
                if policy_project_id or project_id
                else MemoryScope.PRIVATE,
                scope_key=project_id or policy_project_id,
                policy_context=policy_context,
            )
            await _log_learning_job_audit(
                action=action,
                group_id=group_id,
                task_id=task_id,
                project_id=project_id or policy_project_id,
                policy_context=policy_context,
                decision=decision,
            )
            raise ValueError(f"Learning job denied: {decision.reason}")
    decision = authorize_memory_write(
        policy_context=policy_context,
        memory_scope=memory_scope,
        scope_key=project_id,
    )
    if not decision.allowed:
        await _log_learning_job_audit(
            action=action,
            group_id=group_id,
            task_id=task_id,
            project_id=project_id,
            policy_context=policy_context,
            decision=decision,
        )
        raise ValueError(f"Learning job denied: {decision.reason}")
    return decision, policy_context


def _attach_learning_policy_metadata(entity: Any, decision: MemoryPolicyDecision) -> None:
    metadata = dict(getattr(entity, "metadata", {}) or {})
    metadata.update(
        {
            "memory_scope": decision.memory_scope.value,
            "policy_allowed": decision.allowed,
            "policy_reason": decision.reason,
            "source_surface": "job",
        }
    )
    if decision.scope_key:
        metadata["scope_key"] = decision.scope_key
    object.__setattr__(entity, "metadata", metadata)


async def create_entity(  # noqa: PLR0915
    ctx: dict[str, Any],  # noqa: ARG001
    entity_data: dict[str, Any],
    entity_type: str,
    group_id: str,
    relationships: list[dict[str, Any]] | None = None,
    auto_link_params: dict[str, Any] | None = None,
    generate_embeddings: bool = True,
) -> dict[str, Any]:
    """Create entity asynchronously via SurrealDB.

    This job runs in the background so callers get fast responses while
    SurrealDB handles native entity and relationship persistence.

    Args:
        ctx: arq context
        entity_data: Serialized entity dict (from entity.model_dump())
        entity_type: Type string (episode, pattern, task, project)
        group_id: Organization ID
        relationships: Optional list of explicit relationships to create
        auto_link_params: Parameters for auto-link discovery (always runs if provided)

    Returns:
        Dict with creation results
    """
    from sibyl_core.models.entities import (
        Entity,
        Episode,
        Pattern,
        Procedure,
        Relationship,
        RelationshipType,
    )
    from sibyl_core.models.tasks import Epic, Project, Task

    relationships = relationships or []

    log.info(
        "create_entity_started",
        entity_id=entity_data.get("id"),
        entity_type=entity_type,
        relationships_count=len(relationships),
    )

    try:
        runtime = await get_surreal_graph_runtime(
            group_id,
            embedding_provider=configured_embedding_provider(),
        )
        entity_manager = runtime.entity_manager

        # Reconstruct the entity from serialized data
        entity: Entity
        if entity_type == "task":
            entity = Task.model_validate(entity_data)
        elif entity_type == "project":
            entity = Project.model_validate(entity_data)
        elif entity_type == "epic":
            entity = Epic.model_validate(entity_data)
        elif entity_type == "pattern":
            entity = Pattern.model_validate(entity_data)
        elif entity_type == "procedure":
            entity = Procedure.model_validate(entity_data)
        else:
            entity = Episode.model_validate(entity_data)

        # Dedup-on-write: check for near-duplicates before creating.
        # If found, still create the entity (callers already have its ID),
        # but enrich the existing duplicate and log the match.
        dedup_target_id: str | None = None
        deduplicated = False
        # The search embeds this text, so a capture retired while the job was
        # queued is not looked up. The write below reads the verdict again.
        queued_verdict, _ = await prewrite_capture_stamp(
            organization_id=group_id, metadata=entity.metadata
        )
        if entity_type not in ("task", "project", "epic") and not graph_metadata_retired(
            {**(entity.metadata or {}), **queued_verdict}
        ):
            try:
                from sibyl_core.tools.conflicts import find_similar_entities

                similar = await find_similar_entities(
                    title=entity_data.get("name", ""),
                    content=entity_data.get("content", entity_data.get("description", "")),
                    organization_id=group_id,
                    entity_types=[entity_type],
                    limit=1,
                    min_score=0.95,
                )
                if similar:
                    dedup_target_id = similar[0][0]
                    log.info(
                        "dedup_on_write_match",
                        new_name=entity_data.get("name"),
                        existing_id=dedup_target_id,
                        existing_name=similar[0][1],
                        score=f"{similar[0][3]:.3f}",
                    )
                    deduplicated = True
            except Exception as e:
                log.debug("dedup_on_write_check_skipped", error=str(e))

        # Read immediately before the write, with no awaits in between. This
        # payload was serialized before the job was queued, so anything that
        # happened to the capture since then is invisible to it: a caller that
        # corrected the memory it just wrote gets that verdict applied to a row
        # that does not exist yet, and the row would otherwise be created
        # recallable with the corrected text in it. The capture is the
        # authority, and every await between reading it and writing the row is
        # a window where a correction lands and finds nothing to stamp.
        lifecycle_stamp, _lifecycle_verified = await prewrite_capture_stamp(
            organization_id=group_id,
            metadata=entity.metadata,
        )
        if lifecycle_stamp:
            object.__setattr__(entity, "metadata", {**(entity.metadata or {}), **lifecycle_stamp})
            log.info(
                "create_entity_born_retired",
                entity_id=entity_data.get("id"),
                lifecycle_state=lifecycle_stamp.get("lifecycle_state"),
            )

        create_direct = getattr(entity_manager, "create_direct", None)
        if callable(create_direct):
            created_id = await create_direct(entity, generate_embedding=generate_embeddings)
        else:
            created_id = await entity_manager.create(entity)

        log.info(
            "create_entity_graph_created",
            entity_id=created_id,
            entity_type=entity_type,
        )

        # The write itself is the last interleaving point a pre-write read
        # cannot cover: a correction can retire the capture and run its cascade
        # while this insert is still in flight, find no row, and let the stale
        # row commit behind it. Reading the verdict once more now closes that
        # interval, and an unreadable verdict leaves the row excluded rather
        # than servable.
        reconciled = await reconcile_with_capture(
            entity_manager,
            organization_id=group_id,
            metadata=entity.metadata,
            row_ids=[created_id],
        )
        if reconciled.changed:
            log.warning(
                "create_entity_lifecycle_reconciled",
                organization_id=group_id,
                entity_id=created_id,
                restamped=reconciled.restamped,
                unverified=reconciled.unverified,
                cleared=reconciled.cleared,
            )

        relationship_manager = runtime.relationship_manager
        relationships_for_embedding_backfill: list[Relationship] = []

        # Link to existing duplicate if dedup matched (entity still created for ID stability)
        if deduplicated and dedup_target_id:
            try:
                dedup_rel = Relationship(
                    id=f"rel_{created_id}_duplicate_of_{dedup_target_id}",
                    source_id=created_id,
                    target_id=dedup_target_id,
                    relationship_type=RelationshipType.RELATED_TO,
                    metadata={"dedup_match": True, "auto_linked": True},
                )
                await _persist_job_relationships(
                    relationship_manager,
                    [dedup_rel],
                    generate_embeddings=generate_embeddings,
                    log_event="dedup_on_write_link_failed",
                )
                relationships_for_embedding_backfill.append(dedup_rel)
                log.info("dedup_on_write_linked", source=created_id, target=dedup_target_id)
            except Exception as e:
                log.warning("dedup_on_write_link_failed", error=str(e))

        # Create explicit relationships (BELONGS_TO, DEPENDS_ON, etc.)
        relationships_to_persist = []
        for rel_data in relationships:
            try:
                rel_type = RelationshipType(rel_data.get("type", "RELATED_TO"))
                rel_id = (
                    rel_data.get("id")
                    or f"rel_{rel_data.get('source_id')}_{rel_data.get('target_id')}"
                )
                source_id = rel_data.get("source_id") or ""
                target_id = rel_data.get("target_id") or ""
                if not source_id or not target_id:
                    log.warning(
                        "Skipping relationship with missing source/target", rel_data=rel_data
                    )
                    continue
                relationships_to_persist.append(
                    Relationship(
                        id=rel_id,
                        source_id=source_id,
                        target_id=target_id,
                        relationship_type=rel_type,
                        metadata=rel_data.get("metadata", {}),
                    )
                )
            except Exception as e:
                log.warning(
                    "create_entity_relationship_failed",
                    error=str(e),
                    rel_data=rel_data,
                )
        relationships_created = await _persist_job_relationships(
            relationship_manager,
            relationships_to_persist,
            generate_embeddings=generate_embeddings,
            log_event="create_entity_relationship_failed",
        )
        relationships_for_embedding_backfill.extend(relationships_to_persist)

        # Auto-link: discover related entities via similarity search
        auto_links_created = 0
        if auto_link_params and not graph_metadata_retired(entity.metadata):
            try:
                from sibyl_core.tools.core import _auto_discover_links

                auto_link_results = await _auto_discover_links(
                    entity_manager=entity_manager,
                    title=auto_link_params.get("title", ""),
                    content=auto_link_params.get("content", ""),
                    technologies=auto_link_params.get("technologies", []),
                    category=auto_link_params.get("category"),
                    exclude_id=created_id,
                    threshold=0.75,
                    limit=5,
                )

                auto_relationships = []
                for linked_id, score in auto_link_results:
                    auto_relationships.append(
                        Relationship(
                            id=f"rel_{created_id}_references_{linked_id}",
                            source_id=created_id,
                            target_id=linked_id,
                            relationship_type=RelationshipType.RELATED_TO,
                            metadata={
                                "auto_linked": True,
                                "similarity_score": score,
                            },
                        )
                    )
                auto_links_created = await _persist_job_relationships(
                    relationship_manager,
                    auto_relationships,
                    generate_embeddings=generate_embeddings,
                    log_event="create_entity_auto_link_failed",
                )
                relationships_for_embedding_backfill.extend(auto_relationships)

                log.info(
                    "create_entity_auto_link_complete",
                    entity_id=created_id,
                    links_found=len(auto_link_results),
                )
            except Exception as e:
                log.warning("create_entity_auto_link_search_failed", error=str(e))

        projection_result = await project_memory_entity(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            source=entity,
            group_id=group_id,
            created_source_id=created_id,
            generate_embeddings=generate_embeddings,
        )
        if projection_result.errors:
            log.warning(
                "create_entity_projection_failed",
                entity_id=created_id,
                extracted=projection_result.extracted,
                projected_entities=projection_result.projected_entities,
                relationships=projection_result.relationships,
                projection_state=projection_result.projection_state,
                errors=projection_result.errors,
            )
        elif projection_result.extracted:
            log.info(
                "create_entity_projection_complete",
                entity_id=created_id,
                extracted=projection_result.extracted,
                projected_entities=projection_result.projected_entities,
                relationships=projection_result.relationships,
                projection_state=projection_result.projection_state,
                errors=len(projection_result.errors),
            )

        # Ordered after the parent write on purpose: a PART_OF edge whose
        # target does not exist yet is silently dropped and never heals.
        passage_result = await project_entity_passages(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            source=entity,
            group_id=group_id,
            created_source_id=created_id,
            generate_embeddings=generate_embeddings,
        )
        if passage_result.errors:
            log.warning(
                "create_entity_passage_projection_failed",
                entity_id=created_id,
                passages=passage_result.passages,
                relationships=passage_result.relationships,
                errors=passage_result.errors,
            )
        elif passage_result.passages:
            log.info(
                "create_entity_passage_projection_complete",
                entity_id=created_id,
                passages=passage_result.passages,
                relationships=passage_result.relationships,
            )

        def recovery(job: str) -> dict[str, Any]:
            return {
                "method": "POST",
                "endpoint": "/api/entities/bulk/requeue-background-jobs",
                "request": {"entity_ids": [created_id], "jobs": [job]},
            }

        projection_errors = len(projection_result.errors)
        derived_work: dict[str, Any] = {
            "memory_projection": {
                "status": "failed" if projection_errors else "complete",
                "job_ids": [],
                "projected_entities": projection_result.projected_entities,
                "relationships": projection_result.relationships,
                "projection_state": projection_result.projection_state,
                "error_count": projection_errors,
                **({"recovery": recovery("memory_projection")} if projection_errors else {}),
            }
        }
        embedding_backfill_job_id: str | None = None
        if not generate_embeddings:
            try:
                from sibyl.jobs.queue import enqueue_entity_embedding_backfill

                projection_entities = tuple(
                    getattr(projection_result, "created_projected_entities", ())
                )
                projection_relationships = tuple(
                    getattr(projection_result, "created_projection_relationships", ())
                )
                relationships_to_backfill = (
                    *relationships_for_embedding_backfill,
                    *projection_relationships,
                    *passage_result.created_relationships,
                )
                embedding_backfill_job_id = await enqueue_entity_embedding_backfill(
                    [
                        backfill_entity.model_dump(mode="json")
                        for backfill_entity in (
                            entity,
                            *projection_entities,
                            *passage_result.created_passages,
                        )
                    ],
                    group_id,
                    relationships=[
                        relationship.model_dump(mode="json")
                        for relationship in relationships_to_backfill
                    ]
                    or None,
                )
                queued_embedding_entities = (
                    1 + len(projection_entities) + len(passage_result.created_passages)
                )
                derived_work["embedding_backfill"] = {
                    "status": "queued",
                    "job_ids": [embedding_backfill_job_id],
                    "queued_entities": queued_embedding_entities,
                    "queued_relationships": len(relationships_to_backfill),
                }
                log.info(
                    "create_entity_embedding_backfill_enqueued",
                    entity_id=created_id,
                    job_id=embedding_backfill_job_id,
                    entities=queued_embedding_entities,
                    relationships=len(relationships_to_backfill),
                )
            except Exception as exc:
                log.warning(
                    "create_entity_embedding_backfill_enqueue_failed",
                    entity_id=created_id,
                    error=str(exc),
                )
                derived_work["embedding_backfill"] = {
                    "status": "failed",
                    "job_ids": [],
                    "queued_entities": 0,
                    "queued_relationships": 0,
                    "reason": "enqueue_failed",
                    "error_type": type(exc).__name__,
                    "recovery": recovery("embedding_backfill"),
                }
        else:
            derived_work["embedding_backfill"] = {
                "status": "skipped",
                "job_ids": [],
                "reason": "embeddings_written_inline",
            }

        try:
            from sibyl.jobs.memory_extraction import enqueue_memory_extraction_batches

            extraction_enqueue = await enqueue_memory_extraction_batches(
                [entity.model_dump(mode="json")],
                group_id,
                created_source_ids=[created_id],
            )
            if extraction_enqueue.status in {"queued", "partial"}:
                log.info(
                    "create_entity_memory_extraction_enqueued",
                    entity_id=created_id,
                    status=extraction_enqueue.status,
                    jobs=len(extraction_enqueue.job_ids),
                    queued_sources=extraction_enqueue.queued_sources,
                    skipped_sources=extraction_enqueue.skipped_sources,
                    reason=extraction_enqueue.reason,
                )
            elif extraction_enqueue.reason != "disabled":
                log.info(
                    "create_entity_memory_extraction_skipped",
                    entity_id=created_id,
                    status=extraction_enqueue.status,
                    reason=extraction_enqueue.reason,
                )
            extraction_receipt = {
                "status": extraction_enqueue.status,
                "job_ids": list(extraction_enqueue.job_ids),
                "queued_sources": extraction_enqueue.queued_sources,
                "skipped_sources": extraction_enqueue.skipped_sources,
                "queue_depth": getattr(extraction_enqueue, "queue_depth", None),
                "reason": extraction_enqueue.reason,
            }
            if extraction_enqueue.status in {"partial", "backpressure"}:
                extraction_receipt["recovery"] = recovery("memory_extraction")
            derived_work["memory_extraction"] = extraction_receipt
        except Exception as exc:
            log.warning(
                "create_entity_memory_extraction_enqueue_failed",
                entity_id=created_id,
                error=str(exc),
            )
            derived_work["memory_extraction"] = {
                "status": "failed",
                "job_ids": [],
                "queued_sources": 0,
                "skipped_sources": 1,
                "reason": "enqueue_failed",
                "error_type": type(exc).__name__,
                "recovery": recovery("memory_extraction"),
            }

        # Clear pending status and process any queued operations
        from sibyl.jobs.pending import clear_pending, process_pending_operations

        await clear_pending(created_id)
        pending_results = await process_pending_operations(created_id, group_id)

        result = {
            "entity_id": created_id,
            "entity_type": entity_type,
            "relationships_created": relationships_created,
            "auto_links_created": auto_links_created,
            "projected_entities": projection_result.projected_entities,
            "projection_relationships": projection_result.relationships,
            "projection_state": projection_result.projection_state,
            "embedding_backfill_job_id": embedding_backfill_job_id,
            "derived_work": derived_work,
            "pending_ops_processed": len(pending_results),
            "deduplicated": deduplicated,
        }

        # Broadcast entity creation event
        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": created_id,
                "entity_type": entity_type,
                "name": entity_data.get("name"),
            },
            org_id=group_id,
        )

        log.info("create_entity_completed", **result)
        return result

    except Exception as e:
        log.exception(
            "create_entity_failed",
            error=str(e),
            entity_id=entity_data.get("id"),
        )
        raise


async def project_memory_batch(
    ctx: dict[str, Any],  # noqa: ARG001
    sources_data: list[dict[str, Any]],
    group_id: str,
    *,
    created_source_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Project prose-bearing source entities into native graph handles."""
    from sibyl_core.models.entities import Entity

    embedding_provider = configured_embedding_provider()
    with capture_embedding_usage(embedding_provider) as embedding_usage:
        sources = [Entity.model_validate(source_data) for source_data in sources_data]
        runtime = await get_surreal_graph_runtime(
            group_id,
            embedding_provider=embedding_provider,
        )
        projection = await project_memory_entities(
            entity_manager=runtime.entity_manager,
            relationship_manager=runtime.relationship_manager,
            sources=sources,
            group_id=group_id,
            created_source_ids=created_source_ids,
            generate_embeddings=True,
        )

    result = {
        "sources": projection.sources,
        "extracted": projection.extracted,
        "projected_entities": projection.projected_entities,
        "relationships": projection.relationships,
        "projection_state": projection.projection_state,
        "skipped": projection.skipped,
        "errors": list(projection.errors),
        "embedding_usage": embedding_usage,
    }
    if projection.errors:
        log.warning("memory_projection_batch_failed", **result)
    else:
        log.info("memory_projection_batch_complete", **result)
    return result


async def backfill_entity_embeddings(
    ctx: dict[str, Any],  # noqa: ARG001
    entities_data: list[dict[str, Any]],
    group_id: str,
    *,
    relationships: list[dict[str, Any]] | None = None,
    completion_manifest: dict[str, Any] | None = None,
    operational_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate native graph embeddings after a lexical-first write."""
    embedding_provider = configured_embedding_provider()
    with capture_embedding_usage(embedding_provider) as embedding_usage:
        runtime = await get_surreal_graph_runtime(
            group_id,
            embedding_provider=embedding_provider,
        )
        if operational_source is not None:
            return await _backfill_operational_embeddings(
                runtime,
                entities_data,
                group_id,
                binding=operational_source,
                relationships=relationships,
                completion_manifest=completion_manifest,
                embedding_usage=embedding_usage,
            )
        return await _backfill_unbound_embeddings(
            runtime,
            entities_data,
            group_id,
            relationships=relationships,
            completion_manifest=completion_manifest,
            embedding_usage=embedding_usage,
        )


async def _backfill_unbound_embeddings(
    runtime, entities_data, group_id, *, relationships, completion_manifest, embedding_usage
):
    from sibyl_core.models.entities import Entity, Relationship

    expected_manifest = Entity.model_validate(completion_manifest) if completion_manifest else None
    if expected_manifest is not None:
        manifest_state = await _load_operational_manifest_state(
            runtime.entity_manager,
            expected_manifest,
        )
        if manifest_state == "missing":
            raise RuntimeError("operational embedding manifest is missing")
        if manifest_state == "complete":
            manifest_state = await runtime.entity_manager.complete_embedding_manifest(
                expected_manifest, complete=False
            )
        if manifest_state in {"complete", "stale"}:
            return {
                "entities": 0,
                "relationships": 0,
                "entity_ids": [],
                "relationship_ids": [],
                "embedding_usage": embedding_usage,
                "manifest_state": manifest_state,
            }
    entities = [Entity.model_validate(entity_data) for entity_data in entities_data]
    created_ids = await _retry_surreal_write_conflict(
        "entity_embedding_backfill_entities",
        lambda: runtime.entity_manager.backfill_embeddings_if_current(entities),
    )
    expected_entity_ids = {entity.id for entity in entities}
    stale_entity_ids: list[str] = []
    if set(created_ids) != expected_entity_ids:
        if expected_manifest is not None:
            manifest_state = await _load_operational_manifest_state(
                runtime.entity_manager,
                expected_manifest,
            )
            if manifest_state == "complete":
                manifest_state = await runtime.entity_manager.complete_embedding_manifest(
                    expected_manifest, complete=False
                )
            if manifest_state in {"complete", "stale"}:
                return {
                    "entities": len(created_ids),
                    "relationships": 0,
                    "entity_ids": list(created_ids),
                    "relationship_ids": [],
                    "embedding_usage": embedding_usage,
                    "manifest_state": manifest_state,
                }
        missing_ids = sorted(expected_entity_ids - set(created_ids))
        present = await runtime.entity_manager.get_many(missing_ids)
        present_ids = {entity.id for entity in present}
        stale_entity_ids = [entity_id for entity_id in missing_ids if entity_id in present_ids]
        absent_ids = [entity_id for entity_id in missing_ids if entity_id not in present_ids]
        if absent_ids:
            raise RuntimeError(
                "partial entity embedding backfill; "
                f"missing current entities: {', '.join(absent_ids)}"
            )
        # A row retired since the job was queued keeps its text here; the sweep
        # embeds it if it is restored.
        withheld_ids = {
            entity.id for entity in present if not graph_metadata_recallable(entity.metadata)
        }
        log.warning(
            "entity_embedding_backfill_stale_expectations",
            entity_ids=stale_entity_ids,
            withheld_ids=sorted(withheld_ids),
            group_id=group_id,
        )
        protected_ids = {entity.id for entity in entities if entity.derivation_required}
        protected_ids.update(entity.id for entity in present if entity.derivation_required)
        # A protected publication cannot adopt newer ancestry from an old queue item.
        present = [entity for entity in present if entity.id not in protected_ids | withheld_ids]
        # Reconcile current evidence through the same text-fenced writer.
        # A second change leaves the manifest incomplete for a later drain.
        refreshed_ids = await _retry_surreal_write_conflict(
            "entity_embedding_backfill_current_entities",
            lambda: runtime.entity_manager.backfill_embeddings_if_current(present),
        )
        created_ids = list(dict.fromkeys([*created_ids, *refreshed_ids]))
        if expected_entity_ids - set(created_ids) - protected_ids - withheld_ids:
            raise RuntimeError("entity embedding evidence changed during reconciliation")

    relationship_ids: list[str] = []
    if relationships:
        relationship_models = [
            Relationship.model_validate(relationship_data) for relationship_data in relationships
        ]
        create_direct_bulk = getattr(runtime.relationship_manager, "create_direct_bulk", None)
        if callable(create_direct_bulk):
            relationship_ids = list(
                await _retry_surreal_write_conflict(
                    "entity_embedding_backfill_relationships",
                    lambda: create_direct_bulk(
                        relationship_models,
                        generate_embeddings=True,
                    ),
                )
            )
        else:
            relationship_ids = [
                await runtime.relationship_manager.create(relationship)
                for relationship in relationship_models
            ]
        expected_relationship_ids = {relationship.id for relationship in relationship_models}
        if set(relationship_ids) != expected_relationship_ids:
            missing_ids = sorted(expected_relationship_ids - set(relationship_ids))
            raise RuntimeError(
                "partial relationship embedding backfill; "
                f"missing current relationships: {', '.join(missing_ids)}"
            )

    manifest_state = None
    if expected_manifest is not None:
        manifest_state = await _complete_operational_manifest(
            runtime.entity_manager,
            expected_manifest,
            group_id=group_id,
        )
        if manifest_state == "missing":
            raise RuntimeError("operational embedding manifest disappeared")
        if manifest_state == "incomplete":
            raise RuntimeError("operational embedding manifest has incomplete current embeddings")

    result = {
        "entities": len(created_ids),
        "relationships": len(relationship_ids),
        "entity_ids": list(created_ids),
        "relationship_ids": relationship_ids,
        "embedding_usage": embedding_usage,
    }
    if stale_entity_ids:
        result["stale_entity_ids"] = stale_entity_ids
    if manifest_state is not None:
        result["manifest_state"] = manifest_state
    log.info("entity_embedding_backfill_complete", **result)
    return result


async def create_learning_episode(
    ctx: dict[str, Any],  # noqa: ARG001
    task_data: dict[str, Any],
    group_id: str,
    *,
    policy_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a learning episode from a completed task.

    This job runs in the background so task completion returns fast while
    SurrealDB persists the distilled learning artifact natively.

    Args:
        ctx: arq context
        task_data: Serialized task dict (from task.model_dump())
        group_id: Organization ID
        policy_context: Serialized actor/project policy context

    Returns:
        Dict with episode creation results
    """
    from sibyl_core.models.entities import Relationship, RelationshipType
    from sibyl_core.models.tasks import Task

    task = Task.model_validate(task_data)

    log.info(
        "create_learning_episode_started",
        task_id=task.id,
        task_title=task.title,
    )

    try:
        decision, restored_policy_context = await _authorize_learning_job_write(
            action="memory.task_learning.episode",
            task_id=task.id,
            project_id=task.project_id,
            group_id=group_id,
            policy_context_payload=policy_context,
        )
        runtime = await get_surreal_graph_runtime(
            group_id, embedding_provider=configured_embedding_provider()
        )
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        episode = build_learning_episode(task)
        _attach_learning_policy_metadata(episode, decision)

        episode_id = await entity_manager.create_direct(episode)

        log.info(
            "create_learning_episode_entity_created",
            episode_id=episode_id,
            task_id=task.id,
        )

        # Link episode back to task and inherit its knowledge, in one write
        inherited = await _inherited_knowledge_links(
            relationship_manager,
            source_id=episode_id,
            task_id=task.id,
        )
        written = await _persist_learning_links(
            relationship_manager,
            [
                Relationship(
                    id=f"rel_episode_{task.id}",
                    source_id=episode_id,
                    target_id=task.id,
                    relationship_type=RelationshipType.DERIVED_FROM,
                ),
                *inherited,
            ],
            log_event="learning_episode_links_failed",
        )
        inherited_count = sum(1 for link in inherited if link.id in written)

        result = {
            "episode_id": episode_id,
            "task_id": task.id,
            "inherited_relationships": inherited_count,
        }

        # Broadcast episode creation
        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": episode_id,
                "entity_type": "episode",
                "name": episode.name,
                "derived_from": task.id,
            },
            org_id=group_id,
        )

        await _log_learning_job_audit(
            action="memory.task_learning.episode",
            group_id=group_id,
            task_id=task.id,
            project_id=task.project_id,
            policy_context=restored_policy_context,
            decision=decision,
            derived_id=episode_id,
        )
        log.info("create_learning_episode_completed", **result)
        return result

    except Exception as e:
        log.exception(
            "create_learning_episode_failed",
            task_id=task.id,
            error=str(e),
        )
        raise


async def create_learning_procedure(
    ctx: dict[str, Any],  # noqa: ARG001
    task_data: dict[str, Any],
    group_id: str,
    *,
    policy_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a reusable procedure from a completed task."""
    from sibyl_core.models.entities import Relationship, RelationshipType
    from sibyl_core.models.tasks import Task

    task = Task.model_validate(task_data)

    log.info(
        "create_learning_procedure_started",
        task_id=task.id,
        task_title=task.title,
    )

    try:
        decision, restored_policy_context = await _authorize_learning_job_write(
            action="memory.task_learning.procedure",
            task_id=task.id,
            project_id=task.project_id,
            group_id=group_id,
            policy_context_payload=policy_context,
        )
        runtime = await get_surreal_graph_runtime(
            group_id, embedding_provider=configured_embedding_provider()
        )
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        notes_getter = getattr(entity_manager, "get_notes_for_task", None)
        note_contents: list[str] = []
        if callable(notes_getter):
            try:
                notes = await notes_getter(task.id, limit=20)
                note_contents = [
                    note.content for note in notes if getattr(note, "content", "").strip()
                ]
            except Exception as exc:
                log.debug(
                    "create_learning_procedure_notes_failed",
                    task_id=task.id,
                    error=str(exc),
                )

        procedure = build_learning_procedure(task, note_contents)
        if procedure is None:
            result = {
                "procedure_id": None,
                "task_id": task.id,
                "notes_used": len(note_contents),
                "created": False,
            }
            log.info("create_learning_procedure_skipped", **result)
            return result

        _attach_learning_policy_metadata(procedure, decision)
        procedure_id = await entity_manager.create_direct(procedure)

        inherited = await _inherited_knowledge_links(
            relationship_manager,
            source_id=procedure_id,
            task_id=task.id,
        )
        written = await _persist_learning_links(
            relationship_manager,
            [
                Relationship(
                    id=f"rel_task_{task.id}_procedure",
                    source_id=task.id,
                    target_id=procedure_id,
                    relationship_type=RelationshipType.USES_PROCEDURE,
                ),
                Relationship(
                    id=f"rel_procedure_{task.id}",
                    source_id=procedure_id,
                    target_id=task.id,
                    relationship_type=RelationshipType.DERIVED_FROM,
                ),
                *inherited,
            ],
            log_event="learning_procedure_links_failed",
        )
        inherited_count = sum(1 for link in inherited if link.id in written)

        result = {
            "procedure_id": procedure_id,
            "task_id": task.id,
            "notes_used": len(note_contents),
            "inherited_relationships": inherited_count,
            "created": True,
        }

        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": procedure_id,
                "entity_type": "procedure",
                "name": procedure.name,
                "derived_from": task.id,
            },
            org_id=group_id,
        )

        await _log_learning_job_audit(
            action="memory.task_learning.procedure",
            group_id=group_id,
            task_id=task.id,
            project_id=task.project_id,
            policy_context=restored_policy_context,
            decision=decision,
            derived_id=procedure_id,
        )
        log.info("create_learning_procedure_completed", **result)
        return result

    except Exception as e:
        log.exception(
            "create_learning_procedure_failed",
            task_id=task.id,
            error=str(e),
        )
        raise


async def update_task(
    ctx: dict[str, Any],  # noqa: ARG001
    task_id: str,
    updates: dict[str, Any],
    group_id: str,
    epic_id: str | None = None,
    new_status: str | None = None,
    add_depends_on: list[str] | None = None,
    remove_depends_on: list[str] | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Update a task asynchronously with epic relationship and auto-start logic.

    Task-aware background job that handles concerns the generic update_entity
    doesn't: BELONGS_TO epic relationships, epic auto-start on forward progress,
    and DEPENDS_ON dependency mutations.

    Args:
        ctx: arq context
        task_id: The task entity ID to update
        updates: Dict of field names to new values
        group_id: Organization ID
        epic_id: Epic ID if being set/changed (triggers BELONGS_TO creation)
        new_status: New task status (triggers epic auto-start check)
        add_depends_on: Task IDs to add as dependencies
        remove_depends_on: Task IDs to remove as dependencies

    Returns:
        Dict with update results
    """
    from sibyl.locks import entity_lock
    from sibyl.services.work_item_workflow import status_edit_completion
    from sibyl_core.models.entities import Relationship, RelationshipType

    add_depends_on = add_depends_on or []
    remove_depends_on = remove_depends_on or []

    log.info(
        "update_task_started",
        task_id=task_id,
        fields=list(updates.keys()),
        epic_id=epic_id,
        add_deps=len(add_depends_on),
        remove_deps=len(remove_depends_on),
    )

    try:
        async with entity_lock(group_id, task_id, blocking=True) as lock_token:
            if not lock_token:
                log.warning("update_task_lock_failed", task_id=task_id)
                return {"task_id": task_id, "success": False, "message": "Lock contention"}

            runtime = await get_surreal_graph_runtime(group_id)
            entity_manager = runtime.entity_manager

            # Checked again here, since the epic may have gone since the request.
            if epic_id and not await _entity_exists(entity_manager, epic_id):
                log.warning("update_task_epic_gone", task_id=task_id, epic_id=epic_id)
                return {"task_id": task_id, "success": False, "message": "Epic not found"}

            if "status" in updates:
                # Decided here, under the lock, from the status this write
                # replaces. modified_by names the editor: the request built it
                # from the caller's credentials, never from the body.
                updates = {
                    **updates,
                    **await status_edit_completion(
                        entity_manager,
                        task_id,
                        updates["status"],
                        actor_id=updates.get("modified_by"),
                    ),
                }

            # Perform the entity field update (skip if only dep changes)
            if expected_revision is None:
                updated = await entity_manager.update(task_id, updates)
            else:
                updated = await entity_manager.update(
                    task_id,
                    updates,
                    expected_revision=expected_revision,
                )
            if not updated:
                log.warning("update_task_no_changes", task_id=task_id)
                return {"task_id": task_id, "success": False, "message": "No changes made"}
            await enqueue_owed_embedding(updated, group_id)

            # Create relationship manager if any relationship changes needed
            needs_rel_mgr = epic_id is not None or add_depends_on or remove_depends_on
            if needs_rel_mgr:
                relationship_manager = runtime.relationship_manager

            # Create BELONGS_TO relationship for epic (if epic_id was set/changed)
            if epic_id is not None:
                belongs_to_epic = Relationship(
                    id=f"rel_{task_id}_belongs_to_{epic_id}",
                    source_id=task_id,
                    target_id=epic_id,
                    relationship_type=RelationshipType.BELONGS_TO,
                )
                await relationship_manager.create(belongs_to_epic)

            # Handle dependency mutations
            for dep_id in add_depends_on:
                dep_rel = Relationship(
                    id=f"rel_{task_id}_depends_on_{dep_id}",
                    source_id=task_id,
                    target_id=dep_id,
                    relationship_type=RelationshipType.DEPENDS_ON,
                )
                await relationship_manager.create(dep_rel)
            for dep_id in remove_depends_on:
                await relationship_manager.delete_between(
                    task_id, dep_id, RelationshipType.DEPENDS_ON
                )

            # Auto-start epic if task moves to forward-progress state
            if new_status:
                task_entity = updated or await entity_manager.get(task_id)
                resolved_epic = epic_id or (
                    task_entity.metadata.get("epic_id") if task_entity else None
                )
                if resolved_epic:
                    await _maybe_start_epic_bg(entity_manager, task_id, resolved_epic, new_status)

        # Broadcast outside the lock
        broadcast_data: dict[str, Any] = {
            "id": task_id,
            "entity_type": "task",
            "action": "update_task",
            **updates,
        }
        if updated:
            broadcast_data["name"] = updated.name
        await _safe_broadcast(WSEvent.ENTITY_UPDATED, broadcast_data, org_id=group_id)

        log.info("update_task_completed", task_id=task_id, fields=list(updates.keys()))
        return {
            "task_id": task_id,
            "updated_fields": list(updates.keys()),
            "revision": updated.revision,
            "success": True,
        }

    except Exception as e:
        log.exception("update_task_failed", task_id=task_id, error=str(e))
        raise


async def _entity_exists(entity_manager: Any, entity_id: str) -> bool:
    from sibyl_core.errors import EntityNotFoundError

    try:
        return await entity_manager.get(entity_id) is not None
    except (EntityNotFoundError, KeyError):
        return False


async def _maybe_start_epic_bg(
    entity_manager: Any,
    task_id: str,
    epic_id: str,
    task_status: str,
) -> bool:
    """Auto-start epic if task moves to forward-progress state (background job variant).

    Same logic as tasks.py:_maybe_start_epic but lives here so the background
    job doesn't import from the route module.
    """
    from datetime import UTC, datetime

    from sibyl_core.models.tasks import EpicStatus

    forward_progress_states = {"doing", "review", "blocked"}
    if task_status not in forward_progress_states:
        return False

    try:
        epic = await entity_manager.get(epic_id)
    except KeyError:
        return False
    if not epic or epic.metadata.get("status") != "planning":
        return False

    await entity_manager.update(
        epic_id,
        {"status": EpicStatus.IN_PROGRESS, "started_at": datetime.now(UTC)},
    )
    log.info("Epic auto-started (bg)", epic_id=epic_id, task_id=task_id, task_status=task_status)
    return True


async def update_entity(
    ctx: dict[str, Any],  # noqa: ARG001
    entity_id: str,
    updates: dict[str, Any],
    entity_type: str,
    group_id: str,
) -> dict[str, Any]:
    """Update entity fields asynchronously.

    Generic entity update job that works for any entity type.
    Runs in the background so callers get fast responses.

    Args:
        ctx: arq context
        entity_id: The entity ID to update
        updates: Dict of field names to new values
        entity_type: Type string (episode, pattern, task, project, etc.)
        group_id: Organization ID

    Returns:
        Dict with update results
    """
    log.info(
        "update_entity_started",
        entity_id=entity_id,
        entity_type=entity_type,
        fields=list(updates.keys()),
    )

    try:
        runtime = await get_surreal_graph_runtime(group_id)
        entity_manager = runtime.entity_manager

        # Perform the update
        result = await entity_manager.update(entity_id, updates)
        if result is not None:
            await enqueue_owed_embedding(result, group_id)

        if result is not None and "content" in updates:
            # A rewritten body invalidates every span cut from the old one, and
            # those spans keep serving the previous revision until replaced.
            passage_result = await reproject_entity_passages(
                entity_manager=entity_manager,
                relationship_manager=runtime.relationship_manager,
                source=result,
                group_id=group_id,
                created_source_id=entity_id,
            )
            if passage_result.errors:
                # Raised rather than logged so the queue's retry semantics
                # engage: returning success here would retire the job while
                # stale spans of the previous body are still searchable, and
                # nothing else would ever come back for them.
                log.error(
                    "update_entity_passage_reprojection_failed",
                    entity_id=entity_id,
                    errors=passage_result.errors,
                )
                raise RuntimeError(
                    f"passage reprojection incomplete for {entity_id}: "
                    f"{'; '.join(passage_result.errors)}"
                )
        elif result is not None and scope_bearing_entity_update(updates):
            # A scope-only edit leaves the cut valid but changes who may read
            # the spans; their inherited stamps have to follow the parent or a
            # tightened memory keeps serving its text through search. The
            # managers enable the failed-write recovery path: a later retrigger
            # never comes because the parent already carries the new stamps.
            await restamp_entity_passages(
                entity_manager=entity_manager,
                source=result,
                created_source_id=entity_id,
                relationship_manager=runtime.relationship_manager,
                group_id=group_id,
            )

        if result:
            # Broadcast update event
            await _safe_broadcast(
                WSEvent.ENTITY_UPDATED,
                {
                    "id": entity_id,
                    "entity_type": entity_type,
                    "fields": list(updates.keys()),
                },
                org_id=group_id,
            )

            log.info(
                "update_entity_completed",
                entity_id=entity_id,
                entity_type=entity_type,
                fields=list(updates.keys()),
            )

            return {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "updated_fields": list(updates.keys()),
                "success": True,
            }

        log.warning("update_entity_no_changes", entity_id=entity_id)
        return {
            "entity_id": entity_id,
            "entity_type": entity_type,
            "updated_fields": [],
            "success": False,
            "message": "No changes made",
        }

    except Exception as e:
        log.exception(
            "update_entity_failed",
            entity_id=entity_id,
            entity_type=entity_type,
            error=str(e),
        )
        raise


async def _backfill_operational_embeddings(
    runtime,
    entities_data,
    group_id,
    *,
    binding,
    relationships,
    completion_manifest,
    embedding_usage,
):
    import json

    from sibyl.services.operational_capture import OperationalPublicationJob
    from sibyl_core.models.entities import EntityType
    from sibyl_core.projection.experience import operational_experience_manifest_with_state
    from sibyl_core.services.source_observations import SourceUnavailableError

    result = {
        "entities": 0,
        "relationships": 0,
        "entity_ids": [],
        "relationship_ids": [],
        "embedding_usage": embedding_usage,
    }
    try:
        job = OperationalPublicationJob.model_validate_json(json.dumps(binding, allow_nan=False))
        source = await job.source()
        if source.observation.source.organization_id != group_id or relationships:
            raise SourceUnavailableError
        projection = await source.projection()
        expected = [
            entity
            for entity in projection.entities
            if entity.entity_type is not EntityType.ARTIFACT
        ]
        from sibyl_core.models.entities import Entity

        queued_entities = [Entity.model_validate(item) for item in entities_data]
        bookkeeping = {"created_at", "updated_at"}
        if [entity.model_dump(mode="json", exclude=bookkeeping) for entity in queued_entities] != [
            entity.model_dump(mode="json", exclude=bookkeeping) for entity in expected
        ]:
            raise SourceUnavailableError
        manifest = operational_experience_manifest_with_state(projection, "complete")
        if completion_manifest != manifest.model_dump(mode="json"):
            # Entity model timestamps are projection bookkeeping; the retained
            # source and semantic manifest identity are checked independently.
            queued = Entity.model_validate(completion_manifest)
            if (
                queued.id != manifest.id
                or queued.metadata != manifest.metadata
                or queued.content != manifest.content
                or queued.created_by != manifest.created_by
            ):
                raise SourceUnavailableError
        ids = await runtime.entity_manager.backfill_embeddings_if_current(
            expected,
            operational_source=source,
        )
        result.update(entities=len(ids), entity_ids=ids)
        if set(ids) != {entity.id for entity in expected}:
            raise SourceUnavailableError
        relationship_ids = await runtime.relationship_manager.publish_operational_relationships(
            source, generate_embeddings=True
        )
        result.update(relationships=len(relationship_ids), relationship_ids=relationship_ids)
        if set(relationship_ids) != set(projection.manifest.relationship_ids):
            raise SourceUnavailableError
        result["manifest_state"] = await runtime.entity_manager.publish_operational_manifest(
            source,
            embedding_pending=False,
        )
        if result["manifest_state"] not in {"completed", "complete"}:
            raise SourceUnavailableError
    except SourceUnavailableError:
        result["manifest_state"] = "stale"
    return result
