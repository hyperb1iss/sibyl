"""Who a stored row belongs to, and the write that only replaces the writer's own."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from types import MappingProxyType
from typing import Any, NamedTuple

import structlog
from pydantic import TypeAdapter, ValidationError

from sibyl_core.auth.memory_policy import SERVER_OWNED_METADATA_KEYS
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.errors import EntityExistsError, SameEntryTwiceError, WriteRefusedError
from sibyl_core.memory_pipeline.source_lifecycle import (
    CORRECTION_HISTORY_KEY,
    TEXT_CHANGED_AT_KEY,
)
from sibyl_core.memory_pipeline.spans import (
    AGENT_ATOMIC_METADATA_KEY,
    AGENT_SPANS_METADATA_KEY,
    MemoryStructureError,
)
from sibyl_core.memory_pipeline.structure import (
    MEMORY_PROBES_METADATA_KEY,
    PROBE_RECEIPT_METADATA_KEYS,
    edited_structure,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import (
    EpicStatus,
    ProjectStatus,
    TaskComplexity,
    TaskPriority,
    TaskStatus,
)
from sibyl_core.projection.inheritance import LIFECYCLE_METADATA_KEYS
from sibyl_core.projection.memory import PROJECTABLE_ENTITY_TYPES
from sibyl_core.services.bookkeeping import EDITED_ENTITY_FIELDS, UNREQUESTED_ENTITY_FIELDS
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_common import execute_graph_transaction, normalize_graph_records
from sibyl_core.services.graph_entity_store import (
    ENTITY_UPSERT,
    PROMOTED_COLUMNS,
    _enforce_entity_limits,
    _entity_record,
    _parsed_metadata_snapshot,
    entries_of_texts,
)
from sibyl_core.services.graph_records import (
    ENTITY_ROW_FIELDS_WITHOUT_VECTORS,
    _snapshot_without_owned_keys,
    entity_from_surreal_row,
)
from sibyl_core.services.graph_task_notes import insert_where_they_belong
from sibyl_core.services.graph_visibility import every_reader_may_open, graph_row_only_reader

log = structlog.get_logger()

# How much of its content a new row takes for a description that nobody wrote.
DESCRIPTION_EXCERPT_CHARS = 500
_WORK_ITEM_TYPES = frozenset({"task", "epic", "project"})

# What Sibyl wrote on a row about its place, its sources and its use. A receipt
# quotes the probes that it is about, and a history the reasons that people
# gave, so they are not among them.
_KEPT_FOR_OTHERS = (
    SERVER_OWNED_METADATA_KEYS | frozenset(LIFECYCLE_METADATA_KEYS) | UNREQUESTED_ENTITY_FIELDS
) - {*PROBE_RECEIPT_METADATA_KEYS, CORRECTION_HISTORY_KEY}
# When a row was made, how its probes did, and the ID that reading it adds.
_NOBODYS_WORDS = frozenset({"added_at", "record_id", *PROBE_RECEIPT_METADATA_KEYS})
# How a work item is doing. A value of these types isn't a text that its author
# wrote, but metadata is free-form, so the row can hold one all the same.
_PROGRESS: Mapping[str, TypeAdapter[Any]] = {
    "status": TypeAdapter(TaskStatus | EpicStatus | ProjectStatus),
    "priority": TypeAdapter(TaskPriority),
    "complexity": TypeAdapter(TaskComplexity),
    "assignees": TypeAdapter(list[str]),
    **dict.fromkeys(("task_order", "estimated_hours", "actual_hours"), TypeAdapter(float)),
    **dict.fromkeys(
        ("due_date", "started_at", "reviewed_at", "start_date", "target_date", "completed_date"),
        TypeAdapter(datetime),
    ),
}
# Two names for what a task is part of, so a save that gives one replaces both.
_PARENT_KEYS = frozenset({"epic_id", "parent_task_id"})
# A save names these otherwise than a row does.
_STRUCTURE_ARGUMENTS = {
    AGENT_SPANS_METADATA_KEY: "spans",
    AGENT_ATOMIC_METADATA_KEY: "atomic",
    MEMORY_PROBES_METADATA_KEY: "probes",
}

# The row stored under an ID, or None.
type ReadRow = Callable[[str], Awaitable[Entity | None]]
# The IDs that a writer's rows go under, in their order, each decided on the
# row that is read there.
type OwnIds = Callable[[ReadRow], Awaitable[Sequence[str]]]


def row_author(row: Entity) -> str | None:
    metadata = row.metadata or {}
    author = metadata.get("principal_id")
    if author in (None, "") and metadata.get("memory_scope") == "private":
        author = metadata.get("scope_key")
    if author in (None, ""):
        author = getattr(row, "created_by", None)
    return str(author) if author not in (None, "") else None


def row_project(row: Entity) -> str | None:
    metadata = row.metadata or {}
    project = getattr(row, "project_id", None) or metadata.get("project_id")
    if not project and metadata.get("memory_scope") == "project":
        project = metadata.get("scope_key")
    return str(project) if project else None


def creates_project(row: Entity, principal_id: str | None) -> bool:
    """Whether a row is a project that this person made.

    A project's record follows its row. Until then nobody can open the project,
    and whoever creates it has to reach the row to finish it.
    """
    return (
        row.entity_type is EntityType.PROJECT
        and principal_id is not None
        and row_author(row) == principal_id
    )


async def replace_authorized_entities(
    client: SurrealGraphClient,
    entities: Sequence[Entity],
    *,
    group_id: str,
    own_ids: OwnIds,
) -> list[Entity]:
    """Store ``entities`` in one commit, each under the ID that ``own_ids`` gives it.

    ``own_ids`` decides whose the stored rows are, and what the writer may
    change. It reads them through the function it is given, and the commit
    replaces a row only while it is the one that was read. If somebody wrote
    in between, ``own_ids`` decides again, on what is stored now. So the
    writer that commits last wins, on a row that was theirs to replace, and
    a refusal is always about the row as it is.

    To store an entity over a row is to edit it, and an edit leaves alone what
    its writer didn't name: a field that only has its model's default, and
    whatever ``Entity.unnamed`` lists. A new row gets all of it. So does one
    that only its author could read and that others can read from now on: what
    the writer didn't name goes, and ``Entity.left_out`` says what that was. A
    work item keeps its progress, and its epic if those others can open that.

    A commit can store one state of a row. Two entities under one ID raise
    ``SameEntryTwiceError``, and nothing is stored.
    """
    if not entities:
        return []
    _enforce_entity_limits(entities)
    while True:
        # A save usually goes under the ID that it came with, so one statement
        # reads all of those, and only a title that is taken costs another.
        seen = await _read_rows(client, [entity.id for entity in entities])
        read = partial(_look, client, group_id, seen)
        ids = await own_ids(read)
        _refuse_the_same_entry_twice(ids)
        placed = [
            entity if entity.id == own else entity.model_copy(update={"id": own})
            for entity, own in zip(entities, ids, strict=True)
        ]
        edits: list[_Edit] = []
        for position, entity in enumerate(placed):
            try:
                edits.append(await _record_over(entity, seen[entity.id], read, group_id=group_id))
            except (WriteRefusedError, MemoryStructureError) as exc:
                if len(placed) > 1:
                    exc.args = (f"entities[{position}]: {exc}",)
                raise
        before = datetime.now(UTC)
        stored = await _replace_seen(
            client,
            [edit.record for edit in edits],
            {own: seen[own].sha256 for own in ids},
        )
        if stored is None:
            continue
        if any(own not in stored or stored[own].observed_revision is None for own in ids):
            raise RuntimeError("Protected entity write returned an invalid transaction receipt")
        await _retire_replaced_texts(client, group_id, seen, stored, before)
        return [
            stored[own].model_copy(update={"left_out": dict(edit.left_out)})
            for own, edit in zip(ids, edits, strict=True)
        ]


async def _retire_replaced_texts(
    client: SurrealGraphClient,
    group_id: str,
    seen: Mapping[str, _Seen],
    stored: Mapping[str, Entity],
    since: datetime,
) -> None:
    """Take the texts out of recall that these entries had until this commit.

    A capture is a row of its own, and recall would go on finding the old text
    after the entry has the new one, or is deleted. It stays for those who
    can't read the new one, and when another entry was made from it as well.
    The links that were drawn from the old text go in any case, because they
    quote it. So do those of an entry without a capture. ``since`` is a moment
    before the commit: another save can have replaced this one's text by now,
    and that mark is a later one.
    """
    replaced = {}
    changed = []
    for own, entity in stored.items():
        before = seen[own].entity
        old = before.metadata.get("raw_memory_id") if before is not None else None
        new = entity.metadata.get("raw_memory_id")
        if old and new and old != new:
            replaced[str(old)] = str(new)
            changed.append(own)
        elif before is not None and before.metadata.get(TEXT_CHANGED_AT_KEY) != entity.metadata.get(
            TEXT_CHANGED_AT_KEY
        ):
            changed.append(own)
    if not changed:
        return
    from sibyl_core.services.content_raw_persistence import mark_texts_replaced
    from sibyl_core.services.graph_relationships import RelationshipManager
    from sibyl_core.services.memory_lineage import redraw_shared_names

    async def mark_the_texts() -> None:
        in_use = await entries_of_texts(client, list(replaced), group_id=group_id)
        await mark_texts_replaced(
            group_id,
            {old: new for old, new in replaced.items() if old not in in_use},
            current=replaced.values(),
            before=since,
        )

    async def drop_their_links() -> None:
        links = RelationshipManager(client, group_id=group_id)
        await links.delete_drawn_from(changed, captures=replaced.keys())

    for step in (mark_the_texts, drop_their_links) if replaced else (drop_their_links,):
        try:
            await step()
        except Exception as exc:
            # The entries are stored by now, and their writer must hear that.
            log.warning(
                "replaced_texts_not_retired",
                step=step.__name__,
                raw_memory_ids=sorted(replaced),
                error_type=type(exc).__name__,
            )
    await redraw_shared_names(client, group_id, changed)


class _Edit(NamedTuple):
    """What is written over a row, and what the row held that isn't there any more."""

    record: dict[str, Any]
    left_out: Mapping[str, Any] = MappingProxyType({})


