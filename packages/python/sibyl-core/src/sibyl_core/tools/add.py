"""Add tool for creating new knowledge in the Sibyl graph."""

import inspect
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from typing import Any, NamedTuple

import structlog
from pydantic import ValidationError as ModelValidationError

from sibyl_core.auth.memory_policy import (
    CAPTURE_EXPIRES_AT_METADATA_KEY,
    DefaultWriteScope,
    require_plain_metadata,
    server_provenance_metadata,
    stamp_memory_scope_metadata,
)
from sibyl_core.embeddings.providers import configured_embedding_provider
from sibyl_core.errors import (
    EntityExistsError,
    EntityNotFoundError,
    SharedEntryError,
    ValidationError,
    WriteRefusedError,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_retired
from sibyl_core.memory_pipeline.retrieval_keys import (
    coerce_retrieval_keys,
    normalize_retrieval_keys,
)
from sibyl_core.memory_pipeline.spans import AGENT_ATOMIC_METADATA_KEY
from sibyl_core.memory_pipeline.structure import (
    PROBE_REHEARSAL_METADATA_KEY,
    MemoryStructure,
    build_memory_structure,
    strip_structure_metadata,
    structure_metadata,
)
from sibyl_core.models.entities import (
    Entity,
    EntityType,
    Episode,
    Pattern,
    Procedure,
    Relationship,
    RelationshipType,
)
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.relations import (
    SUPPRESSING_RELATIONSHIP_TYPES,
    parse_relation_declarations,
)
from sibyl_core.models.tasks import (
    Epic,
    EpicStatus,
    Project,
    ProjectStatus,
    Task,
    TaskComplexity,
    TaskPriority,
    TaskStatus,
)
from sibyl_core.projection import project_memory_entity, reproject_entity_passages
from sibyl_core.projection.reconcile import prewrite_capture_stamp, reconcile_with_capture
from sibyl_core.retrieval._search_lifecycle import _superseded_candidate_uuids
from sibyl_core.runtime_ports import get_queue_port
from sibyl_core.services.bookkeeping import requested_metadata
from sibyl_core.services.graph import get_surreal_graph_runtime
from sibyl_core.services.graph_read_availability import named_entries
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.graph_visibility import (
    GraphRowReader,
    ReaderScope,
    graph_row_only_reader,
)
from sibyl_core.services.graph_write_authority import ReadRow, stored_description
from sibyl_core.services.graph_write_authority import (
    creates_project as _creates_project,
)
from sibyl_core.services.graph_write_authority import (
    row_author as _row_author,
)
from sibyl_core.services.graph_write_authority import (
    row_project as _row_project,
)
from sibyl_core.tools.helpers import (
    MAX_CONTENT_LENGTH,
    MAX_TITLE_LENGTH,
    ScopeGuard,
    _auto_discover_links,
    _generate_id,
    auto_tag_task,
    get_project_tags,
    row_reader,
    unnamed_fields,
)
from sibyl_core.tools.responses import AddFailure, AddResponse, ConflictWarning

log = structlog.get_logger()

__all__ = ["add"]


def _failed(failure: AddFailure, message: str) -> AddResponse:
    return AddResponse(
        success=False,
        id=None,
        message=message,
        timestamp=datetime.now(UTC),
        failure=failure,
    )


async def get_graph_runtime(group_id: str):
    return await get_surreal_graph_runtime(
        group_id,
        embedding_provider=configured_embedding_provider(),
    )


async def _rehearse_write(
    *,
    created_id: str,
    org_id: str,
    structure: MemoryStructure,
    passage_ids: list[str],
    principal_id: str | None,
    memory_scope: str | None,
    scope_key: str | None,
    project: str | None,
) -> dict[str, Any] | None:
    """Run the write's probes and record the receipt on the row it describes.

    Everything here is best effort. The memory is durable before this runs, so a
    rehearsal that cannot complete costs the receipt and nothing else, and a
    write that failed on a retrieval hiccup would be the worse outcome by far.
    """
    if not structure.probes:
        return None

    from sibyl_core.memory_pipeline.rehearsal import (
        read_stored_memory,
        rehearse_memory_probes,
        store_probe_receipt,
    )

    try:
        client = (await get_graph_runtime(org_id)).client
        stored = await read_stored_memory(client, created_id, group_id=org_id)
        if stored is None:
            return None
        receipt = await rehearse_memory_probes(
            client,
            probes=structure.probes,
            organization_id=org_id,
            entity_id=created_id,
            passage_ids=passage_ids,
            principal_id=principal_id,
            memory_scope=memory_scope or "private",
            scope_key=scope_key,
            project=project,
            accessible_projects={scope_key} if scope_key else None,
        )
    except Exception as exc:
        log.warning(
            "probe_rehearsal_failed",
            entity_id=created_id,
            error_type=type(exc).__name__,
        )
        return None
    if receipt is None:
        return None

    try:
        await store_probe_receipt(
            client,
            created_id,
            receipt,
            key=PROBE_REHEARSAL_METADATA_KEY,
            group_id=org_id,
            revision=stored.revision,
        )
    except Exception as exc:
        log.warning(
            "probe_rehearsal_receipt_not_stored",
            entity_id=created_id,
            error_type=type(exc).__name__,
        )
    return receipt


def _build_relationship(rel_data: dict[str, Any]) -> Relationship:
    return Relationship(
        id=rel_data["id"],
        source_id=rel_data["source_id"],
        target_id=rel_data["target_id"],
        relationship_type=RelationshipType(rel_data["type"]),
        metadata=rel_data.get("metadata", {}),
    )


async def _declared_relationship_payloads(
    entity_id: str,
    related_to: Sequence[str] | None,
    *,
    organization_id: str,
    entity_manager: Any,
    reader: ReaderScope,
) -> list[dict[str, Any]]:
    """Turn a `related_to` list into edge payloads, honoring declared predicates.

    An undeclared entry keeps the exact id and RELATED_TO type it has always
    had. A declared one carries its predicate into the relationship id too, so
    an agent can both supersede and reference the same target without the two
    edges colliding on a deterministic id.

    A suppressing predicate is checked against its target first, because
    retrieval demotes what one points at and a writer would otherwise be able
    to bury a memory it couldn't even open. A refusal downgrades that one edge to
    RELATED_TO rather than failing the write: the link the agent asked for
    still exists, and the claim it is not entitled to make does not. A target
    that is absent and a target that is invisible are refused identically, so
    the downgrade cannot be read as evidence a row exists.
    """
    declarations = parse_relation_declarations(related_to)
    suppressed = await named_entries(
        organization_id,
        [
            declaration.target_id
            for declaration in declarations
            if declaration.declared
            and declaration.relationship_type in SUPPRESSING_RELATIONSHIP_TYPES
        ],
        reader,
        entity_manager=entity_manager,
    )
    payloads: list[dict[str, Any]] = []
    for declaration in declarations:
        relationship_type = declaration.relationship_type
        declared = declaration.declared
        if (
            declared
            and relationship_type in SUPPRESSING_RELATIONSHIP_TYPES
            and declaration.target_id not in suppressed
        ):
            log.info(
                "declared_suppression_downgraded",
                source_id=entity_id,
                target_id=declaration.target_id,
                predicate=relationship_type.value,
            )
            relationship_type = RelationshipType.RELATED_TO
            declared = False

        metadata: dict[str, Any] = {"created_at": datetime.now(UTC).isoformat()}
        if declared:
            metadata["agent_declared"] = True
        payloads.append(
            {
                "id": f"rel_{entity_id}_{relationship_type.value.lower()}_{declaration.target_id}",
                "source_id": entity_id,
                "target_id": declaration.target_id,
                "type": relationship_type.value,
                "metadata": metadata,
            }
        )
    return payloads


async def _create_entity_record(
    entity_manager: Any,
    entity: Entity,
    *,
    own_id: Callable[[ReadRow], Awaitable[str]],
    organization_id: str | None = None,
) -> Entity:
    # The capture is written before this runs and can be corrected in
    # between, and the row would otherwise be created recallable carrying text
    # a writer has already retired. The window is narrow here rather than
    # absent, and an unstamped row is not self-healing. Nothing is read for an
    # entity that carries no capture provenance, which is every entity this
    # path creates that no correction can ever name.
    if organization_id:
        stamp, _verified = await prewrite_capture_stamp(
            organization_id=organization_id,
            metadata=entity.metadata,
        )
        if stamp:
            object.__setattr__(entity, "metadata", {**(entity.metadata or {}), **stamp})
            log.info("add_entity_born_retired", entity_id=entity.id)

    async def own_ids(read: ReadRow) -> list[str]:
        return [await own_id(read)]

    [stored] = await entity_manager.create_direct_bulk_authorized([entity], own_ids=own_ids)
    if organization_id:
        outcome = await reconcile_with_capture(
            entity_manager,
            organization_id=organization_id,
            metadata=entity.metadata,
            row_ids=[stored.id],
        )
        if outcome.changed:
            # The check after the commit was an edit of its own, and the caller
            # gets the revision it left. If somebody else wrote as well, the row
            # is theirs by now, and the caller's own save is still `stored`.
            now = await _existing_row(entity_manager, stored.id)
            if now is not None and now.stored_state == (
                stored.observed_record,
                stored.revision + 1,
            ):
                stored = now.model_copy(update={"left_out": stored.left_out})
    return stored


def stand_in_links(entity_id: str, replaced: Iterable[str]) -> list[dict[str, Any]]:
    """What a save writes beside an entry that took its title over from replaced ones.

    What replaced them can run out, be deleted, or be open to its writer alone.
    The old text would then come back beside the new one of the same title.
    A link that the writer declares as well has the same id.
    """
    return [
        {
            "id": f"rel_{entity_id}_supersedes_{old}",
            "source_id": entity_id,
            "target_id": old,
            "type": RelationshipType.SUPERSEDES.value,
            "metadata": {"created_at": datetime.now(UTC).isoformat()},
        }
        for old in replaced
    ]


async def _create_relationships_bulk(
    relationship_manager: Any,
    relationships_to_create: list[dict[str, Any]],
    log_event: str,
    *,
    generate_embeddings: bool = True,
) -> tuple[int, int]:
    if not relationships_to_create:
        return 0, 0

    relationships = [_build_relationship(rel_data) for rel_data in relationships_to_create]
    create_direct_bulk = getattr(relationship_manager, "create_direct_bulk", None)
    if inspect.iscoroutinefunction(create_direct_bulk):
        created_ids = await create_direct_bulk(
            relationships,
            generate_embeddings=generate_embeddings,
        )
        created = len(created_ids)
        failed = len(relationships) - created
    else:
        created, failed = await relationship_manager.create_bulk(relationships)

    if failed:
        log.warning(log_event, created=created, failed=failed)
    return created, failed


async def _enqueue_embedding_backfill(
    entities: list[Entity],
    group_id: str,
    relationships_to_create: list[dict[str, Any]],
) -> dict[str, Any]:
    try:
        job_id = await get_queue_port().enqueue_entity_embedding_backfill(
            entities_data=[entity.model_dump(mode="json") for entity in entities],
            group_id=group_id,
            relationships=relationships_to_create or None,
        )
    except Exception as exc:
        log.warning(
            "embedding_backfill_enqueue_failed",
            entity_ids=[entity.id for entity in entities],
            error=str(exc),
        )
        return {
            "embedding_backfill": {
                "status": "failed",
                "job_ids": [],
                "queued_entities": 0,
                "queued_relationships": 0,
                "reason": "enqueue_failed",
                "error_type": type(exc).__name__,
                "recovery": {
                    "action": "repeat_add_request",
                    "entity_ids": [entity.id for entity in entities],
                },
            }
        }
    return {
        "embedding_backfill": {
            "status": "queued",
            "job_ids": [job_id],
            "queued_entities": len(entities),
            "queued_relationships": len(relationships_to_create),
        }
    }


def _projection_receipt(
    projection_result: Any,
    passage_result: Any,
    *,
    entity_id: str,
) -> dict[str, Any]:
    error_count = len(projection_result.errors) + len(passage_result.errors)
    receipt: dict[str, Any] = {
        "status": "failed" if error_count else "complete",
        "projected_entities": projection_result.projected_entities,
        "relationships": projection_result.relationships + passage_result.relationships,
        "projection_state": projection_result.projection_state,
        "error_count": error_count,
    }
    if error_count:
        receipt["recovery"] = {
            "action": "repeat_add_request",
            "entity_ids": [entity_id],
        }
    return receipt


class WriteTarget(NamedTuple):
    """Where a save lands: the id, and the stored row that it edits there, if any.

    ``stands_in_for`` are the entries whose title the save takes over because
    newer ones replaced them. It stores `stand_in_links` to those.
    """

    id: str
    row: Entity | None = None
    stands_in_for: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Write:
    entity_manager: Any
    relationship_manager: Any
    entity: Entity
    organization_id: str
    relationships: list[dict[str, Any]]
    title: str
    content: str
    technologies: Sequence[str]
    category: str | None
    generate_embeddings: bool
    structure: MemoryStructure
    principal_id: str | None
    memory_scope: str | None
    scope_key: str | None
    project: str | None


@dataclass(frozen=True, slots=True)
class _Derived:
    projection_result: Any
    passage_result: Any
    rehearsal_receipt: dict[str, Any] | None
    embedding_backfill: dict[str, Any]


async def _discover_auto_relationships(write: _Write) -> list[dict[str, Any]]:
    created_id = write.entity.id
    try:
        auto_link_results = await _auto_discover_links(
            entity_manager=write.entity_manager,
            title=write.title,
            content=write.content,
            technologies=list(write.technologies),
            category=write.category,
            exclude_id=created_id,
            threshold=0.75,
            limit=5,
        )
        relationships = [
            {
                "id": f"rel_{created_id}_references_{linked_id}",
                "source_id": created_id,
                "target_id": linked_id,
                "type": RelationshipType.RELATED_TO.value,
                "metadata": {
                    "created_at": datetime.now(UTC).isoformat(),
                    "auto_linked": True,
                    "similarity_score": score,
                },
            }
            for linked_id, score in auto_link_results
        ]
        await _create_relationships_bulk(
            write.relationship_manager,
            relationships,
            "auto_link_partial_failure",
            generate_embeddings=write.generate_embeddings,
        )
        return relationships
    except Exception as exc:
        log.warning("auto_link_search_failed", error=str(exc))
        return []


async def _project_write(write: _Write) -> tuple[Any, Any]:
    created_id = write.entity.id
    projection_result = await project_memory_entity(
        entity_manager=write.entity_manager,
        relationship_manager=write.relationship_manager,
        source=write.entity,
        group_id=write.organization_id,
        created_source_id=created_id,
        generate_embeddings=write.generate_embeddings,
    )
    if projection_result.errors:
        log.warning(
            "add_projection_failed",
            entity_id=created_id,
            extracted=projection_result.extracted,
            projected_entities=projection_result.projected_entities,
            relationships=projection_result.relationships,
            projection_state=projection_result.projection_state,
            errors=projection_result.errors,
        )
    elif projection_result.extracted:
        log.info(
            "add_projection_complete",
            entity_id=created_id,
            extracted=projection_result.extracted,
            projected_entities=projection_result.projected_entities,
            relationships=projection_result.relationships,
            projection_state=projection_result.projection_state,
            errors=len(projection_result.errors),
        )

    # Passage edges target the parent, so projection must follow its write.
    passage_result = await reproject_entity_passages(
        entity_manager=write.entity_manager,
        relationship_manager=write.relationship_manager,
        source=write.entity,
        group_id=write.organization_id,
        created_source_id=created_id,
        generate_embeddings=write.generate_embeddings,
    )
    if passage_result.errors:
        log.warning(
            "add_passage_projection_failed",
            entity_id=created_id,
            passages=passage_result.passages,
            relationships=passage_result.relationships,
            errors=passage_result.errors,
        )
    elif passage_result.passages:
        log.info(
            "add_passage_projection_complete",
            entity_id=created_id,
            passages=passage_result.passages,
            relationships=passage_result.relationships,
        )
    return projection_result, passage_result


async def _backfill_embeddings(
    write: _Write,
    auto_relationships: list[dict[str, Any]],
    projection_result: Any,
    passage_result: Any,
) -> dict[str, Any]:
    if write.generate_embeddings:
        return {}

    projection_entities = list(getattr(projection_result, "created_projected_entities", ()))
    projection_relationships = [
        relationship.model_dump(mode="json")
        for relationship in getattr(
            projection_result,
            "created_projection_relationships",
            (),
        )
    ]
    passage_relationships = [
        relationship.model_dump(mode="json")
        for relationship in passage_result.created_relationships
    ]
    return await _enqueue_embedding_backfill(
        [write.entity, *projection_entities, *passage_result.created_passages],
        write.organization_id,
        write.relationships + auto_relationships + projection_relationships + passage_relationships,
    )


async def _store(write: _Write, *, place: Callable[[ReadRow], Awaitable[WriteTarget]]) -> _Write:
    """Store the row and its links, and answer with the write as it was stored."""
    target = WriteTarget(write.entity.id)

    async def own_id(read: ReadRow) -> str:
        nonlocal target
        target = await place(read)
        return target.id

    stored = await _create_entity_record(
        write.entity_manager,
        write.entity,
        own_id=own_id,
        organization_id=write.organization_id,
    )
    declared = [
        {
            **relationship,
            "id": relationship["id"].replace(write.entity.id, stored.id, 1),
            "source_id": stored.id,
        }
        for relationship in write.relationships
    ]
    write = replace(
        write,
        entity=stored,
        relationships=[*stand_in_links(stored.id, target.stands_in_for), *declared],
    )
    await _create_relationships_bulk(
        write.relationship_manager,
        write.relationships,
        "relationship_creation_partial_failure",
        generate_embeddings=False,
    )
    return write


async def _embed(write: _Write) -> None:
    """Give the stored row, and the links it declares, their vectors."""
    if not write.generate_embeddings:
        return
    await write.entity_manager.embed_stored([write.entity])
    try:
        await _create_relationships_bulk(
            write.relationship_manager,
            write.relationships,
            "relationship_creation_partial_failure",
        )
    except Exception as exc:
        # They are stored, and the embedding sweep finds them as it finds the row.
        log.warning("add_links_not_embedded", entity_id=write.entity.id, error=str(exc))


async def _derive(write: _Write) -> _Derived:
    """Everything that follows from a stored write, for a caller that waits for it."""
    auto_relationships = await _discover_auto_relationships(write)
    projection_result, passage_result = await _project_write(write)

    rehearsal_receipt = await _rehearse_write(
        created_id=write.entity.id,
        org_id=write.organization_id,
        structure=write.structure,
        passage_ids=[passage.id for passage in passage_result.created_passages],
        principal_id=write.principal_id,
        memory_scope=write.memory_scope,
        scope_key=write.scope_key,
        project=write.project,
    )
    embedding_backfill = await _backfill_embeddings(
        write,
        auto_relationships,
        projection_result,
        passage_result,
    )

    return _Derived(
        projection_result=projection_result,
        passage_result=passage_result,
        rehearsal_receipt=rehearsal_receipt,
        embedding_backfill=embedding_backfill,
    )


# A second author's project, epic, or milestone of the same name in the same
# project is almost always meant to be the same container, so it is refused
# rather than minted as a twin nobody can tell apart.
_NAMED_CONTAINER_TYPES = frozenset({"project", "epic", "milestone"})

# Whether a writer may edit a stored row that is their own.
# Roles and the bounds of an API key decide it, and the calling surface knows
# those. It raises EntityExistsError where the title is taken for good.
type ChangeCheck = Callable[[Entity], Awaitable[bool]]

# Whether a newer entry stands in for the one with this id, for this writer.
type ReplacedCheck = Callable[[str], Awaitable[bool]]


def replaced_for(
    runtime: GraphRuntime, organization_id: str, reader: GraphRowReader
) -> ReplacedCheck:
    """The check that search makes before it leaves an entry out for this reader."""

    async def replaced(entity_id: str) -> bool:
        links = await runtime.relationship_manager.get_for_entity(
            entity_id, relationship_types=[RelationshipType.SUPERSEDES], direction="incoming"
        )
        if not links:
            return False
        # Two entries can replace each other, and the newest link settles it.
        superseded, _ = await _superseded_candidate_uuids(
            runtime.client,
            group_id=organization_id,
            uuids=[entity_id, *dict.fromkeys(link.source_id for link in links)],
            reader=reader,
        )
        return entity_id in superseded

    return replaced


async def _existing_row(entity_manager: Any, entity_id: str) -> Entity | None:
    try:
        return await entity_manager.get(entity_id)
    except (KeyError, EntityNotFoundError):
        return None


async def _may_replace_own(
    row: Entity, *, can_read: ScopeGuard, may_change: ChangeCheck | None
) -> bool:
    """Whether the author of an entry may replace it, as they could with a link of their own.

    What the whole organization reads outside of a project is for its owner
    and admins to replace, whoever wrote it. No save can name those readers.
    """
    scope, _ = stored_scope(row)
    if scope in {"organization", "public"} and not _row_project(row):
        return False
    return can_read(row) and (may_change is None or await may_change(row))


async def resolve_write_target(
    read: ReadRow,
    *,
    entity_type: str,
    base_parts: Sequence[str],
    title: str,
    categories: Collection[str],
    principal_id: str | None,
    project: str | None,
    can_read: ScopeGuard,
    replaced: ReplacedCheck,
    may_change: ChangeCheck | None = None,
) -> WriteTarget:
    """The id this write may use without touching anyone else's row.

    Ids hash type, title, and category, so writes that share a title mint the
    same id, and the write path upserts there. Unchecked, one member's write
    replaced another's memory and took over its authorship (a private memory
    the writer could not even read included), and a write in one project moved
    a same-titled row out of another project the writer had no access to.

    The row already at the id keeps it unless this write is its author's and
    stays in its project. A row with no recorded author isn't free to take
    over: only a write that has no author either lands on it. A row that
    `can_read` turns down counts as somebody else's. Otherwise the write gets
    an id qualified by its own project and then its own author, which stays
    stable across that author's re-writes. A second author's container of the
    same name in the same project is refused, unless the writer can't see it:
    the refusal would say that it is there.

    To save a title again is to edit the row that has it, so `may_change` is
    asked first, and the write is refused where an edit would be. A project
    whose maker may neither read nor change it any more is somebody else's.

    A row that was renamed or given another category no longer has this title,
    and neither does one that a correction took from every reader, or that a
    newer entry replaced for this writer, who would not find the text in it. It
    keeps its id and all it holds, and the write gets the id that it would get
    beside a row it can't see. When that one has another title by now as well,
    its own id qualifies the next. The answer names the replaced ones that the
    writer may replace.

    `base_parts` are what the calling write path hashes into its plain id
    (add uses title and category; the bulk route also leads with the
    project), and `categories` is what `categories_of_save` says. The answer
    holds for the rows that `read` returned, so the
    write itself asks here with the `read` of its own commit.
    """
    taken = f"A {entity_type} named '{title}' already exists"
    qualifiers: list[str] = []
    stands_in_for: tuple[str, ...] = ()
    candidate = _generate_id(entity_type, *base_parts)
    while True:
        existing = await read(candidate)
        if existing is None:
            return WriteTarget(candidate, None, stands_in_for)
        author = _row_author(existing)
        moves = _row_project(existing) != project
        theirs = bool(principal_id and author != principal_id)
        lost_title = (
            graph_metadata_retired(existing.metadata)
            or existing.name.strip() != title.strip()
            or _category_of(existing.metadata) not in categories
        )
        frees_title = lost_title or await replaced(candidate)
        if (
            frees_title
            and not (lost_title or moves or theirs)
            and await _may_replace_own(existing, can_read=can_read, may_change=may_change)
        ):
            stands_in_for += (candidate,)
        hidden = frees_title or not can_read(existing)
        if not (moves or theirs or frees_title) and (
            not hidden or _creates_project(existing, principal_id)
        ):
            if may_change is None or await may_change(existing):
                return WriteTarget(candidate, existing, stands_in_for)
            if not hidden:
                raise EntityExistsError(taken)
        foreign = theirs or hidden
        if moves and f"project:{project}" not in qualifiers:
            qualifiers.append(f"project:{project}")
        elif foreign and f"author:{principal_id}" not in qualifiers:
            if entity_type in _NAMED_CONTAINER_TYPES and not hidden:
                raise EntityExistsError(taken)
            qualifiers.append(f"author:{principal_id}")
        elif frees_title:
            qualifiers.append(f"after:{candidate}")
        else:
            raise EntityExistsError(taken)
        candidate = _generate_id(entity_type, *base_parts, *qualifiers)


def stored_scope(row: Entity) -> tuple[str | None, str | None]:
    """The scope and key that a stored row names, for a save that names none.

    Saving an entry again edits it, and an edit never changes who reads it. A
    surface that fills in a scope of its own asks this first.
    """
    metadata = row.metadata or {}
    scope = metadata.get("memory_scope")
    key = metadata.get("scope_key") if scope not in (None, "private") else None
    return (str(scope) if scope is not None else None, str(key) if key else None)


def refuse_narrower_scope(
    row: Entity | None, *, memory_scope: str | None, scope_key: str | None, project: str | None
) -> None:
    """Refuse a save whose scope shuts out somebody who reads the row it edits.

    What only one person reads, they may share. Anything wider keeps its
    readers, and a save that names other ones was written for them alone, so
    it isn't stored for the present ones either. A row without a scope in a
    project is the project's, as one that names the project is.

    Raises:
        SharedEntryError: If the row is shared with others than the save names.
    """
    if row is None or memory_scope is None or graph_row_only_reader(row) is not None:
        return
    scope, key = stored_scope(row)
    if _shared_with(memory_scope, scope_key, project) != _shared_with(
        scope, key, _row_project(row)
    ):
        raise SharedEntryError(_shared_title(row))


def scope_of_save(
    row: Entity | None, default: DefaultWriteScope, *, project: str | None
) -> DefaultWriteScope:
    """The scope of a save that names none: that of the row it edits, or the default.

    Raises:
        SharedEntryError: If the default is private and others read the row,
            since nobody chose to show them the text. Also if the row is in one
            project and its scope names another: only those who can open both
            read it, and no scope says that about the text.
    """
    if row is None:
        return default
    if default.memory_scope is MemoryScope.PRIVATE:
        refuse_narrower_scope(row, memory_scope="private", scope_key=None, project=project)
    scope, scope_key = stored_scope(row)
    if scope == "project" and project and scope_key not in (None, project):
        raise SharedEntryError(_shared_title(row))
    if scope is None:  # The project is its audience, or the writer outside of one.
        scope, scope_key = ("project", project) if project else ("private", None)
    return DefaultWriteScope(MemoryScope(scope), scope_key, "stored_entry_keeps_scope")


# Scopes that an entry can have, and that every write naming them is refused for.
SCOPES_NOBODY_NAMES = frozenset({"organization", "delegated"})


def _shared_title(row: Entity) -> str:
    """Who has the title, and how to go on. Some entries can't be saved by naming their scope."""
    scope, key = stored_scope(row)
    scope, project = scope or "project", _row_project(row)
    named = (
        f"`{scope}`" if scope == "project" and project else f"`{scope}` and the scope key `{key}`"
    )
    between_projects = scope == "project" and project and key not in (None, project)
    closed = scope in SCOPES_NOBODY_NAMES or between_projects
    change = "" if closed else f", or save with the scope {named} to change that one"
    readers = "memory space" if scope == "delegated" else scope
    return (
        f"This title belongs to an entry shared with the {readers}. "
        f"Use another title for a new entry{change}."
    )


def _shared_with(scope: str | None, scope_key: str | None, project: str | None) -> tuple[Any, ...]:
    if scope in (None, "project"):
        return "project", scope_key or project
    return scope, scope_key


async def row_a_save_edits(
    runtime: GraphRuntime,
    *,
    organization_id: str,
    title: str,
    entity_type: str,
    category: str | None,
    metadata: Mapping[str, Any] | None,
    project: str | None,
    principal_id: str | None,
    reader: GraphRowReader,
    may_change: ChangeCheck,
    refuse_taken: bool = False,
) -> Entity | None:
    """The stored row that add() would edit under this title, or None for a new one.

    None also stands for a title that is taken, which add() refuses itself. A
    caller that stores anything before it calls add() asks to hear of it here.

    Raises:
        EntityExistsError: If the title is taken, with ``refuse_taken`` only.
    """
    try:
        target = await resolve_write_target(
            partial(_existing_row, runtime.entity_manager),
            entity_type=entity_type,
            base_parts=_base_parts(title, category),
            title=title,
            categories=categories_of_save(category, metadata),
            principal_id=principal_id,
            project=project,
            can_read=reader.can_read,
            replaced=replaced_for(runtime, organization_id, reader),
            may_change=may_change,
        )
    except EntityExistsError:
        if refuse_taken:
            raise
        return None
    return target.row


def _base_parts(title: str, category: str | None) -> tuple[str, str]:
    return title.strip(), category or "general"


def _category_of(metadata: Mapping[str, Any] | None) -> str:
    return str((metadata or {}).get("category") or "general")


def categories_of_save(category: str | None, metadata: Mapping[str, Any] | None) -> frozenset[str]:
    """The categories that the row of a save can have.

    The id is made from the field, but the row of some kinds takes one that the
    metadata names. Such a row wasn't given another category since.
    """
    named = {category or "general"}
    return frozenset(named | {_category_of(metadata)} if "category" in (metadata or {}) else named)


def _choice[ChoiceT: StrEnum](options: type[ChoiceT], value: object, field: str) -> ChoiceT:
    """Read one of an enum's values, naming the choices when it is none of them."""
    try:
        return options(str(value).strip().lower())
    except ValueError:
        raise ValidationError(
            f"Unknown {field} '{value}'. Use one of: {', '.join(options)}.",
            details={"field": field},
        ) from None


def _iso_date(value: str | None, field: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError(
            f"Cannot read {field} '{value}'. Use an ISO date, such as 2026-03-15.",
            details={"field": field},
        ) from None


def _metadata_list(metadata: Mapping[str, Any], key: str) -> list[str]:
    value = metadata.get(key)
    return [str(item) for item in value] if isinstance(value, list | tuple) else []


async def add(
    title: str,
    content: str | None,
    entity_type: str = "episode",
    category: str | None = None,
    languages: list[str] | None = None,
    tags: list[str] | None = None,
    related_to: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    # Task/Epic-specific parameters
    project: str | None = None,
    epic: str | None = None,
    priority: str | None = None,
    assignees: list[str] | None = None,
    due_date: str | None = None,
    technologies: list[str] | None = None,
    depends_on: list[str] | None = None,
    # Project-specific parameters
    repository_url: str | None = None,
    # Sync mode - wait for the links and passages that follow from the row as well
    sync: bool = False,
    generate_embeddings: bool = True,
    # Conflict detection - check for contradicting/duplicate knowledge
    check_conflicts: bool = True,
    skip_conflicts: bool = False,
    conflict_threshold: float = 0.85,
    # Authorized scope of the write, resolved by the calling surface
    memory_scope: str | None = None,
    scope_key: str | None = None,
    # Nobody chose that scope, so a stored entry keeps the readers it has.
    scope_from_default: bool = False,
    principal_id: str | None = None,
    # Read authority the calling surface already resolved, used to decide
    # whether a declared suppression may name its target, and whether a row
    # that has this title already is one the writer can see.
    accessible_projects: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    # Whether the writer may edit the row that has this title already.
    may_change: ChangeCheck | None = None,
    retrieval_keys: list[str] | None = None,
    # Structure the writing agent declares for its own memory
    spans: list[dict[str, Any]] | None = None,
    atomic: bool | None = None,
    probes: list[str] | None = None,
    # Server-stamped provenance, never caller input. See below.
    capture_provenance: Mapping[str, Any] | None = None,
    description: str | None = None,
) -> AddResponse:
    """Add new knowledge to the Sibyl knowledge graph.

    Use this tool to create entities with automatic relationship discovery.
    Supports episodes (learnings), patterns, tasks, epics, and projects.

    ENTITY TYPES:
    • episode: Temporal knowledge snapshot (default) - insights, learnings, discoveries
    • pattern: Coding pattern or best practice
    • task: Work item with workflow state machine (REQUIRES project)
    • epic: Feature initiative grouping related tasks (REQUIRES project)
    • project: Container for epics and tasks

    USE CASES:
    • Record a learning: add("Redis pooling insight", "Discovered that...", category="debugging")
    • Create a pattern: add("Error handling pattern", "...", entity_type="pattern", languages=["python"])
    • Create an epic: add("OAuth Integration", "...", entity_type="epic", project="proj_abc", priority="high")
    • Create a task: add("Implement OAuth", "...", entity_type="task", project="proj_abc", epic="epic_xyz")
    • Create a project: add("Auth System", "...", entity_type="project", repository_url="...")

    IMPORTANT: Tasks and Epics REQUIRE a project. Always specify project="<project_id>".
    Tasks can optionally belong to an epic via epic="<epic_id>".
    Use explore(mode="list", types=["project"]) to find available projects first.

    Args:
        title: Short title (max 200 chars).
        content: Full content/description (max 50k chars). None says that the writer
                 gave none: a stored entity keeps its own, and a new one repeats its
                 description, or else its title.
        entity_type: Type to create - episode (default), pattern, task, epic, project.
        category: Domain category (authentication, database, api, debugging, etc.).
        languages: Programming languages (python, typescript, rust, etc.).
        tags: Browse-only metadata tags for filtering and organization. Tags do
              not affect ranked recall.
        related_to: Entity IDs to explicitly link. A bare ID creates an untyped
              RELATED_TO edge. Prefixing an ID with a predicate from the closed
              vocabulary declares what this memory does to that one, and
              retrieval weights the declared predicate when it walks the graph:
              "supersedes:<id>" (this replaces that), "contradicts:<id>",
              "requires:<id>", "supports:<id>" (this is evidence for that),
              "decides:<id>" (this settles that). The memory being written is
              always the subject. Any other prefix is read as part of the ID
              and links untyped, exactly as before.
        metadata: Additional structured data.
        project: Project ID (REQUIRED for tasks and epics, creates BELONGS_TO edge).
        epic: Epic ID for tasks (optional, creates BELONGS_TO edge).
        priority: Task/epic priority - critical, high, medium (default), low, someday.
        assignees: List of assignee names for tasks/epics.
        due_date: Due date for tasks (ISO format: 2024-03-15).
        technologies: Technologies involved (for tasks).
        depends_on: Task IDs this depends on (creates DEPENDS_ON edges).
        repository_url: Repository URL for projects.
        sync: The row and the links it declares are stored before this returns
              either way. If True, wait for what follows from them too: discovered
              links, passages and vectors. If False (default), a background job
              does that.
        generate_embeddings: If True, generate native graph embeddings during the write.
              If False, persist lexical records first and queue embedding backfill.
        check_conflicts: If True (default), check for semantically similar existing entities
              that may contradict or duplicate this knowledge. Warnings returned in response.
        skip_conflicts: If True, skip conflict detection even when check_conflicts is True.
        conflict_threshold: Minimum similarity score (0.0-1.0) to flag as potential conflict.
              Default 0.85. Higher = fewer false positives, lower = catch more conflicts.
        memory_scope: Authorized audience for the row, resolved by the calling surface.
        scope_key: Authorized audience key: a verified project, or a team the writer
              was authorized to write to; never an unchecked payload value.
        scope_from_default: The scope is a default that the writer didn't choose. It is
              for a new row. One that is stored keeps its own, and a default that
              would leave out a present reader is refused.
        principal_id: Authenticated author of the write.
        accessible_projects: Projects this caller may read, resolved by the calling
              surface. Decides whether a declared supersedes/contradicts may name a
              project-scoped target, and whether a row that has this title already
              may be rewritten; absent, only the written scope is assumed.
        allowed_memory_scope_keys: Scope narrowing on the caller's credential, so a
              key that cannot read private memory cannot declare against one, nor
              rewrite one, either.
        accessible_teams: Teams whose rows this caller may read.
        accessible_delegations: Delegated scopes this caller may read.
        retrieval_keys: Exact-match identifiers this entity answers to (error strings,
              symbols, config flags, aliases). Matched case-insensitively against
              identifier-shaped queries, so a key may name something the content
              never spells out. Max 16 keys, 200 characters each.
        spans: Agent-authored cut plan as [{"start": int, "end": int, "label": str?}].
              Offsets are half-open into the stored (stripped) content and must tile
              it exactly: no gap, no overlap, first starts at 0, last ends at the
              final character. Honored verbatim in place of the mechanical prose
              cutter; an invalid plan raises rather than falling back.
        atomic: Declare the body one retrievable unit that must not be cut.
              Mutually exclusive with spans. False takes back what an earlier save
              declared, and None says nothing.
        probes: Questions this memory must answer later. Each is run through the
              live search path once the write lands, and the ranks come back in
              the response. Supplying probes forces a synchronous write, since a
              rehearsal cannot find a row that search does not know yet.
        description: Short description, when it differs from the content. Without it a
              new entity takes one from its content, and a stored one keeps its own,
              unless that was taken from its content too.

    Returns:
        AddResponse with created entity ID, auto-discovered links, conflicts, and timestamp.
        One without success says why in `failure`: "refused", "name_taken" and
        "name_shared" would be turned down again, and "unfinished" broke off, perhaps
        with the row written.

    EXAMPLES:
        add("OAuth redirect bug", "Fixed issue where...", category="debugging", languages=["python"])
        add("Add user auth", "Implement login flow", entity_type="task", project="proj_web", priority="high")
        add("E-commerce API", "Backend services for...", entity_type="project", repository_url="github.com/...")
        add("Connection pooling pattern", "Best practice for...", entity_type="pattern")
    """
    # Sanitize inputs
    title = title.strip()
    named_content, named_description = content, (description or "").strip()
    content = (description or title if content is None else content).strip()
    entity_type = _choice(EntityType, entity_type, "entity_type").value

    # Validate
    if not title:
        return _failed("refused", "Title cannot be empty")

    if len(title) > MAX_TITLE_LENGTH:
        return _failed("refused", f"Title exceeds {MAX_TITLE_LENGTH} characters")

    if not content:
        return _failed("refused", "Content cannot be empty")

    if len(content) > MAX_CONTENT_LENGTH:
        return _failed("refused", f"Content exceeds {MAX_CONTENT_LENGTH} characters")

    try:
        require_plain_metadata(metadata)
    except ValueError as exc:
        return _failed("refused", str(exc))

    # A surface may forward these from a metadata bag, which nothing has checked.
    for field, names in (("technologies", technologies), ("depends_on", depends_on)):
        if names and not (
            isinstance(names, list | tuple) and all(isinstance(name, str) for name in names)
        ):
            return _failed("refused", f"{field} must be a list of strings")

    # The structure keys are server-owned. A surface that forwards a request body
    # cannot plant a span plan nothing validated, nor hand itself a rehearsal
    # receipt no search produced, for the same reason it cannot name the
    # principal its row reads as.
    if metadata:
        metadata = strip_structure_metadata(metadata)
    structure = build_memory_structure(content, spans=spans, atomic=bool(atomic), probes=probes)
    if structure.probes:
        # A rehearsal has to find the row by its passages and vectors, which the
        # async path leaves to a job. Probes are opt-in per write, so this buys
        # the receipt only for callers that asked for one.
        sync = True

    if (metadata or {}).get("memory_scope") is not None and memory_scope is None:
        # The stamp rebuilds the triple from the authorized values, so a scope
        # the caller does not restate is dropped, turning a private row into an
        # unscoped one, which everyone in its project reads. Refuse instead: an
        # authorized principal alone does not make a declared scope safe to
        # discard, so this fires on the scope rather than on the triple.
        raise ValueError(
            "add() received metadata declaring memory_scope="
            f"{(metadata or {}).get('memory_scope')!r} without the authorized "
            "memory_scope that names its audience"
        )

    log.info(
        "add",
        title=title[:50],
        entity_type=entity_type,
        category=category,
        languages=languages,
    )

    try:
        org_id = (metadata or {}).get("organization_id") or (metadata or {}).get("group_id")
        if not org_id:
            raise WriteRefusedError(
                "organization_id is required in metadata - cannot create entity without org context"
            )
        org_id = str(org_id)
        runtime = await get_graph_runtime(org_id)
        entity_manager = runtime.entity_manager

        # The calling surface resolved these; a guess from the written scope
        # would hide every project the caller can read but is not writing into,
        # and read access is the question here.
        readable_projects = (
            {str(readable) for readable in accessible_projects}
            if accessible_projects is not None
            else {str(written) for written in (project, scope_key) if written}
        )
        grants = (
            {str(grant) for grant in allowed_memory_scope_keys}
            if allowed_memory_scope_keys is not None
            else None
        )
        reader = row_reader(
            principal_id=principal_id,
            accessible_projects=readable_projects,
            allowed_memory_scope_keys=grants,
            accessible_teams=set(accessible_teams or ()),
            accessible_delegations=set(accessible_delegations or ()),
            surface="add",
        )
        written_to = project or (scope_key if memory_scope == "project" else None)

        async def place(read: ReadRow) -> WriteTarget:
            target = await resolve_write_target(
                read,
                entity_type=entity_type,
                base_parts=_base_parts(title, category),
                title=title,
                categories=categories_of_save(category, metadata),
                principal_id=principal_id,
                project=written_to,
                can_read=reader.can_read,
                replaced=replaced_for(runtime, org_id, reader),
                may_change=may_change,
            )
            refuse_narrower_scope(
                target.row, memory_scope=memory_scope, scope_key=scope_key, project=written_to
            )
            return target

        entity_id = (await place(partial(_existing_row, entity_manager))).id

        if skip_conflicts:
            check_conflicts = False

        # Detect potential conflicts (duplicates, contradictions) before creating
        conflicts: list[ConflictWarning] = []
        if check_conflicts and entity_type in (
            "episode",
            "pattern",
            "rule",
            "template",
            "procedure",
        ):
            # Only check for knowledge types, not workflow items (tasks/projects/epics)
            try:
                from sibyl_core.tools.conflicts import detect_conflicts

                conflicts = await detect_conflicts(
                    title=title,
                    content=content,
                    organization_id=org_id,
                    entity_types=[entity_type],
                    exclude_id=entity_id,  # Exclude self for updates
                    max_conflicts=3,
                    min_similarity=conflict_threshold,
                    # The duplicate check reads existing rows back to whoever
                    # is writing, so it answers to the same reader the write
                    # was authorized as. A project write can see its own
                    # project; nothing here widens beyond that.
                    principal_id=principal_id,
                    accessible_projects={scope_key} if scope_key else set(),
                    allowed_memory_scope_keys=grants,
                )
                if conflicts:
                    log.info(
                        "conflicts_detected",
                        entity_id=entity_id,
                        count=len(conflicts),
                        types=[c.conflict_type for c in conflicts],
                    )
            except Exception as conflict_err:
                # Don't fail creation if conflict detection fails
                log.warning("conflict_detection_failed", error=str(conflict_err))

        # Merge metadata. Every graph write funnels through here, so the owner
        # channels are rebuilt from the authorized values rather than carried
        # over from the incoming bag — a caller that forwards a request body
        # cannot name the principal or project its row will read as.
        full_metadata = {
            "category": category,
            "languages": languages or [],
            "tags": tags or [],
            "added_at": datetime.now(UTC).isoformat(),
            "organization_id": org_id,
            **stamp_memory_scope_metadata(
                requested_metadata(metadata),
                memory_scope=memory_scope,
                scope_key=scope_key,
                principal_id=principal_id,
            ),
            **structure_metadata(structure),
            **({} if atomic is None else {AGENT_ATOMIC_METADATA_KEY: atomic}),
            # A model's empty list is its default, so one that clears is named here.
            **{
                field: []
                for field, named in (
                    ("assignees", assignees),
                    ("technologies", technologies),
                    ("tech_stack", technologies),
                )
                if named == []
            },
        }
        # Re-attached after the strip, and only from the dedicated argument.
        # The capture pipeline stamps provenance from the completed raw write
        # and then calls this function, whose strip drops exactly those keys,
        # so a row written through capture reached the graph naming no capture
        # at all: the correction write-through could not find it and the
        # projection boundary had nothing to re-read. Passing it inside
        # `metadata` cannot work and must not, because that bag is caller
        # input; passing it here is a statement by the server about a raw write
        # it completed or proved. No caller-facing surface forwards a payload
        # value into this argument: the entity create route fills it only from
        # the stored raw row its capture claim stamped.
        full_metadata.update(server_provenance_metadata(capture_provenance))
        if capture_provenance and capture_provenance.get("raw_memory_id"):
            # The entry ends with the text that it has now. What is stored stays
            # unless the save names it, so a text without an end says so.
            full_metadata.setdefault(CAPTURE_EXPIRES_AT_METADATA_KEY, None)
        if project:
            full_metadata["project_id"] = project
        # Every graph write funnels through here, so this is where a declaration
        # arriving as an explicit argument and one arriving inside a forwarded
        # metadata bag become the same normalized list. The explicit argument is
        # validated strictly because a surface resolved it and can be told it was
        # refused; the bag is coerced, because it also carries arbitrary caller
        # junk that must not fail an otherwise valid write.
        if retrieval_keys is not None:
            declared_retrieval_keys, _match_forms = normalize_retrieval_keys(retrieval_keys)
        else:
            coerced_keys = coerce_retrieval_keys(full_metadata.get("retrieval_keys"))
            declared_retrieval_keys = coerced_keys[0] if coerced_keys else []
        if declared_retrieval_keys or retrieval_keys == []:
            full_metadata["retrieval_keys"] = declared_retrieval_keys
        else:
            full_metadata.pop("retrieval_keys", None)

        # Create appropriate entity type
        entity: Entity | Episode | Pattern | Procedure | Task | Project
        relationship_manager = runtime.relationship_manager
        description = stored_description(entity_type, content, named_description)
        # A model field that is set beats the same key in metadata when the row
        # is stored, so a default is used only when the metadata names no value.

        if entity_type == "task":
            # Validate project_id is provided for tasks
            if not project:
                return _failed(
                    "refused",
                    "Tasks require a project. Use explore(types=['project']) to find projects.",
                )

            # Get existing project tags for consistency (when project-scoped)
            project_tags = await get_project_tags(runtime, project) if project else []

            # Auto-generate tags based on task content + project context
            task_technologies = (
                technologies
                if isinstance(technologies, list)
                else _metadata_list(full_metadata, "technologies") or languages or []
            )
            auto_tags = auto_tag_task(
                title=title,
                description=content,
                technologies=task_technologies,
                domain=category,
                explicit_tags=tags or _metadata_list(full_metadata, "tags"),
                project_tags=project_tags,
            )
            full_metadata["tags"] = auto_tags

            log.debug(
                "auto_tags_generated",
                tags=auto_tags,
                count=len(auto_tags),
                project_tags_used=len(project_tags),
            )

            entity = Task(
                id=entity_id,
                name=title,
                title=title,
                description=description,
                content=content,
                status=_choice(
                    TaskStatus, full_metadata.get("status") or TaskStatus.TODO, "status"
                ),
                priority=_choice(
                    TaskPriority,
                    priority or full_metadata.get("priority") or TaskPriority.MEDIUM,
                    "priority",
                ),
                complexity=_choice(
                    TaskComplexity,
                    full_metadata.get("complexity") or TaskComplexity.MEDIUM,
                    "complexity",
                ),
                project_id=project or None,
                epic_id=epic or None,
                assignees=assignees or [],
                due_date=_iso_date(due_date, "due_date"),
                technologies=task_technologies,
                domain=category,
                tags=auto_tags,
                metadata=full_metadata,
            )

        elif entity_type == "project":
            entity = Project(
                id=entity_id,
                name=title,
                title=title,
                description=description,
                content=content,
                status=_choice(
                    ProjectStatus,
                    full_metadata.get("status") or ProjectStatus.ACTIVE,
                    "status",
                ),
                repository_url=repository_url,
                tech_stack=(
                    technologies
                    if isinstance(technologies, list)
                    else _metadata_list(full_metadata, "tech_stack") or languages or []
                ),
                tags=tags or [],
                metadata=full_metadata,
            )

        elif entity_type == "epic":
            # Validate project_id is provided for epics
            if not project:
                return _failed(
                    "refused",
                    "Epics require a project. Use explore(types=['project']) to find projects.",
                )

            entity = Epic(
                id=entity_id,
                name=title,
                title=title,
                description=description,
                content=content,
                status=_choice(
                    EpicStatus, full_metadata.get("status") or EpicStatus.PLANNING, "status"
                ),
                priority=_choice(
                    TaskPriority,
                    priority or full_metadata.get("priority") or TaskPriority.MEDIUM,
                    "priority",
                ),
                project_id=project,
                assignees=assignees or [],
                target_date=_iso_date(due_date, "due_date"),
                tags=tags or [],
                metadata=full_metadata,
            )

        elif entity_type == "pattern":
            entity = Pattern(
                id=entity_id,
                entity_type=EntityType.PATTERN,
                name=title,
                description=description,
                content=content,
                category=category or "",
                languages=languages or [],
                metadata=full_metadata,
            )

        elif entity_type == "procedure":
            entity = Procedure(
                id=entity_id,
                entity_type=EntityType.PROCEDURE,
                name=title,
                description=description,
                content=content,
                category=category or "",
                metadata=full_metadata,
            )

        else:
            generic_entity_type = EntityType(entity_type)
            entity_cls = Episode if generic_entity_type == EntityType.EPISODE else Entity
            entity = entity_cls(
                id=entity_id,
                entity_type=generic_entity_type,
                name=title,
                description=description,
                content=content,
                metadata=full_metadata,
            )

        entity.unnamed = unnamed_fields(
            metadata,
            scope_named=not scope_from_default,
            content=named_content,
            description=named_description,
            category=category,
            languages=languages,
            tags=tags,
            priority=priority,
            technologies=technologies,
            tech_stack=technologies,
        )

        # Authorship is recorded on every row, scoped or not, so the id guard
        # above can tell whose row a later write would land on. It grants access
        # only to a row with neither a scope nor a project, which is its author's.
        if principal_id and not entity.created_by:
            entity = entity.model_copy(update={"created_by": principal_id})

        # Build list of explicit relationships to create
        relationships_to_create: list[dict[str, Any]] = []

        # Entity -> Project (BELONGS_TO)
        if entity_type != "project" and project:
            relationships_to_create.append(
                {
                    "id": f"rel_{entity_id}_belongs_to_{project}",
                    "source_id": entity_id,
                    "target_id": project,
                    "type": "BELONGS_TO",
                    "metadata": {"created_at": datetime.now(UTC).isoformat()},
                }
            )

        # Task -> Epic (BELONGS_TO)
        if entity_type == "task" and epic:
            relationships_to_create.append(
                {
                    "id": f"rel_{entity_id}_belongs_to_{epic}",
                    "source_id": entity_id,
                    "target_id": epic,
                    "type": "BELONGS_TO",
                    "metadata": {"created_at": datetime.now(UTC).isoformat()},
                }
            )

        # Epic -> Project (BELONGS_TO)
        if entity_type == "epic" and project:
            relationships_to_create.append(
                {
                    "id": f"rel_{entity_id}_belongs_to_{project}",
                    "source_id": entity_id,
                    "target_id": project,
                    "type": "BELONGS_TO",
                    "metadata": {"created_at": datetime.now(UTC).isoformat()},
                }
            )

        # Task -> Task (DEPENDS_ON)
        if entity_type == "task" and depends_on:
            relationships_to_create.extend(
                [
                    {
                        "id": f"rel_{entity_id}_depends_on_{dep_id}",
                        "source_id": entity_id,
                        "target_id": dep_id,
                        "type": "DEPENDS_ON",
                        "metadata": {"created_at": datetime.now(UTC).isoformat()},
                    }
                    for dep_id in depends_on
                ]
            )

        # Declared relationships. A bare id still collapses to RELATED_TO; a
        # "<predicate>:<id>" entry from the closed vocabulary mints the edge
        # type the graph expansion scorer actually weights.
        relationships_to_create.extend(
            await _declared_relationship_payloads(
                entity_id,
                related_to,
                organization_id=org_id,
                entity_manager=entity_manager,
                reader=ReaderScope(
                    user_id=principal_id,
                    accessible_projects=readable_projects,
                    memory_grants=grants,
                    accessible_teams=set(accessible_teams or ()),
                    accessible_delegations=set(accessible_delegations or ()),
                ),
            )
        )
        write = _Write(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            entity=entity,
            organization_id=org_id,
            relationships=relationships_to_create,
            title=title,
            content=content,
            technologies=technologies or languages or [],
            category=category,
            generate_embeddings=generate_embeddings,
            structure=structure,
            principal_id=principal_id,
            memory_scope=memory_scope,
            scope_key=scope_key,
            project=project,
        )

        # The row and the links it declares are stored before anyone is
        # answered, whatever the queue does afterwards. What a job is for is
        # the work that the stored row leads to, which it reads again: two
        # saves of one row can have their jobs run in any order.
        write = await _store(write, place=place)
        stored = write.entity
        # What a stored entity kept of its own text, for a caller that repeats the entity.
        kept_content = stored.content if stored.content != content else None
        kept_description = stored.description if stored.description != description else None

        warning = f" (⚠️ {len(conflicts)} potential conflict(s) detected)" if conflicts else ""
        written: dict[str, Any] = {"status": "complete", "mode": "sync", "job_ids": []}
        skipped = "synchronous_write"
        message = f"Added: {title}"
        if sync and write.relationships:
            message += f" (linked: {len(write.relationships)})"
        if not sync:
            try:
                job_id = await get_queue_port().enqueue_create_entity(
                    entity_id=stored.id,
                    # The revision says that the row is stored. A worker that
                    # finds none stores the row itself, as 1.8.0 left it to.
                    entity_data={
                        **entity.model_dump(mode="json"),
                        "id": stored.id,
                        "observed_revision": stored.revision,
                    },
                    entity_type=entity_type,
                    group_id=org_id,
                    relationships=write.relationships or None,
                    auto_link_params={
                        "title": title,
                        "content": content,
                        "technologies": technologies or languages or [],
                        "category": category,
                    },
                    generate_embeddings=generate_embeddings,
                )
            except Exception as e:
                log.warning("add_queue_unavailable", entity_id=stored.id, error=str(e))
                written = {
                    **written,
                    "mode": "sync_fallback",
                    "reason": "queue_unavailable",
                    "error_type": type(e).__name__,
                }
                skipped = "synchronous_fallback"
                message = f"Added (sync fallback): {title}"
            else:
                log.info("add_derived_work_queued", entity_id=stored.id, job_id=job_id)
                deferred = {"status": "deferred", "job_ids": [], "queued_by": job_id}
                background_jobs = {
                    "entity_create": {
                        "status": "complete",
                        "mode": "async",
                        "job_ids": [job_id],
                        "entity_ids": [stored.id],
                    },
                    "memory_projection": deferred,
                    "memory_extraction": deferred,
                }
                if not generate_embeddings:
                    background_jobs["embedding_backfill"] = {
                        **deferred,
                        "queued_entities": 1,
                        "queued_relationships": len(write.relationships),
                    }
                return AddResponse(
                    success=True,
                    id=stored.id,
                    revision=stored.revision,
                    created_at=stored.created_at,
                    content=kept_content,
                    description=kept_description,
                    left_out=stored.left_out or None,
                    message=f"{message} (links and search by meaning follow){warning}",
                    timestamp=datetime.now(UTC),
                    conflicts=conflicts,
                    background_jobs=background_jobs,
                )

        await _embed(write)
        derived = await _derive(write)
        return AddResponse(
            success=True,
            id=stored.id,
            revision=stored.revision,
            created_at=stored.created_at,
            content=kept_content,
            description=kept_description,
            left_out=stored.left_out or None,
            message=message + warning,
            timestamp=datetime.now(UTC),
            conflicts=conflicts,
            background_jobs={
                "entity_create": {**written, "entity_ids": [stored.id]},
                "memory_projection": _projection_receipt(
                    derived.projection_result,
                    derived.passage_result,
                    entity_id=stored.id,
                ),
                "memory_extraction": {"status": "skipped", "job_ids": [], "reason": skipped},
                **derived.embedding_backfill,
            },
            probe_rehearsal=derived.rehearsal_receipt,
        )

    except ValidationError:
        raise
    except SharedEntryError as e:
        return _failed("name_shared", str(e))
    except EntityExistsError as e:
        return _failed("name_taken", f"Failed: {e}")
    except EntityNotFoundError as e:
        return _failed("not_found", str(e))
    except (WriteRefusedError, ModelValidationError) as e:
        return _failed("refused", f"Failed: {e}")
    except Exception as e:
        log.exception("add_failed", error=str(e))
        return _failed(
            "unfinished",
            "The write did not finish. It may already be saved, so look for it before adding it "
            "again.",
        )
