"""Jobs for the work that follows from a stored entity.

A request stores what it was given before it answers. The links, passages,
projections, vectors and lessons that follow from it are made here, from the
row as it is stored when a job reads it, never from the copy the job was queued
with. So it does not matter in which order the jobs of two saves run.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import structlog

from sibyl.api.event_types import WSEvent
from sibyl.jobs.earlier_version import write_parked_notes
from sibyl.persistence.auth_runtime import log_memory_audit_event
from sibyl_core.auth import MemoryPolicyContext, authorize_memory_write
from sibyl_core.auth.memory_policy import (
    MemoryPolicyAction,
    MemoryPolicyDecision,
    server_provenance_metadata,
    stamp_memory_scope_metadata,
)
from sibyl_core.embeddings.providers import (
    capture_embedding_usage,
    configured_embedding_provider,
)
from sibyl_core.errors import EntityExistsError, RevisionConflictError
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_retired
from sibyl_core.models.tasks import Task
from sibyl_core.projection import (
    project_memory_entities,
    project_memory_entity,
    reproject_entity_passages,
)
from sibyl_core.services.graph import get_surreal_graph_runtime
from sibyl_core.services.graph_embeddings import withheld_entity_ids
from sibyl_core.services.graph_write_authority import (
    ReadRow,
    description_is_filled_in,
    row_author,
    row_project,
)
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.surreal_content import MemoryScope
from sibyl_core.tasks.distillation import (
    build_learning_episode,
    build_learning_procedure,
    text_was_edited,
)
from sibyl_core.tasks.notes import shared_task_note_contents
from sibyl_core.tasks.workflow import start_planned_epic
from sibyl_core.tools.add import _build_relationship, _create_entity_record, _existing_row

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


async def _safe_broadcast(event: str, data: dict[str, Any], *, org_id: str) -> None:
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
    policy_context = (
        None
        if policy_context_payload is None
        else MemoryPolicyContext.from_payload(policy_context_payload)
    )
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


def _attach_learning_policy_metadata(
    entity: Any,
    decision: MemoryPolicyDecision,
    policy_context: MemoryPolicyContext | None,
) -> None:
    """Record who a learning belongs to: its audience, and who finished the task.

    A task outside every project leaves its learning private, and a private row
    that names nobody is readable by nobody.
    """
    author = policy_context.actor_user_id if policy_context else None
    metadata = dict(getattr(entity, "metadata", {}) or {})
    # A task that names its own readers has already passed them on.
    if "memory_scope" not in metadata:
        metadata = stamp_memory_scope_metadata(
            metadata,
            memory_scope=decision.memory_scope,
            scope_key=decision.scope_key,
            principal_id=author,
        ) | server_provenance_metadata(metadata)
    metadata |= {
        "policy_allowed": decision.allowed,
        "policy_reason": decision.reason,
        "source_surface": "job",
    }
    object.__setattr__(entity, "metadata", metadata)
    object.__setattr__(entity, "created_by", author)


class _NewerRowStoredError(Exception):
    """A row that was saved after the one a job carries."""


def _has_text_of(row: Any, queued: Any) -> bool:
    """Whether a stored entry says what a queued one does, as after a job that runs again."""
    return row.content.strip() == (queued.content or queued.description).strip() and (
        description_is_filled_in(queued) or row.description.strip() == queued.description.strip()
    )


async def _row_to_derive_from(
    entity_manager: Any,
    entity: Any,
    *,
    group_id: str,
) -> tuple[Any, bool]:
    """The stored row a job is about, and whether the job had to store it itself.

    ``observed_revision`` says that the request stored the row. Without it, the
    job was queued by a server of 1.8.0 or earlier, which left that to the job:
    the row is stored now, unless its author has a newer one there already. The
    row is None when it was deleted since the request.
    """
    author, project = row_author(entity), row_project(entity)

    async def own_id(read: ReadRow) -> str:
        row = await read(entity.id)
        if row is not None:
            somebody_elses = EntityExistsError(f"{entity.id} is somebody else's by now")
            if row_author(row) not in (None, author):
                raise somebody_elses
            if row.updated_at > entity.updated_at:
                raise _NewerRowStoredError
            if row_project(row) != project:
                raise somebody_elses
        return entity.id

    if entity.observed_revision is not None:
        return await _existing_row(entity_manager, entity.id), False
    try:
        created = await _create_entity_record(
            entity_manager,
            entity,
            own_id=own_id,
            organization_id=group_id,
        )
    except _NewerRowStoredError:
        row = await _existing_row(entity_manager, entity.id)
        if row is not None and not _has_text_of(row, entity):
            log.warning(
                "earlier_save_not_taken_over",
                entity_id=entity.id,
                reason="The entry changed after this save, so it keeps the text that it has now.",
            )
        return row, False
    return created, True


async def create_entity(  # noqa: PLR0915
    ctx: dict[str, Any],
    entity_data: dict[str, Any],
    entity_type: str,
    group_id: str,
    relationships: list[dict[str, Any]] | None = None,
    auto_link_params: dict[str, Any] | None = None,
    generate_embeddings: bool = True,
) -> dict[str, Any]:
    """Make what follows from a stored entity: vectors, links, passages and projections.

    Args:
        ctx: arq context
        entity_data: Serialized entity dict (from entity.model_dump()), with the
            ``observed_revision`` it was stored under
        entity_type: Type string (episode, pattern, task, project)
        group_id: Organization ID
        relationships: The links the entity declares, stored with it
        auto_link_params: Parameters for auto-link discovery (always runs if provided)

    Returns:
        Dict with what was made
    """
    from sibyl_core.models.entities import (
        Entity,
        Episode,
        Pattern,
        Procedure,
        Relationship,
        RelationshipType,
    )
    from sibyl_core.models.tasks import Epic, Project

    log.info(
        "create_entity_started",
        entity_id=entity_data.get("id"),
        entity_type=entity_type,
        relationships_count=len(relationships or ()),
    )

    try:
        runtime = await get_surreal_graph_runtime(
            group_id,
            embedding_provider=configured_embedding_provider(),
        )
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        models: dict[str, type[Entity]] = {
            "task": Task,
            "project": Project,
            "epic": Epic,
            "pattern": Pattern,
            "procedure": Procedure,
        }
        queued = models.get(entity_type, Episode).model_validate(entity_data)
        entity, stored_here = await _row_to_derive_from(entity_manager, queued, group_id=group_id)
        if entity is None:
            log.info("create_entity_row_gone", entity_id=entity_data.get("id"))
            return {
                "entity_id": entity_data.get("id"),
                "entity_type": entity_type,
                "skipped": "deleted",
            }
        created_id = entity.id

        async def finish_notes_of_an_earlier_version() -> None:
            if queued.observed_revision is None and "redis" in ctx:
                await write_parked_notes(
                    ctx["redis"],
                    created_id,
                    entity_manager=entity_manager,
                    relationship_manager=relationship_manager,
                )

        await finish_notes_of_an_earlier_version()

        # A near-duplicate is linked, not merged: callers already hold this id.
        # The search embeds the text, so a retired memory is not looked up.
        dedup_target_id: str | None = None
        deduplicated = False
        if entity_type not in ("task", "project", "epic") and not graph_metadata_retired(
            entity.metadata or {}
        ):
            try:
                from sibyl_core.tools.conflicts import find_similar_entities

                similar = await find_similar_entities(
                    title=entity.name,
                    content=entity.content or entity.description,
                    organization_id=group_id,
                    entity_types=[entity_type],
                    allowed_memory_scope_keys=None,
                    exclude_id=created_id,
                    limit=1,
                    min_score=0.95,
                )
                if similar:
                    dedup_target_id = similar[0][0]
                    log.info(
                        "dedup_on_write_match",
                        new_name=entity.name,
                        existing_id=dedup_target_id,
                        existing_name=similar[0][1],
                        score=f"{similar[0][3]:.3f}",
                    )
                    deduplicated = True
            except Exception as e:
                log.debug("dedup_on_write_check_skipped", error=str(e))

        if generate_embeddings:
            await entity_manager.embed_stored([entity])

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

        # The links the entity declares were stored with it. One that is gone
        # by now was taken back, and embedding it would make it again.
        declared = [_build_relationship(link) for link in relationships or ()]
        if declared and not stored_here:
            linked = {
                link.id
                for link in await relationship_manager.get_for_entity(
                    created_id, direction="outgoing"
                )
            }
            declared = [link for link in declared if link.id in linked]
        relationships_created = len(declared)
        if stored_here or generate_embeddings:
            relationships_created = await _persist_job_relationships(
                relationship_manager,
                declared,
                generate_embeddings=generate_embeddings,
                log_event="create_entity_relationship_failed",
            )
        relationships_for_embedding_backfill.extend(declared)

        # Auto-link: discover related entities via similarity search
        auto_links_created = 0
        if auto_link_params:
            try:
                from sibyl_core.tools.core import _auto_discover_links

                auto_link_results = await _auto_discover_links(
                    entity_manager=entity_manager,
                    title=entity.name,
                    content=entity.content or entity.description,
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

        passage_result = await reproject_entity_passages(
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
                        backfill_entity.model_dump(mode="json", exclude={"embedding"})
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
                [entity.model_dump(mode="json", exclude={"embedding"})],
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
            "deduplicated": deduplicated,
        }

        # Once more, for a server that had seen the mark just before it went.
        await finish_notes_of_an_earlier_version()

        # Open screens read the entry again, now with its links and passages.
        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": created_id,
                "entity_type": entity_type,
            },
            org_id=group_id,
        )

        if passage_result.errors:
            # Passages of the text this save replaced may still answer searches,
            # and nobody looks again at a job that reports success.
            raise RuntimeError(
                f"passages of {created_id} are incomplete: {'; '.join(passage_result.errors)}"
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
        # A row that readers are not served keeps its text here, by the same
        # check the writer made; the sweep embeds it if that changes.
        withheld_ids = await withheld_entity_ids(
            runtime.client, sorted(present_ids), group_id=group_id
        )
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


async def _derive_from_task(
    entity_manager: Any,
    task_id: str,
    lesson_id: str,
    derive: Callable[[Any, datetime], Awaitable[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Derive from a task as it is stored, and once more if it changed meanwhile.

    A task that is finished twice has two jobs, which can run in either order or
    at the same time. The last thing each of them does is read the task again,
    so whichever writes last writes what the stored task says. None means that
    there is nothing to derive from: the task is gone, or it was deleted and
    saved again, and the new one has no learnings yet.

    When the task is gone, the lesson is deleted only if this call created its row,
    also if the call failed after that. The row has the `created_at` of this call
    then, and is at revision 1, because a write that replaces a row raises that.
    Any other lesson stays: the delete of the task may have decided to keep it.
    """
    began = datetime.now(UTC)
    task = await _existing_row(entity_manager, task_id)
    while isinstance(task, Task) and task.learnings:
        try:
            derived = await derive(task, began)
        except Exception:
            if await _existing_row(entity_manager, task_id) is not None:
                raise
            task = None
            break
        now = await _existing_row(entity_manager, task_id)
        if now is not None and (
            not isinstance(now, Task) or not now.learnings or now.stored_state == task.stored_state
        ):
            return derived
        task = now
    log.info("task_learning_nothing_stored", task_id=task_id, task_gone=task is None)
    if task is None:
        lesson = await _existing_row(entity_manager, lesson_id)
        created = lesson and lesson.created_at == began and lesson.revision == 1
        # No row is at revision 0, so this deletes only while the task is gone.
        with suppress(RevisionConflictError):
            await entity_manager.delete_many(
                [task_id],
                at_revision=(task_id, 0),
                made_from=task_id,
                lessons=(lesson_id,) if created else (),
            )
    return None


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
        task_data: Serialized task dict (from task.model_dump()), which says
            what task to read
        group_id: Organization ID
        policy_context: Serialized actor/project policy context

    Returns:
        Dict with episode creation results
    """
    from sibyl_core.models.entities import Relationship, RelationshipType

    task_id = str(task_data["id"])
    log.info("create_learning_episode_started", task_id=task_id)

    try:
        runtime = await get_surreal_graph_runtime(
            group_id, embedding_provider=configured_embedding_provider()
        )
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        async def derive(task: Any, began: datetime) -> dict[str, Any]:
            decision, restored_policy_context = await _authorize_learning_job_write(
                action="memory.task_learning.episode",
                task_id=task.id,
                project_id=task.project_id,
                group_id=group_id,
                policy_context_payload=policy_context,
            )
            episode = build_learning_episode(task)
            _attach_learning_policy_metadata(episode, decision, restored_policy_context)
            episode.created_at = began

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
            await _log_learning_job_audit(
                action="memory.task_learning.episode",
                group_id=group_id,
                task_id=task.id,
                project_id=task.project_id,
                policy_context=restored_policy_context,
                decision=decision,
                derived_id=episode_id,
            )
            return {
                "episode_id": episode_id,
                "task_id": task.id,
                "inherited_relationships": sum(1 for link in inherited if link.id in written),
            }

        result = await _derive_from_task(entity_manager, task_id, f"episode_{task_id}", derive)
        if result is None:
            return {"episode_id": None, "task_id": task_id, "inherited_relationships": 0}

        # Broadcast episode creation
        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": result["episode_id"],
                "entity_type": "episode",
            },
            org_id=group_id,
        )
        log.info("create_learning_episode_completed", **result)
        return result

    except Exception as e:
        log.exception(
            "create_learning_episode_failed",
            task_id=task_id,
            error=str(e),
        )
        raise


async def _drop_outgrown_procedure(entity_manager: Any, task_id: str, group_id: str) -> None:
    """Delete the procedure of a task whose learnings hold no steps any more.

    It came from the learnings of an earlier completion. One whose text a
    person edited since is theirs and stays.
    """
    procedure = await _existing_row(entity_manager, f"procedure_{task_id}")
    if procedure is None or text_was_edited(procedure):
        return
    with suppress(RevisionConflictError):
        await entity_manager.delete_many(
            [procedure.id], at_revision=(procedure.id, procedure.revision)
        )
        await _safe_broadcast(
            WSEvent.ENTITY_DELETED,
            {"id": procedure.id, "entity_type": "procedure"},
            org_id=group_id,
        )


async def create_learning_procedure(
    ctx: dict[str, Any],  # noqa: ARG001
    task_data: dict[str, Any],
    group_id: str,
    *,
    policy_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a reusable procedure from a completed task."""
    from sibyl_core.models.entities import Relationship, RelationshipType

    task_id = str(task_data["id"])
    log.info("create_learning_procedure_started", task_id=task_id)

    try:
        runtime = await get_surreal_graph_runtime(
            group_id, embedding_provider=configured_embedding_provider()
        )
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        async def derive(task: Any, began: datetime) -> dict[str, Any]:
            decision, restored_policy_context = await _authorize_learning_job_write(
                action="memory.task_learning.procedure",
                task_id=task.id,
                project_id=task.project_id,
                group_id=group_id,
                policy_context_payload=policy_context,
            )
            note_contents = await shared_task_note_contents(
                task, entity_manager=entity_manager, group_id=group_id
            )
            procedure = build_learning_procedure(task, note_contents)
            if procedure is None:
                await _drop_outgrown_procedure(entity_manager, task.id, group_id)
                return {
                    "procedure_id": None,
                    "task_id": task.id,
                    "notes_used": len(note_contents),
                    "created": False,
                }

            _attach_learning_policy_metadata(procedure, decision, restored_policy_context)
            procedure.created_at = began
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
            await _log_learning_job_audit(
                action="memory.task_learning.procedure",
                group_id=group_id,
                task_id=task.id,
                project_id=task.project_id,
                policy_context=restored_policy_context,
                decision=decision,
                derived_id=procedure_id,
            )
            return {
                "procedure_id": procedure_id,
                "task_id": task.id,
                "notes_used": len(note_contents),
                "inherited_relationships": sum(1 for link in inherited if link.id in written),
                "created": True,
            }

        result = await _derive_from_task(entity_manager, task_id, f"procedure_{task_id}", derive)
        if result is None or not result["created"]:
            result = result or {
                "procedure_id": None,
                "task_id": task_id,
                "notes_used": 0,
                "created": False,
            }
            log.info("create_learning_procedure_skipped", **result)
            return result

        await _safe_broadcast(
            WSEvent.ENTITY_CREATED,
            {
                "id": result["procedure_id"],
                "entity_type": "procedure",
            },
            org_id=group_id,
        )
        log.info("create_learning_procedure_completed", **result)
        return result

    except Exception as e:
        log.exception(
            "create_learning_procedure_failed",
            task_id=task_id,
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
) -> dict[str, Any]:
    """Apply a task edit that a server of 1.8.0 or earlier left in the queue.

    Requests apply their edits themselves, so nothing queues this job.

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
            updated = await entity_manager.update(task_id, updates)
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
                await start_planned_epic(entity_manager, updated, new_status)

        # Broadcast outside the lock
        await _safe_broadcast(
            WSEvent.ENTITY_UPDATED,
            {
                "id": task_id,
                "entity_type": "task",
                "action": "update_task",
                "fields": list(updates.keys()),
            },
            org_id=group_id,
        )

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