def _refuse_the_same_entry_twice(ids: Sequence[str]) -> None:
    first: dict[str, int] = {}
    for position, own in enumerate(ids):
        if first.setdefault(own, position) != position:
            raise SameEntryTwiceError(first[own], position)


async def _look(
    client: SurrealGraphClient, group_id: str, seen: dict[str, _Seen], entity_id: str
) -> Entity | None:
    if entity_id not in seen:
        seen |= await _read_rows(client, [entity_id])
    rows = seen[entity_id].rows
    if len(rows) > 1:
        raise EntityExistsError("Entity identity already exists with ambiguous ownership")
    if rows and rows[0].get("group_id") != group_id:
        raise EntityExistsError("Entity identity already exists in another organization")
    return seen[entity_id].entity


class _Seen(NamedTuple):
    """The rows under an ID as a decision read them, one at most unless something is wrong."""

    rows: tuple[dict[str, Any], ...] = ()
    sha256: str | None = None
    entity: Entity | None = None


# What tells one state of a stored row from the next, by ID: all that an edit writes.
_FINGERPRINTS = (
    f"object::from_entries((SELECT {EDITED_ENTITY_FIELDS} FROM $existing)"
    ".map(|$row| [$row.uuid, crypto::sha256(type::string($row))]))"
)


