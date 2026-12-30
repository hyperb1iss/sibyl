"""Canonical mutations ownership for entity routes."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from sibyl.api.decorators import handle_workflow_errors
from sibyl.api.errors import (
    entity_locked,
    revision_conflict,
    safe_error_payload,
    sanitize_error_text,
    title_taken,
    unprocessable_entity,
)
from sibyl.api.event_types import WSEvent
from sibyl.api.idempotency import (
    id_to_save_under,
    idempotency_key,
    refusals_give_the_key_back,
    release_refused_request,
    replay_idempotent_response,
    save_idempotent_response,
    serialize_idempotent_request,
)
from sibyl.api.routes import (
    entity_captures as captures,
    entity_contracts as contracts,
    entity_policy as policy,
    entity_serialization as serialization,
    memory_auth,
)
from sibyl.api.routes.task_notices import assignment_warnings
from sibyl.api.routes.tasks import address_task_note, verify_named_tasks
from sibyl.api.schemas import (
    EntityCreate,
    EntityResponse,
    EntityUpdate,
)
from sibyl.api.websocket import broadcast_event
from sibyl.auth.authorization import may_change_row, role_to_retire
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    bot_forbidden,
    get_auth_context,
    get_current_organization,
    require_org_role,
)
from sibyl.persistence.auth_runtime import (
    create_project_record,
    delete_project_record,
    log_audit_event,
    update_project_record,
)
from sibyl.persistence.content_runtime import (
    get_content_read_session_dependency,
)
from sibyl.persistence.row_owners import resolve_row_owners
from sibyl_core.auth import AuthOrganization, ProjectRole
from sibyl_core.auth.memory_policy import (
    MEMORY_OWNER_METADATA_KEYS,
    SERVER_OWNED_METADATA_KEYS,
    memory_row_names_audience,
    memory_row_only_reader,
)
from sibyl_core.errors import (
    EntityCreationError,
    RevisionConflictError,
    ValidationError,
    WriteRefusedError,
)
from sibyl_core.memory_pipeline.lifecycle import RECONCILE_PENDING_KEY, graph_metadata_recallable
from sibyl_core.memory_pipeline.source_lifecycle import TEXT_CHANGED_AT_KEY
from sibyl_core.memory_pipeline.structure import (
    STRUCTURE_METADATA_KEYS,
    MemoryStructureError,
    edited_structure,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.projection import (
    entity_scope_stamps,
    possible_passage_ids,
    reproject_entity_passages,
    restamp_entity_passages,
    should_project_passages,
)
from sibyl_core.services.bookkeeping import (
    FACTS_DUE,
    UNREQUESTED_ENTITY_FIELDS,
    requested_metadata,
)
from sibyl_core.services.graph_entity_store import entity_as_updated
from sibyl_core.services.graph_records import lesson_ids
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.graph_visibility import GraphRowReader, graph_row_only_reader
from sibyl_core.services.graph_write_authority import (
    description_is_filled_in,
    row_author,
    row_project,
    stored_description,
    text_change,
)
from sibyl_core.services.memory import apply_memory_correction
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.memory_lineage import redraw_edited_entry, redraw_shared_names
from sibyl_core.services.revised_entries import (
    catch_up_with_memory,
    has_no_text,
    is_behind,
    redraw_copy,
    share_their_words,
)
from sibyl_core.services.surreal_content import get_raw_memory
from sibyl_core.tasks.completion import completion_updates
from sibyl_core.tools.add import ChangeCheck, row_a_save_edits

log = structlog.get_logger()

router = APIRouter(
    prefix="/entities",
    tags=["entities"],
    dependencies=[Depends(require_org_role(*contracts.READ_ROLES))],
)


async def _add_with_structure(**kwargs: Any) -> Any:
    """Call the graph writer, turning a refused field or cut plan into a 422.

    The message reaches the caller intact on purpose. A writing agent that got
    its offsets wrong has to know which span was out of bounds or where the gap
    was, and a generic rejection would leave it re-guessing the whole plan.
    """
    from sibyl_core.tools.core import add

    try:
        return await add(**kwargs)
    except MemoryStructureError as exc:
        raise unprocessable_entity(
            str(exc),
            field=exc.field,
            remediation="Recompute the declared structure against the stored content.",
        ) from exc
    except ValidationError as exc:
        raise unprocessable_entity(
            exc.message,
            field=str(exc.details.get("field")),
            remediation="Send one of the values the message names.",
        ) from exc


def _resolved_update_structure(
    *,
    existing: Any,
    update: Any,
    new_content: str | None,
    base_metadata: dict[str, Any],
) -> dict[str, Any]:
    """The metadata an update leaves on the row, with the structure it declares."""
    stored_content = (getattr(existing, "content", "") or "").strip()
    content = new_content.strip() if new_content is not None else stored_content
    try:
        structure = edited_structure(
            getattr(existing, "metadata", {}) or {},
            content=content,
            content_changed=content != stored_content,
            spans=[span.model_dump(exclude_none=True) for span in update.spans]
            if update.spans is not None
            else None,
            atomic=update.atomic,
        )
    except MemoryStructureError as exc:
        raise unprocessable_entity(
            str(exc),
            field=exc.field,
            remediation="Recompute the declared structure against the updated content.",
        ) from exc
    return {**base_metadata, **structure}


async def _raise_unless_created(result: Any, entity: EntityCreate, request: Request) -> None:
    if result.success and result.id:
        return
    if result.failure in {"name_taken", "name_shared"}:
        await release_refused_request(request)
        shared = result.message if result.failure == "name_shared" else None
        raise title_taken(entity.entity_type.value, shared=shared)
    message = str(result.message or "Entity creation failed")
    if result.failure == "not_found":
        raise HTTPException(status_code=404, detail=message)
    if result.failure == "refused":
        raise HTTPException(status_code=400, detail=sanitize_error_text(message))
    # Whether the row landed is not known. A 5xx keeps the caller's copy, and
    # sending it again with the same idempotency key writes the same row.
    raise EntityCreationError(message)


async def _scope_under_a_title(
    entity: EntityCreate,
    metadata: dict[str, Any],
    scope_key: str | None,
    *,
    runtime: GraphRuntime,
    organization_id: str,
    project: str | None,
    principal_id: str | None,
    reader: GraphRowReader,
    may_change: ChangeCheck,
    from_default: bool,
) -> tuple[dict[str, Any], str | None]:
    """The metadata and scope key of a save, once the entry with its title is known.

    A save that names no scope leaves the entry the readers it has. A default,
    which nobody chose, doesn't open a private entry either. Over a shared entry
    the default stands, and add() refuses it when it leaves out any reader.
    """
    names_scope = metadata.get("memory_scope") is not None
    if names_scope and not from_default:
        return metadata, scope_key
    edited = await row_a_save_edits(
        runtime,
        organization_id=organization_id,
        title=entity.name,
        entity_type=entity.entity_type.value,
        category=entity.category,
        metadata=metadata,
        project=project,
        principal_id=principal_id,
        reader=reader,
        may_change=may_change,
    )
    if edited is None or (names_scope and graph_row_only_reader(edited) is None):
        return metadata, scope_key
    return serialization.keep_scope(metadata, edited, scope_key)


async def _write_capture_backed_entity(
    content_session: Any,
    *,
    organization_id: UUID,
    user_id: UUID | None,
    principal_id: str | None,
    entity: EntityCreate,
    content: str,
    request_metadata: dict[str, Any],
    response_metadata: dict[str, Any],
    verified_project_id: str | None,
    request: Request,
    write: Callable[..., Awaitable[Any]],
) -> Any:
    """Write the graph row, and for a capture its sidecar and its capture link.

    `sibyl remember` writes the raw memory first and names it in this body. The
    scope stamp already dropped that id with every other server-owned key, so
    the row would reach the graph naming no capture and a correction on the
    capture would never find it. The id goes back on only once the claim
    proves the capture is this caller's, in this row's audience, and not yet
    projected; ``write`` receives it in the one argument the graph writer does
    not strip, and ``response_metadata`` reports it once the row is written.
    """
    archives_capture = request_metadata.get("capture_mode") in {"quick", "remember"}
    claimed_raw_memory_id = request_metadata.get("raw_memory_id")
    binding = (
        await captures.claim_source_capture(
            content_session,
            organization_id=organization_id,
            raw_capture_id=str(claimed_raw_memory_id),
            principal_id=principal_id,
            graph_metadata=response_metadata,
            row_content=content,
            archives_capture=archives_capture,
            idempotency_key=idempotency_key(request),
        )
        if claimed_raw_memory_id
        else None
    )
    written = False
    try:
        result = await write(capture_provenance=binding.provenance if binding else None)
        await _raise_unless_created(result, entity, request)
        written = True
        if archives_capture:
            await captures.archive_raw_capture(
                content_session,
                organization_id=organization_id,
                user_id=user_id,
                entity_id=result.id,
                entity_name=entity.name,
                entity_content=content,
                entity_type=entity.entity_type.value,
                tags=list(entity.tags or []),
                metadata=serialization.sanitize_raw_capture_metadata(request_metadata),
                project_id=verified_project_id,
                capture_id=(
                    binding.sidecar_id if binding else UUID(id_to_save_under(request, "capture"))
                ),
            )
    except BaseException:
        # A claim whose row never landed folds the raw memory behind a sidecar
        # that will not exist, hiding it from the review queue, so it is given
        # back, cancellation included. Once the row is written it names this
        # capture, and the claim stays to keep that link exclusive; a retry of
        # the same request re-claims it and archives the sidecar in place.
        if binding is not None and not written:
            await captures.release_source_capture(
                content_session, organization_id=organization_id, binding=binding
            )
        raise
    if binding is not None:
        response_metadata.update(binding.provenance)
    return result


@router.post(
    "",
    response_model=EntityResponse,
    status_code=201,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES))],
)
@handle_workflow_errors("create_entity")
@serialize_idempotent_request
async def create_entity(
    request: Request,
    entity: EntityCreate,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    content_session: Any = Depends(get_content_read_session_dependency),
    sync: bool = Query(
        default=False,
        description="Wait for the discovered links, passages and vectors as well",
    ),
    protect_ownership: bool = Query(
        default=False,
        description="Every save preserves the owner and project of a stored entity. "
        "This also refuses a request without sync=true or a signed-in user",
    ),
    replay_interrupted: bool = Query(
        default=True, description="Allow re-execution when an earlier receipt is incomplete"
    ),
    scope_from_default: bool = Query(
        default=False,
        description="The named scope is a default, so an existing private entity stays private",
    ),
) -> EntityResponse:
    """Create a new entity.

    The entity and the links it names are stored when this answers. A background
    job does what follows from them (discovered links, passages, vectors) unless
    sync=true waits for it. Saving the same title again edits the writer's own
    entity, and never somebody else's: the text is replaced, and what the request
    leaves out stays as it is stored.
    """

    group_id = str(org.id)
    if entity.entity_type == EntityType.PROJECT and ctx.is_service:
        # A project's creator owns it, and a bot never owns a project.
        raise bot_forbidden()
    if protect_ownership is True and (sync is not True or ctx.user is None):
        raise HTTPException(
            status_code=422, detail="Protected writes require authenticated sync=true"
        )

    # The body as it was sent: a retry still matches it after the task has moved.
    requested = entity.model_dump(mode="json")
    entity = await address_task_note(entity, org=org, ctx=ctx)

    # Extract task-specific fields from metadata if present
    project = entity.metadata.get("project_id") if entity.metadata else None
    epic = entity.metadata.get("epic_id") if entity.metadata else None
    priority = entity.metadata.get("priority") if entity.metadata else None
    assignees = entity.metadata.get("assignees") if entity.metadata else None
    technologies = entity.metadata.get("technologies") if entity.metadata else None
    depends_on = entity.metadata.get("depends_on") if entity.metadata else None
    verified_project_id = str(project) if project else None
    if project:
        await policy.verify_entity_project_access(
            content_session,
            ctx,
            project,
            required_role=ProjectRole.CONTRIBUTOR,
            require_existing_project=True,
        )
    authorized_scope_key = await policy.authorized_graph_scope_key(
        ctx,
        entity_type=entity.entity_type,
        metadata=entity.metadata,
        verified_project_id=verified_project_id,
        surface="entities_create",
        request=request,
    )
    runtime = await policy.get_entity_graph_runtime(group_id)

    # Use description as content fallback (frontend sends description, add() needs content)
    content = entity.content or entity.description or entity.name
    description = stored_description(entity.entity_type.value, content, entity.description)
    # These are the server's to write; neither storage nor the response repeats
    # one the client sent.
    request_metadata = requested_metadata(entity.metadata)
    idempotency_payload = {
        "body": requested,
        "query": {"sync": sync},
    }

    if protect_ownership is True:
        idempotency_payload["query"]["protect_ownership"] = True
    if replay_interrupted is False:
        idempotency_payload["query"]["replay_interrupted"] = False
    if scope_from_default is True:
        idempotency_payload["query"]["scope_from_default"] = True

    if ctx.user is not None:
        replayed = await replay_idempotent_response(
            request,
            organization_id=org.id,
            principal_id=str(ctx.user.id),
            method="POST",
            path="/entities",
            payload=idempotency_payload,
            response_model=EntityResponse,
            content_session=content_session,
            replay_interrupted=replay_interrupted is not False,
        )
        if replayed is not None:
            return replayed

    # Target resolution runs only on the live path. A retry whose target was
    # deleted or whose access was revoked since the first call must still
    # return the response that first call stored, not a fresh 404.
    reader_scope = await policy.reader_scope(ctx)
    async with refusals_give_the_key_back(request):
        await policy.validate_related_to_targets_for_write(
            ctx=ctx,
            organization_id=group_id,
            entity_manager=runtime.entity_manager,
            related_to=entity.related_to,
            scope=reader_scope,
        )
        await _verify_named_work(
            # Only a task waits for others and has a parent.
            entity.metadata if entity.entity_type == EntityType.TASK else {"epic_id": epic},
            project_id=project,
            org=org,
            ctx=ctx,
            entity_manager=runtime.entity_manager,
        )

    authorized_principal_id = str(ctx.user.id) if ctx.user is not None else None
    may_change = partial(may_change_row, ctx)
    request_metadata, authorized_scope_key = await _scope_under_a_title(
        entity,
        request_metadata,
        authorized_scope_key,
        runtime=runtime,
        organization_id=group_id,
        project=verified_project_id,
        principal_id=authorized_principal_id,
        reader=reader_scope,
        may_change=may_change,
        from_default=scope_from_default is True,
    )
    merged_metadata: dict[str, Any] = {
        **serialization.scoped_graph_metadata(
            request_metadata,
            entity_type=entity.entity_type,
            principal_id=authorized_principal_id,
            authorized_scope_key=authorized_scope_key,
        ),
        "organization_id": group_id,
    }
    stored_memory_scope = merged_metadata.get("memory_scope")

    # Projects are always sync, and so is a write with probes: the answer
    # carries the rehearsal receipt.
    is_sync = entity.entity_type.value == "project" or sync or bool(entity.probes)

    result = await _write_capture_backed_entity(
        content_session,
        organization_id=org.id,
        user_id=ctx.user.id if ctx.user else None,
        principal_id=authorized_principal_id,
        entity=entity,
        content=content,
        request_metadata=request_metadata,
        response_metadata=merged_metadata,
        verified_project_id=verified_project_id,
        request=request,
        write=partial(
            _add_with_structure,
            title=entity.name,
            content=entity.content or None,
            description=entity.description or None,
            entity_type=entity.entity_type.value,
            category=entity.category,
            languages=serialization.if_sent(entity, "languages"),
            tags=serialization.if_sent(entity, "tags"),
            related_to=entity.related_to,
            metadata=merged_metadata,
            # Task-specific fields
            project=project,
            epic=epic,
            priority=priority,
            assignees=assignees,
            technologies=technologies,
            depends_on=depends_on,
            sync=is_sync,
            skip_conflicts=entity.skip_conflicts,
            generate_embeddings=not entity.defer_embeddings,
            memory_scope=str(stored_memory_scope) if stored_memory_scope is not None else None,
            scope_key=authorized_scope_key,
            scope_from_default=scope_from_default is True
            or (entity.metadata or {}).get("memory_scope") is None,
            principal_id=authorized_principal_id,
            accessible_projects=reader_scope.accessible_projects,
            allowed_memory_scope_keys=reader_scope.memory_grants,
            accessible_teams=reader_scope.accessible_teams,
            accessible_delegations=reader_scope.accessible_delegations,
            may_change=may_change,
            retrieval_keys=entity.retrieval_keys,
            spans=[span.model_dump(exclude_none=True) for span in entity.spans]
            if entity.spans is not None
            else None,
            atomic=serialization.if_sent(entity, "atomic"),
            probes=list(entity.probes) if entity.probes is not None else None,
        ),
    )

    warnings = await assignment_warnings(group_id, str(result.id), assignees)
    jobs = getattr(result, "background_jobs", None)
    result_background_jobs = jobs if isinstance(jobs, dict) else {}

    content = getattr(result, "content", None) or content
    description = getattr(result, "description", None) or description
    response_timestamp = getattr(result, "timestamp", None) or datetime.now(UTC)
    response = EntityResponse(
        id=result.id,
        revision=getattr(result, "revision", None),
        entity_type=entity.entity_type,
        name=entity.name,
        description=description,
        content=content,
        category=entity.category,
        languages=entity.languages or [],
        tags=entity.tags or [],
        metadata=merged_metadata,
        probe_rehearsal=getattr(result, "probe_rehearsal", None),
        source_file=None,
        created_at=getattr(result, "created_at", None) or response_timestamp,
        updated_at=response_timestamp,
        background_jobs=result_background_jobs,
        warnings=warnings or None,
        left_out=getattr(result, "left_out", None) or None,
    )

    # Broadcast creation event (scoped to org)
    await broadcast_event(
        WSEvent.ENTITY_CREATED,
        {"id": result.id, "entity_type": entity.entity_type.value},
        org_id=str(org.id),
    )

    if entity.entity_type == EntityType.PROJECT:
        await create_project_record(
            organization_id=org.id,
            owner_user_id=ctx.user.id,
            graph_project_id=result.id,
            name=entity.name,
            description=description,
        )
        await log_audit_event(
            action="project.create",
            user_id=ctx.user.id,
            organization_id=org.id,
            request=request,
            details={"project_id": result.id, "name": entity.name},
        )

    if ctx.user is not None:
        await save_idempotent_response(
            request,
            organization_id=org.id,
            principal_id=str(ctx.user.id),
            method="POST",
            path="/entities",
            payload=idempotency_payload,
            response=response,
            status_code=201,
            content_session=content_session,
            repeatable=replay_interrupted is not False,
        )

    return response


RAW_MEMORY_REFERENCE_PREFIX = "raw_memory:"


def _correct_hint(template: str, entity_id: str) -> str:
    """Name the real id in a hint when the error sanitizer will let it through.

    The sanitizer blanks any text naming a write verb or a path, which is also
    why these hints point at the correction command's help rather than at an
    action. An id that trips it falls back to the placeholder, so the hint
    survives either way.
    """
    specific = template.format(id=entity_id)
    return specific if sanitize_error_text(specific) == specific else template.format(id="<id>")


def _refuse_raw_memory_reference(entity_id: str) -> None:
    """Refuse a raw memory reference on a graph route with a 4xx that says where to go.

    Raw memories live in the content store and change only through the
    correction lifecycle. Sent here they used to fall through to a 500, which
    the CLI took for an outage and buffered for replay forever.
    """
    candidate = entity_id.strip()
    if candidate.lower().startswith(RAW_MEMORY_REFERENCE_PREFIX):
        raw_id = candidate[len(RAW_MEMORY_REFERENCE_PREFIX) :]
        raise unprocessable_entity(
            f"{entity_id} is a raw memory, not a graph entity",
            field="entity_id",
            remediation=_correct_hint(
                "Raw memories change through corrections, which keep a reason and a "
                "receipt. Run 'sibyl correct {id} --help' for the actions.",
                raw_id,
            ),
        )


def _entity_not_found(entity_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail=safe_error_payload(
            error="not_found",
            message=f"Entity not found: {entity_id}",
            remediation=_correct_hint(
                "If {id} is a raw memory ID, change it with 'sibyl correct {id}', "
                "not the entity routes.",
                entity_id,
            ),
        ),
    )


async def _stored_entity(entity_manager: Any, entity_id: str) -> Any | None:
    """The entity with this ID, or None. EntityManager.get raises for an unknown one."""
    try:
        return await entity_manager.get(entity_id)
    except KeyError:
        return None


async def _verify_named_work(
    metadata: Mapping[str, Any],
    *,
    project_id: str | None,
    org: AuthOrganization,
    ctx: AuthContext,
    entity_manager: Any,
) -> None:
    """Hold the tasks and the epic that a task's metadata names to the rules of the tasks routes.

    What isn't text names nothing, and is refused for that when the row is built.
    """
    waits_for, parent_id = metadata.get("depends_on"), metadata.get("parent_task_id")
    names = waits_for if isinstance(waits_for, list | tuple) else ()
    await verify_named_tasks(
        [name for name in names if isinstance(name, str)],
        parent_id if isinstance(parent_id, str) else None,
        org,
        ctx,
    )
    if (epic_id := metadata.get("epic_id")) and isinstance(epic_id, str):
        await policy.verify_epic(ctx, entity_manager, epic_id, project_id)


def _patchable_metadata(existing: Any, patch: dict[str, Any]) -> dict[str, Any]:
    """The part of a patch that this row lets its caller set.

    Only the routes that check a task put a note on it, and a note that is on
    one goes where the task goes.
    """
    if existing.entity_type != EntityType.NOTE:
        return patch
    fixed = {"task_id"}
    if (existing.metadata or {}).get("task_id"):
        fixed.add("project_id")
    return {key: value for key, value in patch.items() if key not in fixed}


async def _authorize_move(
    content_session: Any, ctx: AuthContext, existing: Any, metadata: dict[str, Any]
) -> dict[str, Any]:
    """The project fields a patch leaves on a row, once its caller may write there.

    Naming another project moves the row, so the destination takes what the
    current project already took: contributor there, inside the key's projects.
    Taking a row out of every project is an administrator's job, unless only
    the caller could read it there.
    A project memory is read through its scope key, which moves with it. Left
    behind, one project would edit the row and another would read it.
    """
    if "project_id" not in metadata:
        return {}
    destination = str(metadata["project_id"] or "") or None
    if destination == row_project(existing):
        return {}
    await policy.verify_entity_project_access(
        content_session,
        ctx,
        destination,
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
        only_reader=None if destination else graph_row_only_reader(existing),
    )
    moved: dict[str, Any] = {"project_id": destination}
    outside = {**(existing.metadata or {}), **moved}
    if not memory_row_names_audience(outside):
        # Outside every project it has one reader. When that is a program or
        # somebody who isn't here any more, whoever moves it has to be the one.
        reader = memory_row_only_reader(outside, row_author_id=existing.created_by)
        if reader not in (await resolve_row_owners(str(ctx.organization_id))).members:
            reader = str(ctx.user.id)
            moved |= {"memory_scope": "private", "principal_id": reader}
        if reader == str(ctx.user.id):
            await policy.authorized_graph_scope_key(
                ctx,
                entity_type=existing.entity_type,
                metadata={"memory_scope": "private"},
                verified_project_id=None,
                surface="entities_move",
            )
    if destination and (existing.metadata or {}).get("memory_scope") == "project":
        moved["scope_key"] = await policy.authorized_graph_scope_key(
            ctx,
            entity_type=existing.entity_type,
            metadata={"memory_scope": "project"},
            verified_project_id=destination,
            surface="entities_move",
        )
    return moved


_KEPT_FROM_PATCHES = (
    SERVER_OWNED_METADATA_KEYS | STRUCTURE_METADATA_KEYS | UNREQUESTED_ENTITY_FIELDS
)


def _patched_metadata(
    existing: Any,
    patch: dict[str, Any],
    *,
    moved: dict[str, Any],
    actor_id: str | None,
) -> dict[str, Any]:
    """Merge a patch into a row's metadata, keeping what only the server writes.

    Reassigning the stored owner channels would hand the row to a different
    principal or project. Capture provenance is kept for the same reason,
    because the correction write-through retires rows by querying it, so a
    patch that could rewrite it could nominate this row to be retired later by
    a correction on an unrelated capture. The structure keys go the same way,
    so a forwarded body cannot plant a plan the server never validated.
    """
    stored = getattr(existing, "metadata", {}) or {}
    merged = {
        **stored,
        **{key: value for key, value in patch.items() if key not in _KEPT_FROM_PATCHES},
        **moved,
    }
    if existing.entity_type == EntityType.TASK and "status" in patch:
        # The caller read the row under its lock, so its status decides the
        # completion record the way the complete transition does: stamped into
        # done, kept on done, cleared on reopen.
        merged.update(
            completion_updates(
                stored.get("status") or getattr(existing, "status", None),
                patch.get("status"),
                actor_id=actor_id,
            )
        )
    return merged


def _changed_keys(existing: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    """The part of a row's new metadata that an edit has to write.

    A key sent back as it was read would undo a change made since, such as
    a note's move with its task. Compared as JSON, where 1 is not true.
    """
    stored = existing.metadata or {}
    as_json = partial(json.dumps, sort_keys=True, default=str)
    return {
        key: value
        for key, value in metadata.items()
        if key not in stored or as_json(stored[key]) != as_json(value)
    }


def _audience(row: Entity) -> tuple[Any, ...]:
    """Who a row is by, and what decides who reads it."""
    metadata = row.metadata or {}
    owner = {key: metadata.get(key) for key in MEMORY_OWNER_METADATA_KEYS}
    task_id = metadata.get("task_id") if row.entity_type == EntityType.NOTE else None
    return row.created_by, row_author(row), row_project(row), owner, task_id


async def _require_edit_access(
    existing: Entity,
    updates: dict[str, Any],
    *,
    moved: dict[str, Any],
    entity_manager: Any,
    org: AuthOrganization,
    ctx: AuthContext,
) -> Entity:
    """The row that an edit leaves, unless its caller may not bring that about.

    An edit never changes who a row is by or who reads it, except by the move
    it was admitted to. One that takes a row out of recall does what a
    correction does, and takes the same: being its author, or what a delete
    takes. A task is filed only under an epic that the tasks route would take.
    """
    edited = entity_as_updated(existing, updates)
    if _audience(edited) != _audience(entity_as_updated(existing, {"metadata": moved})):
        raise HTTPException(
            status_code=403, detail="An edit can't change whose entry this is or who can read it"
        )
    if not graph_metadata_recallable(edited.metadata):
        await policy.require_entity_access(
            ctx,
            existing,
            required_role=role_to_retire(ctx, existing),
            missing=_entity_not_found(existing.id),
        )
    if existing.entity_type == EntityType.TASK:
        stored = existing.metadata or {}
        named = {
            key: value
            for key in ("epic_id", "parent_task_id", "depends_on")
            if (value := edited.metadata.get(key)) != stored.get(key)
        }
        await _verify_named_work(
            named,
            project_id=row_project(edited),
            org=org,
            ctx=ctx,
            entity_manager=entity_manager,
        )
    return edited


_WHO_MAY_CORRECT = {
    MemoryScope.PRIVATE: "Its author",
    MemoryScope.PROJECT: "Its author or a maintainer of its project",
    MemoryScope.TEAM: "A member of its team",
}
_STOPPED_HALFWAY = (
    "The memory has the new text, but its entry could not be written, so search leaves the entry "
    "out for now. Send the same edit again."
)


def _words(row: Entity) -> tuple[str, str]:
    """The title and the text of a row. One without a title is read under its ID."""
    return "" if row.name == row.id else row.name.strip(), (row.content or "").strip()


async def _revise_memory(
    existing: Entity,
    edited: Entity,
    *,
    ctx: AuthContext,
    request: Request,
    runtime: Any,
    group_id: str,
    notes: list[str],
) -> list[str] | None:
    """Give the memory of an edited entry the new title and text.

    The memory is written first and hands both on to the entry. Until it has,
    recall leaves the entry out, so nobody gets the words that were there.
    Returns None then, and also for a memory that was corrected since the entry
    was read. Else it returns what to tell about a memory that keeps its words.
    ``notes`` gets what `sibyl correct` says about copies that stay hidden.

    Raises:
        RevisionConflictError: If the memory changes while this looks at it.
    """
    memory_id = str((existing.metadata or {}).get("raw_memory_id") or "")
    # A copy that was promoted or shared names the memory, and is no entry of it.
    if not memory_id or existing.derivation_required or _words(edited) == _words(existing):
        return []
    memory = await get_raw_memory(organization_id=group_id, memory_id=memory_id)
    if memory is None:
        return []
    if is_behind(existing, memory):
        return None
    title, text = _words(edited)
    # A text that the edit leaves alone may be missing, and read as something else.
    if text == _words(existing)[1] != memory.raw_content.strip() and await has_no_text(
        runtime, existing
    ):
        text = ""
    if not (title and text):
        why = "a memory can't be without either"
    # Asked of the row before and after the edit, because one that moves the
    # entry as well has words for the new project, and not for the old one.
    elif not all(share_their_words(row, memory, editor=ctx.user_id) for row in (existing, edited)):
        why = "it has another author or other readers than this entry"
    else:
        result = await apply_memory_correction(
            organization_id=memory.organization_id,
            source_id=memory.id,
            principal_id=ctx.user_id,
            action="revise",
            reason="The entry of the memory was edited.",
            revised_content=edited.content,
            expected_revision=memory.observed_revision,
            entry_edit=(existing, edited),
            accessible_projects=await memory_auth.list_accessible_project_graph_ids(ctx),
            writable_projects=await memory_auth.writable_projects_for_memory(ctx=ctx),
            maintained_projects=await memory_auth.maintained_projects_for_memory(ctx=ctx),
            accessible_teams=await memory_auth.list_accessible_team_scope_keys(ctx),
            allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        )
        if result.applied:
            await memory_auth.log_memory_audit(
                action=result.preview.audit_action,
                ctx=ctx,
                request=request,
                memory_scope=memory.memory_scope.value,
                scope_key=memory.scope_key,
                project_id=memory.project_id,
                source_surface="entity_edit",
                source_ids=result.preview.affected_source_ids,
                derived_ids=result.preview.affected_derived_ids,
                policy_allowed=True,
                policy_reason=None,
            )
            if note := result.left_behind.note(memory, as_command=True):
                notes.append(f"{note}.")
            now = await _stored_entity(runtime.entity_manager, existing.id)
            if now is not None and result.updated_memory and is_behind(now, result.updated_memory):
                raise HTTPException(
                    status_code=503, detail=" ".join([_STOPPED_HALFWAY, *dict.fromkeys(notes)])
                )
            return None
        why = "you may not correct it"
    who = _WHO_MAY_CORRECT.get(memory.memory_scope, "Nobody")
    return [
        f"The memory that this entry was made from, raw_memory:{memory.id}, keeps its title and "
        f"text, because {why}. {who} can change it with a correction."
    ]


# How often an edit is decided when somebody else keeps changing its row, and
# how long it waits for a save that is at work on it, which takes some 40 ms.
_LOOKS = 5
_PAUSE_SECONDS = 0.05


async def _was_just_changed(runtime: Any, group_id: str, stored: Entity, memory_id: str) -> bool:
    """Whether a correction or a save closed an entry only until it is done with it.

    The row was read right before that reached it, or a save is at work on it.
    """
    await catch_up_with_memory(group_id, memory_id, [stored.id])
    now = await _stored_entity(runtime.entity_manager, stored.id)
    if now is not None and now.metadata.get(RECONCILE_PENDING_KEY):
        await asyncio.sleep(_PAUSE_SECONDS)
        return True
    return now is not None and now.revision != stored.revision


@router.patch(
    "/{entity_id}",
    response_model=EntityResponse,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES))],
)
async def update_entity(
    entity_id: str,
    update: EntityUpdate,
    request: Request,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    content_session: Any = Depends(get_content_read_session_dependency),
) -> EntityResponse:
    """Update an existing entity."""
    from sibyl.locks import LockAcquisitionError, entity_lock

    _refuse_raw_memory_reference(entity_id)
    notes: list[str] = []
    try:
        # Held over every look, so that one edit is finished before the next
        # begins. Two that took turns would each revise the other's words.
        async with entity_lock(str(org.id), entity_id, blocking=True) as lock_token:
            for look in range(_LOOKS if lock_token else 0):
                answer = await _update_entity(
                    entity_id,
                    update,
                    request,
                    org,
                    ctx,
                    content_session,
                    notes,
                    last_look=look == _LOOKS - 1,
                )
                if answer is not None:
                    return answer
    except (HTTPException, WriteRefusedError):
        raise
    except LockAcquisitionError as e:
        raise entity_locked() from e
    except Exception as e:
        raise _update_failed(entity_id, e) from e
    raise entity_locked()


def _update_failed(entity_id: str, error: Exception) -> HTTPException:
    log.error("update_entity_failed", entity_id=entity_id, error=str(error), exc_info=error)
    return HTTPException(status_code=500, detail="Failed to update entity. Please try again.")


async def _draw_again(
    runtime: Any, existing: Entity, updated: Entity, update: EntityUpdate, *, group_id: str
) -> None:
    """Bring what was drawn from an entry up to date with an edit that is stored."""
    if updated.derivation_required and (
        FACTS_DUE in updated.metadata or not graph_metadata_recallable(updated.metadata)
    ):
        # A shared copy has other words or readers, so all that was drawn
        # from it is closed. The minute job draws what isn't drawn here.
        await redraw_copy(runtime, updated)
        return
    await enqueue_owed_embedding(updated, group_id)
    if existing.metadata.get(TEXT_CHANGED_AT_KEY) != updated.metadata.get(TEXT_CHANGED_AT_KEY):
        await redraw_edited_entry(runtime, updated)
    # A copy that the minute job looks after was left to it above, if it changed.
    looked_after = updated.metadata.get("reflection_identity") is not None
    if (
        update.content is not None
        or update.spans is not None
        or update.atomic is not None
        or (update.name is not None and not looked_after and should_project_passages(updated))
    ):
        # A rewritten body invalidates every span cut from the old one, a new
        # title stands on each span there is, and a re-declared plan changes where
        # the seams belong. What the request names counts, and not what differs, so
        # sending it again finishes a re-cut that failed. The stored spans keep serving the
        # previous revision until they are replaced, so the re-cut happens on
        # the request path: the only other caller of the reprojection is an arq
        # job nothing enqueues, which is why this rule was inert before.
        passage_result = await reproject_entity_passages(
            entity_manager=runtime.entity_manager,
            relationship_manager=runtime.relationship_manager,
            source=updated,
            group_id=group_id,
            created_source_id=updated.id,
        )
        if passage_result.errors:
            # The update landed, but stale spans of the previous body
            # are still being served, so reporting a clean update would
            # be reporting a re-cut that did not happen.
            log.error(
                "update_entity_passage_reprojection_failed",
                entity_id=updated.id,
                errors=passage_result.errors,
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    "Entity updated, but its passages were not fully re-cut "
                    "and stale spans still serve the previous revision: "
                    f"{'; '.join(passage_result.errors)}"
                ),
            )
    elif entity_scope_stamps(existing) != entity_scope_stamps(updated):
        # The body did not change, so the cut is still valid, but the
        # audience did: spans inherit their reader checks from these
        # stamps, and a stale copy keeps serving a tightened memory's
        # text through search until it is refreshed. The managers
        # enable the failed-write recovery path: this trigger diffs
        # pre/post stamps, so once the parent carries the new stamps a
        # partial restamp would never re-fire.
        await restamp_entity_passages(
            entity_manager=runtime.entity_manager,
            source=updated,
            created_source_id=updated.id,
            relationship_manager=runtime.relationship_manager,
            group_id=group_id,
        )


async def _update_entity(
    entity_id: str,
    update: EntityUpdate,
    request: Request,
    org: AuthOrganization,
    ctx: AuthContext,
    content_session: Any,
    notes: list[str],
    *,
    last_look: bool,
) -> EntityResponse | None:
    """Decide about an edit and store it, unless the row changed in between.

    If it did, there is no answer. Who may edit the row, and what the answer
    may show, has to be decided again then, in another look.

    An entry that was made from a memory gets a new title and text through that.
    There is no answer yet then either: the rest of the edit goes onto the row
    as it is after that. ``notes`` keeps what to tell about the memory till then.
    """
    group_id = str(org.id)

    try:
        with suppress(RevisionConflictError):
            runtime = await policy.get_entity_graph_runtime(group_id)

            stored = await _stored_entity(runtime.entity_manager, entity_id)
            memory_id = str((getattr(stored, "metadata", None) or {}).get("raw_memory_id") or "")
            # An edit that stopped halfway left the entry behind its memory, and it
            # is closed to everybody until it has caught up. So this comes before
            # the question who may edit it. It writes what the memory says and
            # nothing of the request, and the next look answers as for any entry.
            if memory_id and await catch_up_with_memory(group_id, memory_id, [entity_id]):
                return None
            try:
                existing = await policy.require_entity_access(
                    ctx,
                    stored,
                    required_role=ProjectRole.CONTRIBUTOR,
                    missing=_entity_not_found(entity_id),
                )
            except HTTPException:
                # The last refusal stands as it is, like that of any other entry.
                if (
                    last_look
                    or not memory_id
                    or not await _was_just_changed(runtime, group_id, stored, memory_id)
                ):
                    raise
                return None

            # Build update dict with only provided fields
            update_data: dict[str, Any] = {"updated_at": datetime.now(UTC)}
            for field in ("name", "description", "category", "languages", "tags"):
                if (value := getattr(update, field)) is not None:
                    update_data[field] = value
            if update.content is not None:
                # Stripped, because the graph writer strips on create and the
                # declared span offsets are validated against the stripped body.
                # Storing the padded string would put the plan one place at
                # validation and another at projection, so an accepted plan would
                # be quietly abandoned for the mechanical cutter.
                update_data["content"] = update.content.strip()
                if update.description is None and description_is_filled_in(existing):
                    update_data["description"] = stored_description(
                        existing.entity_type.value, update.content
                    )
            moved: dict[str, Any] = {}
            if update.metadata is not None:
                patch = _patchable_metadata(existing, update.metadata)
                moved = await _authorize_move(content_session, ctx, existing, patch)
                update_data["metadata"] = _patched_metadata(
                    existing,
                    patch,
                    moved=moved,
                    actor_id=str(ctx.user.id) if ctx.user is not None else None,
                )

            structure_metadata_changed = (
                update.spans is not None or update.atomic is not None or update.content is not None
            )
            if structure_metadata_changed:
                update_data["metadata"] = _resolved_update_structure(
                    existing=existing,
                    update=update,
                    new_content=update.content,
                    base_metadata=update_data.get(
                        "metadata", dict(getattr(existing, "metadata", {}) or {})
                    ),
                )

            if "metadata" in update_data:
                update_data["metadata"] = _changed_keys(existing, update_data["metadata"])
            if changed := text_change(existing, update_data):
                update_data["metadata"] = {**update_data.get("metadata", {}), **changed}
            if ctx.user is not None:
                update_data["modified_by"] = str(ctx.user.id)
            edited = await _require_edit_access(
                existing,
                update_data,
                moved=moved,
                entity_manager=runtime.entity_manager,
                org=org,
                ctx=ctx,
            )

            memory_warnings = await _revise_memory(
                existing,
                edited,
                ctx=ctx,
                request=request,
                runtime=runtime,
                group_id=group_id,
                notes=notes,
            )
            if memory_warnings is None:
                return None

            # Perform update
            updated = await runtime.entity_manager.update(
                entity_id, update_data, expected_row=existing
            )
            if not updated:
                raise HTTPException(status_code=500, detail="Update failed")
            await _draw_again(runtime, existing, updated, update, group_id=group_id)

            response = EntityResponse(
                id=updated.id,
                entity_type=updated.entity_type,
                name=updated.name,
                description=updated.description or "",
                content=(updated.content or "")[:50000],
                category=getattr(updated, "category", None) or updated.metadata.get("category"),
                languages=getattr(updated, "languages", None)
                or updated.metadata.get("languages", [])
                or [],
                tags=getattr(updated, "tags", None) or updated.metadata.get("tags", []) or [],
                metadata=getattr(updated, "metadata", {}) or {},
                source_file=getattr(updated, "source_file", None),
                created_at=getattr(updated, "created_at", None),
                updated_at=getattr(updated, "updated_at", None),
                warnings=[
                    *await assignment_warnings(
                        group_id, updated, update_data.get("metadata", {}).get("assignees")
                    ),
                    *dict.fromkeys(notes),
                    *memory_warnings,
                ]
                or None,
            )

            # Broadcast update event (scoped to org)
            await broadcast_event(
                WSEvent.ENTITY_UPDATED,
                {"id": response.id, "entity_type": response.entity_type.value},
                org_id=str(org.id),
            )

            if existing.entity_type == EntityType.PROJECT:
                await update_project_record(
                    organization_id=org.id,
                    graph_project_id=existing.id,
                    name=response.name,
                    description=response.description,
                )
                await log_audit_event(
                    action="project.update",
                    user_id=ctx.user.id,
                    organization_id=org.id,
                    request=request,
                    details={"project_id": existing.id, "name": response.name},
                )

            return response

    except (HTTPException, WriteRefusedError):
        raise
    except Exception as e:
        raise _update_failed(entity_id, e) from e
    return None


# A note is shown on its task or epic and has no page of its own.
_TYPES_WITH_NOTES = frozenset({EntityType.TASK, EntityType.EPIC})

# Rows that never count as someone's work linking to an entity: the project
# itself and what the server derives from memories.
_UNSHARING_TYPES = frozenset({EntityType.PROJECT, "topic", "passage"})
_DERIVED_CATEGORIES = frozenset(
    {"memory_projection", "passage_projection", "memory_fact_projection"}
)


def _entity_author(entity: Any) -> str | None:
    author = (getattr(entity, "metadata", None) or {}).get("principal_id") or getattr(
        entity, "created_by", None
    )
    return str(author) if author else None


def _migration_origin(entity: Any) -> object:
    """Which migration wrote the row: tool, source org and project, and target project.

    A row without a recorded source project (written before it was recorded)
    belongs to no migration here, so it always counts as someone's work.
    """
    metadata = getattr(entity, "metadata", None) or {}
    migration = metadata.get("migration")
    if not isinstance(migration, dict) or not migration.get("origin_project"):
        return None
    return (
        migration.get("tool"),
        migration.get("origin_org"),
        migration.get("origin_project"),
        metadata.get("project_id"),
    )


def _entity_category(entity: Any) -> object:
    category = getattr(entity, "category", None)
    if category:
        return category
    return (getattr(entity, "metadata", None) or {}).get("category")


async def _shared_reason(runtime: Any, existing: Any) -> str | None:
    """Why deleting this row would strand work outside its migration, if it would.

    Only rows that link *to* this one depend on it: deleting a row removes its
    own outgoing links with it and harms nothing they point at. Rows the same
    author migrated from the same source are this row's own migration; the
    undo walks them itself and keeps what they need.
    """
    relationships = await runtime.relationship_manager.get_for_entity(
        existing.id, direction="incoming"
    )
    linking_ids = {rel.source_id for rel in relationships} - {existing.id}
    if not linking_ids:
        return None
    author = _entity_author(existing)
    origin = _migration_origin(existing)
    for row in await runtime.entity_manager.get_many(sorted(linking_ids)):
        if row.entity_type in _UNSHARING_TYPES or _entity_category(row) in _DERIVED_CATEGORIES:
            continue
        if (
            origin is not None
            and _entity_author(row) == author
            and _migration_origin(row) == origin
        ):
            continue
        return "a row outside its migration links to it"
    return None


async def _require_delete_access(
    entity_id: str, existing: Any | None, *, ctx: AuthContext, project_id: str | None = None
) -> Any:
    # A project maintainer role does not extend over a co-member's private
    # memory, so deletion clears the same gate a read does.
    return await policy.require_entity_access(
        ctx,
        existing,
        required_role=ProjectRole.MAINTAINER,
        missing=_entity_not_found(entity_id),
        project_id=project_id,
    )


async def _deletable_notes(runtime: Any, existing: Any, *, ctx: AuthContext) -> list[Any]:
    """The notes on a task that go with it: all but those the caller may not delete.

    A note that names no project of its own is held to the project of its task.
    """
    if existing.entity_type not in _TYPES_WITH_NOTES:
        return []
    notes = await runtime.entity_manager.get_notes_for_task(existing.id)
    return await _deletable_with(existing, notes, ctx=ctx)


async def _deletable_lessons(runtime: Any, existing: Any, *, ctx: AuthContext) -> list[str]:
    """The ids of what a finished task taught that the caller may delete."""
    if existing.entity_type != EntityType.TASK:
        return []
    lessons = await runtime.entity_manager.get_many(lesson_ids(existing.id))
    return [lesson.id for lesson in await _deletable_with(existing, lessons, ctx=ctx)]


async def _deletable_with(task: Any, parts: Sequence[Any], *, ctx: AuthContext) -> list[Any]:
    project_id = policy.entity_read_project_id(task)
    deletable: list[Any] = []
    for part in parts:
        try:
            await _require_delete_access(part.id, part, ctx=ctx, project_id=project_id)
        except HTTPException as exc:
            log.info(
                "entity_delete_kept_part",
                entity_id=task.id,
                part_id=part.id,
                status_code=exc.status_code,
            )
            continue
        deletable.append(part)
    return deletable


def _passages_of(note: Any) -> list[str]:
    return possible_passage_ids(note.id) if should_project_passages(note) else []


async def _delete_what_came_late(
    runtime: Any, existing: Any, notes: Sequence[Any], *, ctx: AuthContext
) -> set[str]:
    """Delete what was stored for an entry between the look at its parts and its delete.

    A note can join its task until the task is gone, a passage its note until the
    note is, and a job can store a lesson until its task is gone. None of them can
    from then on. The entry is deleted by now, so a failure here is only logged.
    """
    deleted: set[str] = set()
    try:
        late = await _deletable_notes(runtime, existing, ctx=ctx)
        lessons = await _deletable_lessons(runtime, existing, ctx=ctx)
        if orphans := [passage_id for note in notes for passage_id in _passages_of(note)]:
            await runtime.entity_manager.delete_many(orphans)
        if late or lessons:
            # Once the task is saved again, under the same ID, they belong to that
            # one. No row is at revision 0, so this deletes while there is none.
            with suppress(RevisionConflictError):
                deleted = set(
                    await runtime.entity_manager.delete_many(
                        [existing.id, *(i for n in late for i in (n.id, *_passages_of(n)))],
                        at_revision=(existing.id, 0),
                        made_from=existing.id,
                        lessons=lessons,
                    )
                )
    except Exception as exc:
        log.warning(
            "entity_delete_late_parts_failed",
            entity_id=existing.id,
            error_type=type(exc).__name__,
        )
    return deleted


async def _check_delete(
    runtime: Any, existing: Any, *, expected_revision: int | None, if_unshared: bool
) -> None:
    """Raise unless the row may go under the conditions that a permitted caller named."""
    # Only a caller allowed to delete the row learns its revision.
    current_revision = getattr(existing, "revision", None)
    if expected_revision is not None and current_revision != expected_revision:
        raise revision_conflict(
            RevisionConflictError(existing.id, expected_revision, int(current_revision or 0))
        )
    if if_unshared and (reason := await _shared_reason(runtime, existing)):
        raise HTTPException(
            status_code=409,
            detail=safe_error_payload(error="entity_shared", message=f"Not removed: {reason}."),
        )


@router.get(
    "/{entity_id}/deletable",
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES))],
)
async def check_entity_deletable(
    entity_id: str,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    expected_revision: int = Query(ge=1, description="The revision the delete would name."),
) -> dict[str, Any]:
    """Whether a guarded, unshared delete at this revision would go through, without deleting.

    Runs the checks `DELETE ?expected_revision=N&if_unshared=true` runs, so a
    dry run can report what an undo would keep. Access failures answer as they
    would for the delete; a revision or sharing refusal answers 200 with its
    reason. `notes` counts the notes on a task or an epic that a delete takes.
    """
    _refuse_raw_memory_reference(entity_id)
    runtime = await policy.get_entity_graph_runtime(str(org.id))
    existing = await _require_delete_access(
        entity_id, await _stored_entity(runtime.entity_manager, entity_id), ctx=ctx
    )
    try:
        await _check_delete(
            runtime, existing, expected_revision=expected_revision, if_unshared=True
        )
        answer: dict[str, Any] = {"deletable": True}
    except HTTPException as exc:
        if exc.status_code != 409 or not isinstance(exc.detail, dict):
            raise
        answer = {
            "deletable": False,
            "error": exc.detail.get("error"),
            "reason": exc.detail.get("message"),
        }
    notes = await _deletable_notes(runtime, existing, ctx=ctx)
    return {**answer, "notes": len(notes)}


@router.delete(
    "/{entity_id}",
    status_code=204,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES))],
)
async def delete_entity(
    entity_id: str,
    request: Request,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    expected_revision: int | None = Query(
        default=None,
        ge=1,
        description="Delete only while the entity is still at this revision.",
    ),
    if_unshared: bool = Query(
        default=False,
        description=(
            "Delete only while no row outside the entity's own migration links to it. "
            "Derived rows and the project itself do not count."
        ),
    ),
) -> None:
    """Delete an entity with what was made from it, such as the notes on a task."""
    from sibyl.locks import LockAcquisitionError, entity_lock

    _refuse_raw_memory_reference(entity_id)
    group_id = str(org.id)

    try:
        # Acquire distributed lock to prevent concurrent modifications
        async with entity_lock(group_id, entity_id, blocking=True) as lock_token:
            if not lock_token:
                raise entity_locked()

            runtime = await policy.get_entity_graph_runtime(group_id)

            existing = await _require_delete_access(
                entity_id, await _stored_entity(runtime.entity_manager, entity_id), ctx=ctx
            )
            # A direct call (not through FastAPI) passes the Query markers themselves.
            at_revision = expected_revision if type(expected_revision) is int else None
            await _check_delete(
                runtime,
                existing,
                expected_revision=at_revision,
                if_unshared=if_unshared is True,
            )

            notes = await _deletable_notes(runtime, existing, ctx=ctx)
            lessons = await _deletable_lessons(runtime, existing, ctx=ctx)
            # A passage without its memory would go on answering searches with the
            # deleted text, and a memory without its passages can't be found by
            # what they say. So all of them go in one commit, or none does. A task
            # can have hundreds of notes, and few are long enough for passages.
            doomed = [entity_id, *possible_passage_ids(entity_id)]
            for note in notes:
                doomed += [note.id, *_passages_of(note)]
            try:
                # What was saved since this request read the entry isn't what it
                # was asked to delete.
                deleted = await runtime.entity_manager.delete_many(
                    doomed,
                    at_revision=(entity_id, at_revision or existing.revision),
                    made_from=entity_id,
                    lessons=lessons,
                )
            except RevisionConflictError as exc:
                raise revision_conflict(exc) from exc
            if entity_id not in deleted:
                raise HTTPException(status_code=500, detail="Delete failed")

            deleted |= await _delete_what_came_late(runtime, existing, notes, ctx=ctx)

            if existing.entity_type == EntityType.PROJECT:
                await delete_project_record(
                    organization_id=org.id,
                    graph_project_id=existing.id,
                )
                # Audited after the record is gone, not before: an audit written
                # ahead of the work claims a deletion that a later failure on
                # this route never performed.
                await log_audit_event(
                    action="project.delete",
                    user_id=ctx.user.id,
                    organization_id=org.id,
                    request=request,
                    details={"project_id": existing.id, "name": existing.name},
                )

            # Broadcast deletion event (scoped to org)
            await broadcast_event(
                WSEvent.ENTITY_DELETED,
                {"id": entity_id, "entity_type": existing.entity_type.value},
                org_id=str(org.id),
            )
            # Last, because the deletion is complete without it.
            left = [entity_id, *(each for each in lesson_ids(entity_id) if each in deleted)]
            await redraw_shared_names(runtime.client, group_id, left)

    except LockAcquisitionError as e:
        raise entity_locked() from e
    except HTTPException:
        raise
    except Exception as e:
        log.exception("delete_entity_failed", entity_id=entity_id, error=str(e))
        raise HTTPException(
            status_code=500, detail="Failed to delete entity. Please try again."
        ) from e
