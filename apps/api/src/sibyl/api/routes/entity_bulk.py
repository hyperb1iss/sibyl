"""Canonical bulk ownership for entity routes."""

import asyncio
from datetime import UTC, datetime
from functools import partial
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException

from sibyl.api.errors import (
    constraint_violation,
    safe_error_payload,
    title_taken,
    unprocessable_entity,
)
from sibyl.api.routes import (
    entity_contracts as contracts,
    entity_policy as policy,
    entity_serialization as serialization,
)
from sibyl.api.routes.tasks import address_task_note
from sibyl.api.schemas import (
    EntityBackgroundJobsRequeueRequest,
    EntityBackgroundJobsRequeueResponse,
    EntityBulkCreateRequest,
    EntityBulkCreateResponse,
)
from sibyl.api.stored_text import readable_body
from sibyl.auth.authorization import may_change_row, verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_organization,
    require_org_role,
)
from sibyl.persistence.content_runtime import (
    get_content_read_session_dependency,
)
from sibyl_core.auth import AuthOrganization, ProjectRole
from sibyl_core.errors import (
    EntityExistsError,
    EntityNotFoundError,
    SameEntryTwiceError,
    SharedEntryError,
)
from sibyl_core.memory_pipeline.spans import MemoryStructureError
from sibyl_core.models.entities import Entity, EntityType, Relationship
from sibyl_core.projection import (
    MANIFEST_STATE_COMPLETE,
    extract_projected_memory_entities,
    memories_with_passages,
    reproject_entity_passages,
)
from sibyl_core.services.graph_write_authority import ReadRow
from sibyl_core.tools.add import (
    ChangeCheck,
    ReplacedCheck,
    WriteTarget,
    _build_relationship,
    categories_of_save,
    refuse_narrower_scope,
    replaced_for,
    resolve_write_target,
    stand_in_links,
)
from sibyl_core.tools.helpers import ScopeGuard

log = structlog.get_logger()

router = APIRouter(
    prefix="/entities",
    tags=["entities"],
    dependencies=[Depends(require_org_role(*contracts.READ_ROLES))],
)


def _refusal(
    exc: EntityExistsError | EntityNotFoundError | SameEntryTwiceError | MemoryStructureError,
) -> HTTPException:
    """The answer to a batch that was turned down when it was about to be stored."""
    if isinstance(exc, MemoryStructureError):
        # The stored entry is atomic, and the new text is too long for that.
        return unprocessable_entity(
            str(exc),
            field=exc.field,
            remediation="Send atomic: false to take the declaration back.",
        )
    if isinstance(exc, EntityNotFoundError):
        # A note's task can go after the route has checked it.
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, EntityExistsError):
        return constraint_violation(
            "duplicate entity name in scope",
            remediation="Use a different title or update the existing entity.",
            details={"field": "name"},
        )
    return HTTPException(
        status_code=422,
        detail=safe_error_payload(
            error="same_entry_twice",
            message=str(exc),
            remediation=(
                "Give them different titles, or send only the one to keep. An entry is known "
                "by its type, project, category and title."
            ),
            details={"field": "name"},
        ),
    )


def _background_job_recovery(
    job: str,
    entity_ids: list[str],
) -> dict[str, Any]:
    return {
        "method": "POST",
        "endpoint": "/api/entities/bulk/requeue-background-jobs",
        "request": {"entity_ids": entity_ids, "jobs": [job]},
    }


def _memory_extraction_receipt(
    enqueue_result: Any,
    entity_ids: list[str],
) -> dict[str, Any]:
    receipt = {
        "status": enqueue_result.status,
        "job_ids": list(enqueue_result.job_ids),
        "queued_sources": enqueue_result.queued_sources,
        "skipped_sources": enqueue_result.skipped_sources,
        "queue_depth": enqueue_result.queue_depth,
        "reason": enqueue_result.reason,
    }
    if enqueue_result.status in {"partial", "backpressure"}:
        receipt["recovery"] = _background_job_recovery(
            "memory_extraction",
            entity_ids,
        )
    return receipt