async def _read_rows(client: SurrealGraphClient, ids: Sequence[str]) -> dict[str, _Seen]:
    """What is stored under each of the IDs, with an answer for those that are free too."""
    lookup, clumps = clumped("SELECT * FROM entity WHERE uuid IN $ids", "ids", ids)
    snapshot = await execute_graph_transaction(
        client,
        f"""
        LET $existing = {lookup};
        RETURN {{rows: $existing, sha256: {_FINGERPRINTS}}};
        """,
        **clumps,
    )
    rows = snapshot[0].get("rows") if len(snapshot) == 1 else None
    sha256 = snapshot[0].get("sha256") if len(snapshot) == 1 else None
    if not isinstance(rows, list) or not isinstance(sha256, dict):
        raise RuntimeError("Protected entity write returned an invalid snapshot")
    found = dict.fromkeys(ids, _Seen())
    for row in rows:
        own = row["uuid"]
        found[own] = _Seen((*found[own].rows, row), sha256[own], entity_from_surreal_row(row))
    return found


async def _replace_seen(
    client: SurrealGraphClient, records: Sequence[dict[str, Any]], seen: Mapping[str, str | None]
) -> dict[str, Entity] | None:
    """Store the records while every row under ``seen`` is unchanged, or else none of them."""
    lookup, ids = clumped("SELECT * FROM entity WHERE uuid IN $ids", "ids", list(seen))

    async def insert(rows: list[Any], guard: str, params: dict[str, Any]) -> object:
        return await execute_graph_transaction(
            client,
            f"""
            BEGIN TRANSACTION;
            LET $result = {{
            LET $existing = {lookup};
            IF {_FINGERPRINTS} != $seen {{
                RETURN {{changed: true}};
            }};
            {guard}
            {ENTITY_UPSERT}
            RETURN {{written: (SELECT {ENTITY_ROW_FIELDS_WITHOUT_VECTORS} FROM $written)}};
            }};
            RETURN $result;
            COMMIT TRANSACTION;
            """,
            seen={entity_id: sha256 for entity_id, sha256 in seen.items() if sha256},
            rows=rows,
            **ids,
            **params,
        )

    results = normalize_graph_records(await insert_where_they_belong(records, insert))
    if len(results) == 1 and results[0].get("changed") is True:
        return None
    written = results[0].get("written") if len(results) == 1 else None
    if not isinstance(written, list) or not all(isinstance(row, dict) for row in written):
        raise RuntimeError("Protected entity write returned no transaction receipt")
    return {entity.id: entity for entity in map(entity_from_surreal_row, written)}


