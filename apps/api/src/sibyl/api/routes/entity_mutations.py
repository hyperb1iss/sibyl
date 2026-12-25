"""Canonical mutations ownership for entity routes."""

import json
from collections.abc import Awaitable, Callable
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
    idempotency_key,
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
)
from sibyl.api.routes.task_notices import assignment_warnings, row_in_flight
from sibyl.api.routes.tasks import address_task_note
from sibyl.api.schemas import (
    EntityCreate,
    EntityResponse,
    EntityUpdate,
)
from sibyl.api.stored_text import readable_body
from sibyl.api.websocket import broadcast_event
from sibyl.auth.authorization import may_change_row, verify_entity_project_access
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
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.memory_pipeline.structure import STRUCTURE_METADATA_KEYS
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.projection import (
    entity_scope_stamps,
    possible_passage_ids,
    reproject_entity_passages,
    restamp_entity_passages,
    retire_entity_passages,
    should_project_passages,
)
from sibyl_core.services.bookkeeping import UNREQUESTED_ENTITY_FIELDS, requested_metadata
from sibyl_core.services.graph_entity_store import entity_as_updated
from sibyl_core.services.graph_visibility import graph_row_only_reader
from sibyl_core.services.graph_write_authority import row_author, row_project
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.tasks.completion import completion_updates
from sibyl_core.tools.add import ChangeCheck, row_a_save_edits, stored_description
from sibyl_core.tools.helpers import ScopeGuard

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
    from sibyl_core.memory_pipeline.structure import MemoryStructureError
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
    """Return the complete metadata an update leaves on the row.

    Complete rather than a patch: dropping a stored plan means the key must be
    absent from what gets written, and spreading a partial dict over the stored
    metadata can add keys but never remove them.

    Offsets belong to the text they were computed over, so a rewritten body
    invalidates a stored plan outright: without fresh spans the plan is dropped
    and the body goes back to the mechanical cutter. Refusing the update instead
    would make a plain content edit impossible for any memory that was ever
    spanned, and keeping the stale plan would cut the new body on the old seams.

    The atomic claim is about the memory rather than about offsets, so it
    survives a content change untouched unless the caller restates it. It is
    re-validated against whatever body ends up stored, since a rewrite can push
    a previously-atomic memory past the ceiling one passage row can hold.
    """
    from sibyl_core.memory_pipeline.spans import (
        AGENT_ATOMIC_METADATA_KEY,
        AGENT_SPANS_METADATA_KEY,
        MemoryStructureError,
        agent_atomic_from_metadata,
    )
    from sibyl_core.memory_pipeline.structure import (
        PROBE_LAST_REPLAY_METADATA_KEY,
        PROBE_REHEARSAL_METADATA_KEY,
        build_memory_structure,
        structure_metadata,
    )

    existing_metadata = getattr(existing, "metadata", {}) or {}
    stored_content = (getattr(existing, "content", "") or "").strip()
    content = new_content.strip() if new_content is not None else stored_content
    content_changed = new_content is not None and content != stored_content

    spans: list[dict[str, Any]] | None
    if update.spans is not None:
        # A fresh plan is the most specific instruction in the request, so it
        # withdraws a stored atomic claim rather than colliding with it.
        spans = [span.model_dump(exclude_none=True) for span in update.spans]
        atomic = bool(update.atomic)
    elif update.atomic:
        spans = None
        atomic = True
    else:
        spans = (
            None
            if content_changed
            else list(existing_metadata.get(AGENT_SPANS_METADATA_KEY) or ()) or None
        )
        atomic = False if update.atomic is False else agent_atomic_from_metadata(existing_metadata)

    try:
        structure = build_memory_structure(content, spans=spans, atomic=atomic)
    except MemoryStructureError as exc:
        raise unprocessable_entity(
            str(exc),
            field=exc.field,
            remediation="Recompute the declared structure against the updated content.",
        ) from exc

    declaration_keys = [AGENT_SPANS_METADATA_KEY, AGENT_ATOMIC_METADATA_KEY]
    if content_changed:
        # A receipt describes whether a particular body could be found. Once that
        # body is rewritten the verdict is about text that no longer exists, and a
        # stale pass is worse than no receipt: the probes survive, so the replay
        # job produces an honest one on its next run.
        declaration_keys += [PROBE_REHEARSAL_METADATA_KEY, PROBE_LAST_REPLAY_METADATA_KEY]
    resolved = {key: value for key, value in base_metadata.items() if key not in declaration_keys}
    stamped = structure_metadata(structure)
    # The entity update lands as `UPDATE entity MERGE $patch`, and a MERGE cannot
    # remove a key: one omitted from the patch keeps whatever the row already
    # held. So a withdrawn declaration is written as an explicit null, which the
    # readers treat as absent, rather than left out and silently preserved.
    for key in declaration_keys:
        resolved[key] = stamped.get(key)
    return resolved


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
    entity_manager: Any,
    project: str | None,
    principal_id: str | None,
    can_read: ScopeGuard,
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
        entity_manager,
        title=entity.name,
        entity_type=entity.entity_type.value,
        category=entity.category,
        project=project,
        principal_id=principal_id,
        can_read=can_read,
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
                capture_id=binding.sidecar_id if binding else None,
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
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES)), Depends(readable_body)],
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
        description="Wait for entity creation to complete (slower but entity is immediately available)",
    ),
    protect_ownership: bool = Query(
        default=False, description="Atomically preserve existing owner and project authority"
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

    By default, entities are created asynchronously via a background worker.
    Set sync=true to wait for creation to complete (useful for tasks that need
    immediate workflow operations like start/complete).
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
        await verify_entity_project_access(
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
    await policy.validate_related_to_targets_for_write(
        entity_manager=runtime.entity_manager,
        related_to=entity.related_to,
        scope=reader_scope,
    )

    authorized_principal_id = str(ctx.user.id) if ctx.user is not None else None
    may_change = partial(may_change_row, ctx)
    request_metadata, authorized_scope_key = await _scope_under_a_title(
        entity,
        request_metadata,
        authorized_scope_key,
        entity_manager=runtime.entity_manager,
        project=verified_project_id,
        principal_id=authorized_principal_id,
        can_read=reader_scope.can_read,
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

    # Projects are always sync (foundational - tasks depend on them existing)
    # Other entities can be async unless caller explicitly requests sync
    # Probes force a synchronous write in the writer too, but the route decides
    # which response shape it returns, so both have to agree: a pending response
    # would drop the rehearsal receipt the caller asked for.
    is_sync = entity.entity_type.value == "project" or sync or bool(entity.probes)
    if epic and is_sync:
        # Refuse to file a row under an epic that is not there.
        await policy.verify_epic(ctx, runtime.entity_manager, epic, project)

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
            content=content,
            description=description,
            entity_type=entity.entity_type.value,
            category=entity.category,
            languages=entity.languages,
            tags=entity.tags,
            related_to=entity.related_to,
            metadata=merged_metadata,
            # Task-specific fields
            project=project,
            epic=epic,
            priority=priority,
            assignees=assignees,
            technologies=technologies,
            depends_on=depends_on,
            # Sync for projects, async for everything else
            sync=is_sync,
            protect_ownership=protect_ownership is True,
            skip_conflicts=entity.skip_conflicts,
            generate_embeddings=not entity.defer_embeddings,
            memory_scope=str(stored_memory_scope) if stored_memory_scope is not None else None,
            scope_key=authorized_scope_key,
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
            atomic=entity.atomic,
            probes=list(entity.probes) if entity.probes is not None else None,
        ),
    )

    warnings = await assignment_warnings(
        group_id,
        row_in_flight(entity.entity_type, merged_metadata, authorized_principal_id),
        assignees,
    )
    jobs = getattr(result, "background_jobs", None)
    result_background_jobs = jobs if isinstance(jobs, dict) else {}

    # For async creation, return immediately with pending response.
    # Entity creation continues in the native background job path.
    if not is_sync:
        response = EntityResponse(
            id=result.id,
            entity_type=entity.entity_type,
            name=entity.name,
            description=description,
            content=content,
            category=entity.category,
            languages=entity.languages or [],
            tags=entity.tags or [],
            metadata=merged_metadata,
            source_file=None,
            created_at=None,
            updated_at=None,
            background_jobs=result_background_jobs,
            warnings=warnings or None,
        )
        # Broadcast pending creation event
        await broadcast_event(
            WSEvent.ENTITY_PENDING,
            {"id": result.id, "entity_type": entity.entity_type.value},
            org_id=str(org.id),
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
            )
        return response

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
        created_at=response_timestamp,
        updated_at=response_timestamp,
        background_jobs=result_background_jobs,
        warnings=warnings or None,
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


async def _existing_entity_or_404(entity_manager: Any, entity_id: str) -> Any:
    """Load an entity, answering a missing one with a 404 instead of a 500.

    EntityManager.get raises KeyError for an unknown id, so a falsy check alone
    never fired and the route's catch-all turned every miss into a 500.
    """
    try:
        existing = await entity_manager.get(entity_id)
    except KeyError:
        existing = None
    if not existing:
        raise HTTPException(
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
    return existing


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
    await verify_entity_project_access(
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
    ctx: AuthContext,
    content_session: Any,
    project_id: str | None,
) -> None:
    """Refuse an edit whose result its caller may not bring about.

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
    author = ctx.user is not None and row_author(existing) == str(ctx.user.id)
    if not author and not graph_metadata_recallable(edited.metadata):
        await _require_delete_access(
            existing, ctx=ctx, content_session=content_session, project_id=project_id
        )
    epic_id = edited.metadata.get("epic_id")
    if (
        existing.entity_type == EntityType.TASK
        and epic_id
        and epic_id != existing.metadata.get("epic_id")
    ):
        await policy.verify_epic(ctx, entity_manager, str(epic_id), row_project(edited))


# How often an edit is decided when somebody else keeps changing its row.
_LOOKS = 5


@router.patch(
    "/{entity_id}",
    response_model=EntityResponse,
    dependencies=[Depends(require_org_role(*contracts.WRITE_ROLES)), Depends(readable_body)],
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
    for _ in range(_LOOKS):
        with suppress(RevisionConflictError):
            return await _update_entity(entity_id, update, request, org, ctx, content_session)
    raise entity_locked()


async def _update_entity(
    entity_id: str,
    update: EntityUpdate,
    request: Request,
    org: AuthOrganization,
    ctx: AuthContext,
    content_session: Any,
) -> EntityResponse:
    """Decide about an edit and store it, unless the row changed in between.

    Raises:
        RevisionConflictError: If it did. Who may edit the row, and what the
            answer may show, has to be decided again then.
    """
    from sibyl.locks import LockAcquisitionError, entity_lock

    _refuse_raw_memory_reference(entity_id)
    group_id = str(org.id)

    try:
        # Acquire distributed lock to prevent concurrent updates
        async with entity_lock(group_id, entity_id, blocking=True) as lock_token:
            if not lock_token:
                raise entity_locked()

            runtime = await policy.get_entity_graph_runtime(group_id)

            existing = await _existing_entity_or_404(runtime.entity_manager, entity_id)

            # Project contribution says nothing about a private memory, and the
            # response echoes the stored content back, so an update has to clear
            # the same gate a read does. It comes first, so that a row the
            # caller cannot see is answered as a missing one.
            project_id = policy.entity_read_project_id(existing)
            await policy.require_entity_scope_visible(ctx, existing, project_id=project_id)
            await verify_entity_project_access(
                content_session,
                ctx,
                project_id,
                required_role=ProjectRole.CONTRIBUTOR,
                require_existing_project=True,
                only_reader=graph_row_only_reader(existing),
            )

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
            if ctx.user is not None:
                update_data["modified_by"] = str(ctx.user.id)
            await _require_edit_access(
                existing,
                update_data,
                moved=moved,
                entity_manager=runtime.entity_manager,
                ctx=ctx,
                content_session=content_session,
                project_id=project_id,
            )

            # Perform update
            updated = await runtime.entity_manager.update(
                entity_id, update_data, expected_row=existing
            )
            if not updated:
                raise HTTPException(status_code=500, detail="Update failed")
            await enqueue_owed_embedding(updated, group_id)

            if update.content is not None or update.spans is not None or update.atomic is not None:
                # A rewritten body invalidates every span cut from the old one,
                # and a re-declared plan changes where the seams belong. Either
                # way the stored spans keep serving the previous revision until
                # they are replaced, so the re-cut happens on the request path:
                # the only other caller of the reprojection is an arq job nothing
                # enqueues, which is why this rule was inert before.
                passage_result = await reproject_entity_passages(
                    entity_manager=runtime.entity_manager,
                    relationship_manager=runtime.relationship_manager,
                    source=updated,
                    group_id=group_id,
                    created_source_id=entity_id,
                )
                if passage_result.errors:
                    # The update landed, but stale spans of the previous body
                    # are still being served, so reporting a clean update would
                    # be reporting a re-cut that did not happen.
                    log.error(
                        "update_entity_passage_reprojection_failed",
                        entity_id=entity_id,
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
                    created_source_id=entity_id,
                    relationship_manager=runtime.relationship_manager,
                    group_id=group_id,
                )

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
                warnings=await assignment_warnings(
                    group_id, updated, update_data.get("metadata", {}).get("assignees")
                )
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

    except LockAcquisitionError as e:
        raise entity_locked() from e
    except (HTTPException, RevisionConflictError, WriteRefusedError):
        raise
    except Exception as e:
        log.exception("update_entity_failed", entity_id=entity_id, error=str(e))
        raise HTTPException(
            status_code=500, detail="Failed to update entity. Please try again."
        ) from e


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
    existing: Any,
    *,
    ctx: AuthContext,
    content_session: Any,
    project_id: str | None,
) -> None:
    # A project maintainer role does not extend over a co-member's private
    # memory, so deletion clears the same gate a read does.
    await policy.require_entity_scope_visible(ctx, existing, project_id=project_id)
    await verify_entity_project_access(
        content_session,
        ctx,
        project_id,
        required_role=ProjectRole.MAINTAINER,
        require_existing_project=True,
        only_reader=graph_row_only_reader(existing),
    )


async def _deletable_notes(
    runtime: Any, existing: Any, *, ctx: AuthContext, content_session: Any
) -> list[Any]:
    """The notes on a task that go with it: all but those the caller may not delete.

    A note that names no project of its own is held to the project of its task.
    """
    if existing.entity_type not in _TYPES_WITH_NOTES:
        return []
    task_project_id = policy.entity_read_project_id(existing)
    notes: list[Any] = []
    for note in await runtime.entity_manager.get_notes_for_task(existing.id):
        try:
            await _require_delete_access(
                note,
                ctx=ctx,
                content_session=content_session,
                project_id=policy.entity_read_project_id(note) or task_project_id,
            )
        except HTTPException as exc:
            log.info(
                "entity_delete_kept_note",
                entity_id=existing.id,
                note_id=note.id,
                status_code=exc.status_code,
            )
            continue
        notes.append(note)
    return notes


async def _check_delete(
    runtime: Any,
    existing: Any,
    *,
    ctx: AuthContext,
    content_session: Any,
    expected_revision: int | None,
    if_unshared: bool,
) -> None:
    """Raise unless the caller may delete this row under the conditions they named."""
    await _require_delete_access(
        existing,
        ctx=ctx,
        content_session=content_session,
        project_id=policy.entity_read_project_id(existing),
    )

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
    content_session: Any = Depends(get_content_read_session_dependency),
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
    existing = await _existing_entity_or_404(runtime.entity_manager, entity_id)
    try:
        await _check_delete(
            runtime,
            existing,
            ctx=ctx,
            content_session=content_session,
            expected_revision=expected_revision,
            if_unshared=True,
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
    notes = await _deletable_notes(runtime, existing, ctx=ctx, content_session=content_session)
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
    content_session: Any = Depends(get_content_read_session_dependency),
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
    """Delete an entity. The notes on a task go with it."""
    from sibyl.locks import LockAcquisitionError, entity_lock

    _refuse_raw_memory_reference(entity_id)
    group_id = str(org.id)

    try:
        # Acquire distributed lock to prevent concurrent modifications
        async with entity_lock(group_id, entity_id, blocking=True) as lock_token:
            if not lock_token:
                raise entity_locked()

            runtime = await policy.get_entity_graph_runtime(group_id)

            existing = await _existing_entity_or_404(runtime.entity_manager, entity_id)
            # A direct call (not through FastAPI) passes the Query markers themselves.
            await _check_delete(
                runtime,
                existing,
                ctx=ctx,
                content_session=content_session,
                expected_revision=expected_revision if type(expected_revision) is int else None,
                if_unshared=if_unshared is True,
            )

            notes = await _deletable_notes(
                runtime, existing, ctx=ctx, content_session=content_session
            )
            # A task can have hundreds of notes, and few are long enough for passages.
            long_notes = [note.id for note in notes if should_project_passages(note)]

            # Spans first, parent second. Spans are derived, so retiring them
            # while the memory still exists costs nothing that a reprojection
            # cannot rebuild, and it keeps this whole route re-enterable: a
            # failure here leaves the parent in place, so retrying the delete
            # finds it and resumes. Deleting the parent first and failing here
            # instead stranded the spans permanently, because the retry's own
            # existence check would 404 on the parent that was already gone
            # while the spans went on serving the deleted text.
            for doomed_id in [*long_notes, entity_id]:
                retirement = await retire_entity_passages(
                    entity_manager=runtime.entity_manager,
                    source_id=doomed_id,
                )
                if retirement.retired:
                    log.info(
                        "entity_delete_retired_passages",
                        entity_id=doomed_id,
                        retired=retirement.retired,
                    )
                if not retirement.complete:
                    log.error(
                        "entity_delete_passages_stranded",
                        entity_id=doomed_id,
                        stranded=retirement.failed_passage_ids,
                    )
                    raise HTTPException(
                        status_code=500,
                        detail=(
                            "Delete aborted: these passages still serve the memory's "
                            "text and could not be retired, so the memory was kept. "
                            f"Retry the delete: {', '.join(retirement.failed_passage_ids)}"
                        ),
                    )

            # Delete from graph
            doomed = [*(note.id for note in notes), entity_id]
            if entity_id not in await runtime.entity_manager.delete_many(doomed):
                raise HTTPException(status_code=500, detail="Delete failed")

            # A note can join its task until the task is gone, and a passage its note
            # until the note is. Neither can from here on.
            late = await _deletable_notes(
                runtime, existing, ctx=ctx, content_session=content_session
            )
            leftovers = [note.id for note in late] + [
                passage_id
                for note in [*notes, *late]
                if should_project_passages(note)
                for passage_id in possible_passage_ids(note.id)
            ]
            if leftovers:
                await runtime.entity_manager.delete_many(leftovers)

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

    except LockAcquisitionError as e:
        raise entity_locked() from e
    except HTTPException:
        raise
    except Exception as e:
        log.exception("delete_entity_failed", entity_id=entity_id, error=str(e))
        raise HTTPException(
            status_code=500, detail="Failed to delete entity. Please try again."
        ) from e