async def _enqueue_bulk_memory_extraction(
    entities: list[Entity],
    created_ids: list[str],
    group_id: str,
) -> dict[str, Any]:
    try:
        from sibyl.jobs.memory_extraction import enqueue_memory_extraction_batches

        enqueue_result = await enqueue_memory_extraction_batches(
            [source.model_dump(mode="json") for source in entities],
            group_id,
            created_source_ids=created_ids,
        )
        log.info(
            "bulk_entity_memory_extraction_result",
            status=enqueue_result.status,
            jobs=len(enqueue_result.job_ids),
            queued_sources=enqueue_result.queued_sources,
            skipped_sources=enqueue_result.skipped_sources,
            reason=enqueue_result.reason,
        )
        return _memory_extraction_receipt(enqueue_result, created_ids)
    except Exception as exc:
        log.warning(
            "bulk_entity_memory_extraction_enqueue_failed",
            sources=len(entities),
            error=str(exc),
        )
        return {
            "status": "failed",
            "job_ids": [],
            "queued_sources": 0,
            "skipped_sources": len(entities),
            "reason": "enqueue_failed",
            "error_type": type(exc).__name__,
            "recovery": _background_job_recovery(
                "memory_extraction",
                created_ids,
            ),
        }


async def _cut_again(runtime: Any, stored: list[Entity], group_id: str) -> list[Entity]:
    """Cut the passages of the entries that have some, and return them without vectors.

    A new entry of a batch gets none. One that was saved before can have them,
    and they would go on serving its old text.
    """
    edited = [entity for entity in stored if entity.revision > 1]
    passages: list[Entity] = []
    for memory in await memories_with_passages(runtime.entity_manager, edited):
        result = await reproject_entity_passages(
            entity_manager=runtime.entity_manager,
            relationship_manager=runtime.relationship_manager,
            source=memory,
            group_id=group_id,
            generate_embeddings=False,
        )
        if result.errors:
            log.error("bulk_entity_passages_failed", entity_id=memory.id, errors=result.errors)
        passages.extend(result.created_passages)
    return passages


async def _authorize_bulk_entries(
    batch: EntityBulkCreateRequest,
    *,
    ctx: AuthContext,
    content_session: Any,
    entity_manager: Any,
    reader_scope: policy.ReaderScope,
) -> list[str | None]:
    """Admit every entry before anything is written, returning each one's scope key.

    A refused project, scope or link target fails the whole batch rather than
    landing the entries ahead of it.
    """
    verified_project_ids: set[str] = set()
    # One decision per declared audience, so a batch resolves team membership
    # once rather than once per entry.
    scope_key_by_audience: dict[tuple[str, str, str | None], str | None] = {}
    scope_keys: list[str | None] = []
    for entity in batch.entities:
        serialization.reject_unsupported_bulk_entry(entity)
        project = entity.metadata.get("project_id") if entity.metadata else None
        project_id = str(project) if project else None
        if project_id and project_id not in verified_project_ids:
            await verify_entity_project_access(
                content_session,
                ctx,
                project_id,
                required_role=ProjectRole.CONTRIBUTOR,
                require_existing_project=True,
            )
            verified_project_ids.add(project_id)
        fields = entity.metadata or {}
        # Bulk takes no work items, so these fields settle the audience.
        audience = (repr(fields.get("memory_scope")), repr(fields.get("scope_key")), project_id)
        if audience not in scope_key_by_audience:
            scope_key_by_audience[audience] = await policy.authorized_graph_scope_key(
                ctx,
                entity_type=entity.entity_type,
                metadata=entity.metadata,
                verified_project_id=project_id,
                surface="entities_bulk_create",
            )
        scope_keys.append(scope_key_by_audience[audience])
        await policy.validate_related_to_targets_for_write(
            ctx=ctx,
            organization_id=str(ctx.organization_id),
            entity_manager=entity_manager,
            related_to=entity.related_to,
            scope=reader_scope,
        )
    return scope_keys