def stored_description(entity_type: str, content: str, description: str | None = None) -> str:
    """The description a new row keeps: the one given, or one taken from its content.

    A work item is read through its description, so it repeats the content in
    full; everything else keeps an excerpt.
    """
    given = (description or "").strip()
    if given:
        return given
    content = content.strip()
    return content if entity_type in _WORK_ITEM_TYPES else content[:DESCRIPTION_EXCERPT_CHARS]


def description_is_filled_in(stored: Entity) -> bool:
    """Whether a row's description was taken from its content, which it then follows."""
    body = stored.content.strip()
    filled_in = (stored.name, body, body[:DESCRIPTION_EXCERPT_CHARS].strip(), "")
    return stored.description.strip() in filled_in


def _texts_of(entity: Entity) -> dict[str, str]:
    """The texts that a save brings. Without a description it says nothing about that one."""
    texts = {"name": entity.name, "content": entity.content}
    return {**texts, "description": entity.description} if entity.description else texts


def text_change(stored: Entity, edit: Mapping[str, Any]) -> dict[str, str]:
    """What an edit adds to the metadata of an entry when it changes one of its texts.

    The names and facts that were drawn from the entry before quote the old
    words, and nobody is shown them from then on. A shared copy closes them in
    another way, see `proof_moves`.
    """
    if (
        stored.entity_type not in PROJECTABLE_ENTITY_TYPES
        or stored.derivation_required
        or all(
            edit.get(text, was).strip() == was.strip()
            for text in ("name", "description", "content")
            for was in [getattr(stored, text)]
        )
    ):
        return {}
    return {TEXT_CHANGED_AT_KEY: datetime.now(UTC).isoformat()}


def _keeping_the_unnamed(entity: Entity, stored: Entity) -> Entity:
    """The entity with the texts that its writer left as they are stored.

    What was filled in from another field when the row was new goes where that
    one goes: the description with the content, and technologies with the
    languages.
    """
    unnamed = set(entity.unnamed)
    if "content" not in unnamed and description_is_filled_in(stored):
        unnamed.discard("description")
    if "languages" not in unnamed:
        languages = stored.metadata.get("languages") or []
        for field in ("technologies", "tech_stack"):
            if (stored.metadata.get(field) or []) == languages:
                unnamed.discard(field)
    texts = {name: getattr(stored, name) for name in ("content", "description") if name in unnamed}
    return entity.model_copy(update={**texts, "unnamed": frozenset(unnamed)})