async def _own_ids(
    read: ReadRow,
    *,
    batch: EntityBulkCreateRequest,
    built: list[Entity],
    principal_id: str | None,
    can_read: ScopeGuard,
    replaced: ReplacedCheck,
    may_change: ChangeCheck,
    targets: list[WriteTarget],
) -> list[str]:
    """The ID that each entry goes under, by the rules that a single save follows.

    So a batch can't replace another member's memory, move a row out of another
    project, or change who reads one, by reusing its title. The last call before
    the commit decides, and ``targets`` holds what it said.
    """
    placed: dict[str, Entity] = {}
    targets.clear()

    async def read_with_the_batch(entity_id: str) -> Entity | None:
        stored = await read(entity_id)
        return placed.get(entity_id, stored)

    for requested, entity in zip(batch.entities, built, strict=True):
        kind = entity.entity_type.value
        project = str(entity.metadata.get("project_id") or "") or None
        try:
            target = await resolve_write_target(
                read_with_the_batch,
                entity_type=kind,
                base_parts=serialization.bulk_identity_parts(requested, entity.metadata),
                title=entity.name,
                categories=categories_of_save(requested.category, requested.metadata),
                principal_id=principal_id,
                project=project,
                can_read=can_read,
                replaced=replaced,
                may_change=may_change,
            )
            if "memory_scope" not in entity.unnamed:
                refuse_narrower_scope(
                    target.row,
                    memory_scope=entity.metadata.get("memory_scope"),
                    scope_key=entity.metadata.get("scope_key"),
                    project=project,
                )
        except EntityExistsError as exc:
            shared = str(exc) if isinstance(exc, SharedEntryError) else None
            raise title_taken(kind, shared=shared) from exc
        placed[target.id] = entity
        targets.append(target)
    return [target.id for target in targets]


@router.post(
    "/bulk",
    response_model=EntityBulkCreateResponse,
    status_code=201,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES)), Depends(readable_body)],
)
async def create_entities_bulk(
    batch: EntityBulkCreateRequest,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    content_session: Any = Depends(get_content_read_session_dependency),
) -> EntityBulkCreateResponse:
    group_id = str(org.id)
    batch = batch.model_copy(
        update={
            "entities": [
                await address_task_note(entity, org=org, ctx=ctx) for entity in batch.entities
            ]
        }
    )
    runtime = await policy.get_entity_graph_runtime(group_id)
    # One snapshot of what this caller may read, taken before anything is
    # written and reused for every entry. Resolving per entry let a membership
    # change mid-request make sibling order matter, and re-resolving after
    # persistence meant an auth-store failure could raise with rows already in
    # the graph.
    reader_scope = await policy.reader_scope(ctx)
    scope_keys = await _authorize_bulk_entries(
        batch,
        ctx=ctx,
        content_session=content_session,
        entity_manager=runtime.entity_manager,
        reader_scope=reader_scope,
    )

    now = datetime.now(UTC)
    principal_id = str(ctx.user.id) if ctx.user is not None else None
    built: list[Entity] = [
        serialization.entity_from_bulk_create(
            requested,
            group_id=group_id,
            now=now,
            principal_id=principal_id,
            authorized_scope_key=scope_key,
        )
        for requested, scope_key in zip(batch.entities, scope_keys, strict=True)
    ]

    targets: list[WriteTarget] = []
    try:
        stored = await runtime.entity_manager.create_direct_bulk_authorized(
            built,
            own_ids=partial(
                _own_ids,
                batch=batch,
                built=built,
                principal_id=principal_id,
                can_read=reader_scope.can_read,
                replaced=replaced_for(runtime, group_id, reader_scope),
                may_change=partial(may_change_row, ctx),
                targets=targets,
            ),
        )
    except (
        EntityExistsError,
        EntityNotFoundError,
        SameEntryTwiceError,
        MemoryStructureError,
    ) as exc:
        raise _refusal(exc) from exc
    created_ids = [entity.id for entity in stored]

    relationships: list[Relationship] = []
    for created_id, entity, target in zip(created_ids, batch.entities, targets, strict=True):
        relationships.extend(
            map(_build_relationship, stand_in_links(created_id, target.stands_in_for))
        )
        relationships.extend(
            policy.declared_bulk_relationships(created_id, entity.related_to, now=now)
        )
    if relationships:
        create_direct_bulk = getattr(runtime.relationship_manager, "create_direct_bulk", None)
        if callable(create_direct_bulk):
            await create_direct_bulk(
                relationships,
                generate_embeddings=not batch.defer_embeddings,
            )
        else:
            await runtime.relationship_manager.create_bulk(relationships)

    owed_vectors = [*stored, *await _cut_again(runtime, stored, group_id)]
    background_jobs: dict[str, Any] = {}
    if not batch.defer_embeddings:
        await runtime.entity_manager.embed_stored(owed_vectors)
    else:
        try:
            from sibyl.jobs.queue import enqueue_entity_embedding_backfill

            embedding_job_id = await enqueue_entity_embedding_backfill(
                [entity.model_dump(mode="json") for entity in owed_vectors],
                group_id,
                relationships=[
                    relationship.model_dump(mode="json") for relationship in relationships
                ],
            )
            log.info(
                "bulk_entity_embedding_backfill_enqueued",
                job_id=embedding_job_id,
                entities=len(stored),
                relationships=len(relationships),
            )
            background_jobs["embedding_backfill"] = {
                "status": "queued",
                "job_ids": [embedding_job_id],
                "queued_entities": len(stored),
                "queued_relationships": len(relationships),
            }
        except Exception as exc:
            log.warning(
                "bulk_entity_embedding_backfill_enqueue_failed",
                entities=len(stored),
                relationships=len(relationships),
                error=str(exc),
            )
            background_jobs["embedding_backfill"] = {
                "status": "failed",
                "job_ids": [],
                "queued_entities": 0,
                "queued_relationships": 0,
                "reason": "enqueue_failed",
                "error_type": type(exc).__name__,
                "recovery": _background_job_recovery(
                    "embedding_backfill",
                    list(created_ids),
                ),
            }
    projection_sources: list[Entity] = []
    projection_source_ids: list[str] = []
    for source in stored:
        if extract_projected_memory_entities(source):
            projection_sources.append(source)
            projection_source_ids.append(source.id)

    if projection_sources:
        try:
            from sibyl.jobs.queue import enqueue_memory_projection

            projection_job_id = await enqueue_memory_projection(
                [source.model_dump(mode="json") for source in projection_sources],
                group_id,
                created_source_ids=projection_source_ids,
            )
            log.info(
                "bulk_entity_projection_enqueued",
                job_id=projection_job_id,
                sources=len(projection_sources),
            )
            background_jobs["memory_projection"] = {
                "status": "queued",
                "job_ids": [projection_job_id],
                "queued_sources": len(projection_sources),
                "skipped_sources": 0,
            }
        except Exception as exc:
            log.warning(
                "bulk_entity_projection_enqueue_failed",
                sources=len(projection_sources),
                error=str(exc),
            )
            background_jobs["memory_projection"] = {
                "status": "failed",
                "job_ids": [],
                "queued_sources": 0,
                "skipped_sources": len(projection_sources),
                "reason": "enqueue_failed",
                "error_type": type(exc).__name__,
                "recovery": _background_job_recovery(
                    "memory_projection",
                    list(projection_source_ids),
                ),
            }
    else:
        background_jobs["memory_projection"] = {
            "status": "skipped",
            "job_ids": [],
            "queued_sources": 0,
            "skipped_sources": len(stored),
            "reason": "no_projectable_sources",
        }

    background_jobs["memory_extraction"] = await _enqueue_bulk_memory_extraction(
        stored,
        list(created_ids),
        group_id,
    )

    responses = [
        serialization.entity_response_from_bulk_create(
            entity,
            stored=row,
            group_id=group_id,
            now=now,
            principal_id=principal_id,
            authorized_scope_key=scope_key,
        )
        for row, entity, scope_key in zip(stored, batch.entities, scope_keys, strict=True)
    ]
    return EntityBulkCreateResponse(
        entities=responses,
        created=len(responses),
        failed=0,
        background_jobs=background_jobs,
    )