async def _record_over(entity: Entity, stored: _Seen, read: ReadRow, *, group_id: str) -> _Edit:
    """The record of a new row, or of the edit that ``entity`` is to the stored one."""
    if stored.entity is None:
        return _Edit(_entity_record(entity, group_id=group_id))
    row, held = stored.rows[0].get("attributes") or {}, stored.entity.metadata
    if not isinstance(row, dict):
        raise EntityExistsError("Entity identity already exists with invalid metadata")
    if (
        "memory_scope" not in entity.unnamed
        and graph_row_only_reader(stored.entity) is not None
        and graph_row_only_reader(entity) is None
    ):
        return await _opened_record(entity, stored.entity, row, read, group_id=group_id)
    entity = _keeping_the_unnamed(entity, stored.entity)
    record = _entity_record(entity, group_id=group_id, named_only=True)
    record["created_at"] = stored.entity.created_at
    # A row that names no writer can hold the text of anybody, and an edit
    # leaves some of it.
    record["created_by"] = stored.entity.created_by
    rewritten = entity.content.strip() != stored.entity.content.strip()
    spans = entity.metadata.get(AGENT_SPANS_METADATA_KEY)
    atomic = entity.metadata.get(AGENT_ATOMIC_METADATA_KEY)
    structure = (
        edited_structure(
            held, content=entity.content, content_changed=rewritten, spans=spans, atomic=atomic
        )
        if rewritten or spans is not None or atomic is not None
        else {}
    )
    edit = {key: value for key, value in _attributes(record).items() if key not in structure}
    edit |= {key: value for key, value in structure.items() if value != held.get(key)}
    edit |= text_change(stored.entity, _texts_of(entity))
    # A legacy metadata snapshot is folded into the edit and never healed on
    # its own, so a write that is refused leaves the row as it was.
    snapshot = _parsed_metadata_snapshot(row.get("metadata"))
    if snapshot is not None:
        preserved = {
            key: value
            for key, value in _snapshot_without_owned_keys(snapshot).items()
            if key not in row and key not in edit
        }
        edit = {**preserved, **edit, "metadata": None}
        # The upsert clears a column whose attribute comes without it.
        record |= {key: preserved[key] for key in PROMOTED_COLUMNS if key in preserved}
    return _Edit({**record, "attributes": edit})


def _attributes(record: Mapping[str, object]) -> dict[str, Any]:
    attributes = record["attributes"]
    if not isinstance(attributes, dict):
        raise RuntimeError("Protected entity write generated invalid metadata")
    return attributes


async def _progress(entity: Entity, before: Mapping[str, Any], read: ReadRow) -> dict[str, Any]:
    """What stays of a work item that others can read from now on: no text, and no hidden epic."""
    stays: dict[str, Any] = {}
    if entity.entity_type.value not in _WORK_ITEM_TYPES:
        return stays
    for key, value in before.items():
        if key in _PROGRESS:
            with suppress(ValidationError):
                _PROGRESS[key].validate_python(value)
                stays[key] = value
        elif key in _PARENT_KEYS and isinstance(value, str):
            parent = await read(value)
            if parent is not None and every_reader_may_open(entity, parent):
                stays[key] = value
    return stays


async def _opened_record(
    entity: Entity, stored: Entity, row: Mapping[str, Any], read: ReadRow, *, group_id: str
) -> _Edit:
    """The edit that shows others an entry which one person could read until now.

    Its author wrote what it held for nobody else, and may have forgotten about
    it. So others get what this save says and what is made from that, as in a
    new entry, and nothing else. The author hears what was left out.
    """
    if "content" in entity.unnamed:
        raise WriteRefusedError(
            "Others can read this entry from now on, and what it says was written for you alone. "
            "Send the content that they are to read as well."
        )
    named = _attributes(_entity_record(entity, group_id=group_id, named_only=True)).keys()
    named -= entity.unnamed
    if named & _PARENT_KEYS:
        named |= _PARENT_KEYS
    record = _entity_record(
        entity.model_copy(update={"metadata": {"retrieval_keys": None, **entity.metadata}}),
        group_id=group_id,
    )
    record["created_at"] = stored.created_at
    before = {**stored.metadata, "description": stored.description}
    if description_is_filled_in(stored):
        del before["description"]
    for key in _NOBODYS_WORDS & before.keys():
        del before[key]
    unnamed = {key: value for key, value in before.items() if key not in named}
    progress = await _progress(entity, unnamed, read)
    attributes = {
        # A legacy metadata snapshot goes, and some of what stays is only in there.
        **{key: before[key] for key in _KEPT_FOR_OTHERS & (before.keys() - row.keys())},
        **dict.fromkeys({*row, *PROMOTED_COLUMNS} - _KEPT_FOR_OTHERS),
        **_attributes(record),
        **progress,
        **text_change(stored, _texts_of(entity)),
    }
    record |= {key: progress[key] for key in PROMOTED_COLUMNS if key in progress}
    left_out = {
        _STRUCTURE_ARGUMENTS.get(key, key): value
        for key, value in unnamed.items()
        if value not in (None, "", [], {})
        and key not in _KEPT_FOR_OTHERS
        and attributes.get(key) != value
    }
    return _Edit({**record, "attributes": attributes}, left_out)