async def _resolve_background_job_recovery_entities(
    runtime: Any,
    request: EntityBackgroundJobsRequeueRequest,
    ctx: AuthContext,
) -> tuple[list[Entity], bool]:
    async def named_entry(entity_id: str, entity: Entity | None) -> Entity:
        in_project = entity is not None and policy.entity_read_project_id(entity) is not None
        return await policy.require_entity_access(
            ctx,
            entity,
            required_role=ProjectRole.CONTRIBUTOR if in_project else ProjectRole.VIEWER,
            missing=HTTPException(status_code=404, detail=f"Entity not found: {entity_id}"),
        )

    async def stored(entity_id: str) -> Entity | None:
        try:
            return await runtime.entity_manager.get(entity_id)
        except KeyError:
            return None

    if request.manifest_id:
        manifest = await named_entry(request.manifest_id, await stored(request.manifest_id))
        expected_ids = manifest.metadata.get("expected_entity_ids")
        manifest_state = manifest.metadata.get("operational_projection_state")
        if (
            manifest.entity_type is not EntityType.ARTIFACT
            or manifest.metadata.get("projection_kind") != "manifest"
            or manifest_state not in {"embedding_pending", MANIFEST_STATE_COMPLETE}
            or not isinstance(expected_ids, list)
            or not expected_ids
            or any(not isinstance(entity_id, str) or not entity_id for entity_id in expected_ids)
            or request.manifest_id not in expected_ids
        ):
            raise HTTPException(
                status_code=409,
                detail="Entity is not a recoverable operational embedding manifest",
            )
        if manifest_state == MANIFEST_STATE_COMPLETE:
            coverage = await runtime.entity_manager.complete_embedding_manifest(
                manifest, complete=False
            )
            if coverage == "complete":
                return [manifest], True
            if coverage != "incomplete":
                raise HTTPException(
                    status_code=409, detail="Operational embedding manifest changed"
                )
        entities = await runtime.entity_manager.get_many(expected_ids)
        for entity in entities:
            if entity.id != manifest.id:
                await named_entry(entity.id, entity)
        return entities, False

    entities = [
        await named_entry(entity_id, await stored(entity_id))
        for entity_id in dict.fromkeys(request.entity_ids)
    ]
    return entities, False


@router.post(
    "/bulk/requeue-background-jobs",
    response_model=EntityBackgroundJobsRequeueResponse,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES))],
)
async def requeue_entity_background_jobs(
    request: EntityBackgroundJobsRequeueRequest,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> EntityBackgroundJobsRequeueResponse:
    group_id = str(org.id)
    runtime = await policy.get_entity_graph_runtime(group_id)
    requested_jobs = set(request.jobs)
    entities, manifest_already_complete = await _resolve_background_job_recovery_entities(
        runtime,
        request,
        ctx,
    )
    if manifest_already_complete:
        return EntityBackgroundJobsRequeueResponse(
            entity_ids=[entity.id for entity in entities],
            manifest_id=request.manifest_id,
            background_jobs={
                "embedding_backfill": {
                    "status": "skipped",
                    "job_ids": [],
                    "reason": "manifest_complete",
                }
            },
        )
    background_jobs: dict[str, Any] = {}
    if "embedding_backfill" in requested_jobs:
        from sibyl.jobs.queue import enqueue_entity_embedding_backfill

        completion_manifest: dict[str, Any] | None = None
        embedding_entities = entities
        pending_manifests = [
            entity
            for entity in entities
            if entity.entity_type is EntityType.ARTIFACT
            and entity.metadata.get("projection_kind") == "manifest"
            and entity.metadata.get("operational_projection_state")
            in {"embedding_pending", MANIFEST_STATE_COMPLETE}
        ]
        if pending_manifests:
            if len(pending_manifests) != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Requeue each operational embedding manifest separately",
                )
            pending_manifest = pending_manifests[0]
            expected_ids = {
                str(entity_id)
                for entity_id in pending_manifest.metadata.get("expected_entity_ids") or ()
            }
            if expected_ids != {entity.id for entity in entities}:
                raise HTTPException(
                    status_code=409,
                    detail="Operational embedding recovery requires the exact manifest inventory",
                )
            embedding_entities = [
                entity
                for entity in entities
                if entity.id != pending_manifest.id
                and entity.entity_type is not EntityType.ARTIFACT
            ]
            storage_metadata_keys = {
                "_direct_insert",
                "description",
                "entity_type",
                "source_file",
                "updated_at",
            }
            completion_manifest = pending_manifest.model_copy(
                update={
                    "metadata": {
                        key: value
                        for key, value in pending_manifest.metadata.items()
                        if key not in storage_metadata_keys
                    }
                    | {"operational_projection_state": MANIFEST_STATE_COMPLETE}
                }
            ).model_dump(mode="json")

        serialized_relationships: list[dict[str, Any]] = []
        if completion_manifest is None:
            relationship_groups = await asyncio.gather(
                *(runtime.relationship_manager.get_for_entity(entity.id) for entity in entities)
            )
            relationships = {
                relationship.id: relationship
                for group in relationship_groups
                for relationship in group
            }
            serialized_relationships = [
                relationship.model_dump(mode="json") for relationship in relationships.values()
            ]
        embedding_job_kwargs: dict[str, Any] = {
            "relationships": serialized_relationships,
        }
        if completion_manifest is not None:
            embedding_job_kwargs["completion_manifest"] = completion_manifest
        job_id = await enqueue_entity_embedding_backfill(
            [entity.model_dump(mode="json") for entity in embedding_entities],
            group_id,
            **embedding_job_kwargs,
        )
        background_jobs["embedding_backfill"] = {
            "status": "queued",
            "job_ids": [job_id],
            "queued_entities": len(embedding_entities),
            "queued_relationships": len(serialized_relationships),
        }
    if "memory_projection" in requested_jobs:
        from sibyl.jobs.queue import enqueue_memory_projection

        projection_sources = [
            entity for entity in entities if extract_projected_memory_entities(entity)
        ]
        if projection_sources:
            projection_job_id = await enqueue_memory_projection(
                [entity.model_dump(mode="json") for entity in projection_sources],
                group_id,
                created_source_ids=[entity.id for entity in projection_sources],
            )
            background_jobs["memory_projection"] = {
                "status": "queued",
                "job_ids": [projection_job_id],
                "queued_sources": len(projection_sources),
                "skipped_sources": len(entities) - len(projection_sources),
            }
        else:
            background_jobs["memory_projection"] = {
                "status": "skipped",
                "job_ids": [],
                "queued_sources": 0,
                "skipped_sources": len(entities),
            }
    if "memory_extraction" in requested_jobs:
        from sibyl.jobs.memory_extraction import enqueue_memory_extraction_batches

        extraction_enqueue = await enqueue_memory_extraction_batches(
            [entity.model_dump(mode="json") for entity in entities],
            group_id,
            created_source_ids=[entity.id for entity in entities],
        )
        background_jobs["memory_extraction"] = _memory_extraction_receipt(
            extraction_enqueue,
            [entity.id for entity in entities],
        )
    return EntityBackgroundJobsRequeueResponse(
        entity_ids=[entity.id for entity in entities],
        manifest_id=request.manifest_id,
        background_jobs=background_jobs,
    )
