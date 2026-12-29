"""Entity persistence, metadata healing, and write serialization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.backends.surreal.connection import _is_transient_connection_error
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM, render_surreal_compatible_sql
from sibyl_core.backends.surreal.schema_source_witness import (
    SOURCE_STATE_WRITE_WITNESS,
    advance_graph_state,
)
from sibyl_core.backends.surreal.schema_version import SurrealExecute
from sibyl_core.backends.surreal.vector_upserts import rows_and_vectors
from sibyl_core.embeddings.provenance import (
    EMBEDDING_STAMP_KEY,
    vector_identity_differs_predicate,
)
from sibyl_core.embeddings.providers import entity_embedding_text
from sibyl_core.errors import EntityNotFoundError, OutdatedEvidenceError, WriteRefusedError
from sibyl_core.memory_pipeline.retrieval_keys import coerce_retrieval_keys
from sibyl_core.memory_pipeline.structure import PROBE_RECEIPT_METADATA_KEYS
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import MAX_TITLE_LENGTH
from sibyl_core.services.bookkeeping import ENTITY_BOOKKEEPING
from sibyl_core.services.graph_client import (
    SurrealGraphClient,
    mark_graph_schema_dirty,
    prepare_graph_schema,
)
from sibyl_core.services.graph_common import (
    SurrealRecord,
    parsed_json,
)
from sibyl_core.services.graph_common import (
    normalize_graph_records as normalize_records,
)
from sibyl_core.services.graph_common import (
    select_one as _select_one,
)
from sibyl_core.services.graph_records import (
    _entity_metadata,
    _first_content,
    _jsonable,
    _metadata_datetime,
    _metadata_int,
    _metadata_optional_int,
    _metadata_str,
    _metadata_str_list,
    _snapshot_without_owned_keys,
    entity_from_surreal_row,
)
from sibyl_core.services.graph_task_notes import insert_where_they_belong

# Work-item models invert the usual relationship between the two text columns:
# their ``set_entity_fields`` validators seed ``content`` FROM ``description``
# at construction, so ``description`` is the authored text and ``content`` is
# its mirror. Everywhere else ``content`` is authored and ``description`` is a
# derived blurb, which is why the mirror is type-scoped rather than universal.
_CONTENT_MIRRORS_DESCRIPTION_TYPES = (
    EntityType.TASK.value,
    EntityType.PROJECT.value,
    EntityType.EPIC.value,
    EntityType.TEAM.value,
    EntityType.MILESTONE.value,
)

# What the summary column of a stored entity says, as `_entity_record` writes it.
ENTITY_SUMMARY = """(IF description != NONE AND description != '' THEN
    string::slice(description, 0, 500) ELSE name END)"""

# Mirrors MAX_CONTENT_LENGTH in tools/helpers.py and EntityCreate.content in the
# API schema. Declared in three places and, until now, enforced in two.
MAX_ENTITY_CONTENT_CHARS = 50_000
CLEAR_MEMORY_SCOPE = "__clear_memory_scope__"
# Every value that means "remove this key" rather than "set it to this". A plain
# None is the usual spelling; a promoted column cannot use it, because Surreal
# reads an absent key and a null one as the same NONE and the upsert's
# preserve-on-absence would keep the old value, so those carry a sentinel the
# statement converts. Anything that teaches the write path a new way to say
# "clear" belongs here, or the snapshot fold stops recognizing it as a removal.
CLEAR_SENTINEL_VALUES = frozenset({CLEAR_MEMORY_SCOPE})
# Bounded because contention on one row is the signal, not something to wait out:
# a row this contended is being rewritten anyway, and looping forever inside a
# write path would hold the caller's own write open indefinitely.
_MAX_SNAPSHOT_HEAL_ATTEMPTS = 5


def _pending_upsert_entries(key: str) -> str:
    """An insert may add pending owners; only a fenced update may clear them."""
    return """
        IF attributes.@key@ OR $input.attributes.@key@ {
            [["@key@", object::from_entries(array::concat(
                IF type::is::object(attributes.@key@) {
                    object::entries(attributes.@key@)
                } ELSE IF attributes.@key@ { [["unknown", true]] } ELSE { [] },
                IF type::is::object($input.attributes.@key@) {
                    object::entries($input.attributes.@key@)
                } ELSE IF $input.attributes.@key@ { [["unknown", true]] } ELSE { [] }
            ))]]
        } ELSE { [] }
    """.replace("@key@", key)


# What a write leaves as the row has it: its own copy comes from an earlier read,
# or from none. updated_at is the edit's own, and a stamp goes with its vector.
_KEPT_AS_STORED = sorted(ENTITY_BOOKKEEPING - {"embedding_metadata", "updated_at"})


# Columns that repeat an attribute, for lists to filter on.
PROMOTED_COLUMNS = (
    "project_id",
    "epic_id",
    "parent_task_id",
    "task_id",
    "status",
    "priority",
    "complexity",
    "feature",
    "tags",
)


def _promoted_column(key: str) -> str:
    """Move a promoted column the way the upsert moves its attribute.

    A key the write leaves out keeps the stored value, and one written as None
    clears it. Lists filter on the column and reads show the attribute, so a
    column that blanked while its attribute stayed put hid the row from lists.
    """
    return f"""{key} = $input.{key} ?? (
        IF '{key}' IN object::keys($input.attributes) {{ NONE }} ELSE {{ {key} }}
    )"""


# A stored row can hold a summary that the write doesn't bring. The vector that
# the write made describes less than such a row says, so the row doesn't take it.
_TAKES_THE_NEW_VECTOR = """$vectors[$input.uuid] != NONE
            AND ('summary' IN object::keys($input.attributes)
                OR (attributes.summary ?? '') = '')"""
_ENTITY_BULK_UPSERT_QUERY = f"""
{rows_and_vectors("name_embedding")}
LET $written = (INSERT INTO entity $placed ON DUPLICATE KEY UPDATE
    -- First, while the row still has its old text: a write that brings it no
    -- vector leaves the stored one for as long as it describes the text.
    name_embedding = IF {_TAKES_THE_NEW_VECTOR}
        {{ $vectors[$input.uuid] }}
        ELSE IF entity_type = $input.entity_type AND name = $input.name
            AND (description ?? '') = $input.description
            AND (content ?? '') = $input.content
            AND ('summary' NOT IN object::keys($input.attributes)
                OR (attributes.summary ?? '') = ($input.attributes.summary ?? ''))
        {{ name_embedding }} ELSE {{ NONE }},
    uuid = $input.uuid,
    name = $input.name,
    entity_type = $input.entity_type,
    summary = $input.summary,
    description = $input.description,
    content = $input.content,
    labels = $input.labels,
    -- Absence means "this write does not speak to that key", the same rule
    -- memory_scope and retrieval_keys below already spell out for themselves.
    -- Assigning the input bag wholesale made every write a full replace, so a
    -- reprojection or restore that rebuilt an Entity from partial knowledge
    -- silently dropped every key it had never heard of; three fields were
    -- rescued from that one at a time, after each one lost data in production.
    -- Merging generalizes the rescue to the whole bag, and it is order-free:
    -- two writers touching disjoint keys both land whichever way they race.
    -- Removing a key is the update path's job, where writing it as NONE clears
    -- the slot and no later write puts it back.
    -- Bookkeeping goes the other way: a write fills in only what the row lacks.
    -- It can still take off a probe receipt, which is about the text it replaces.
    attributes = object::from_entries(array::concat(
        object::entries($input.attributes),
        object::entries(attributes ?? {{}}),
        object::entries($input.attributes).filter(|$entry| $entry[0] NOT IN {_KEPT_AS_STORED}
            OR ($entry[0] IN {list(PROBE_RECEIPT_METADATA_KEYS)} AND !$entry[1])),
        IF name_embedding != NONE AND !({_TAKES_THE_NEW_VECTOR}) {{
            [["embedding_metadata", attributes.embedding_metadata]]
        }} ELSE {{ [] }},
        {_pending_upsert_entries("lifecycle_reconciliation_pending")},
        {_pending_upsert_entries("source_validation_pending")}
    )),
    attributes.memory_scope = IF $input.memory_scope = '{CLEAR_MEMORY_SCOPE}' {{ NONE }}
        ELSE {{ $input.memory_scope ?? memory_scope }},
    attributes.last_recalled_at = last_recalled_at,
    attributes.last_used_at = last_used_at,
    attributes.retrieval_count = retrieval_count,
    attributes.citation_count = citation_count,
    attributes.misled_count = misled_count,
    group_id = $input.group_id,
    created_at = $input.created_at,
    updated_at = $input.updated_at,
    created_by = created_by ?? $input.created_by,
    modified_by = $input.modified_by ?? modified_by,
    revision = (revision ?? 0) + 1,
    {", ".join(map(_promoted_column, PROMOTED_COLUMNS))},
    -- Absent means "this write does not speak to scope", which is the common
    -- case: a write is a full replace and most callers rebuild an Entity
    -- without carrying the scope forward. Overwriting on absence let any
    -- reprojection or restore silently unscope a private row, which opens it to
    -- its project. A caller that means "no scope" sends CLEAR_MEMORY_SCOPE.
    memory_scope = IF $input.memory_scope = '{CLEAR_MEMORY_SCOPE}' {{ NONE }}
        ELSE {{ $input.memory_scope ?? memory_scope }},
    -- Same absence rule as memory_scope, for the same reason: a write is a full
    -- replace, and a reprojection or restore that rebuilds an Entity without
    -- the keys must not strip the writer's exact-match declaration off the row.
    retrieval_keys = $input.retrieval_keys ?? retrieval_keys,
    retrieval_keys_normalized = $input.retrieval_keys_normalized ?? retrieval_keys_normalized);
"""


def entity_upsert(stored: str, *, url: str) -> str:
    """The statements that store `$rows` and bind `$written`, the rows they leave.

    `stored` is an expression for the uuids among them that have a row.
    """
    query = render_surreal_compatible_sql(_ENTITY_BULK_UPSERT_QUERY, url=url)
    return f"LET $stored = {stored};{query}"


# Only a row that is new. The embedded engine doesn't stop at a uuid that is taken:
# it says that it ignored the row, and stores it a second time.
_INSERT_ENTITY_IF_ABSENT = """
LET $written = IF array::len(SELECT VALUE id FROM entity WHERE uuid = $uuid) = 0
    THEN (INSERT IGNORE INTO entity $rows) ELSE [] END;
"""

# Stops a block that stores what was made from an entry once the row that was read is
# gone. A delete of the entry writes the same row of `source_states`. So when the two
# run at the same time, one of them runs again and sees what the other did. An entry
# without such a row gets the one that the backfill would give it.
_WHILE_SOURCE_IS_STORED = (
    """
LET $source = (SELECT uuid, group_id, revision FROM $made_from)[0];
IF $source = NONE { RETURN [{ source_gone: true }]; };
LET $source_state = type::record(string::concat('source_states:',
    crypto::sha256(type::string([$source.group_id, 'graph_entity', $source.uuid]))));
IF record::exists($source_state) = false {
    CREATE $source_state SET organization_id = $source.group_id, source_id = $source.uuid,
        source_kind = 'graph_entity', generation = 1, revision = $source.revision, deleted = false;
};
LET $source_states_to_fence = [{ id: $source_state }];
"""
    + SOURCE_STATE_WRITE_WITNESS
)


def _enforce_entity_content_limit(entities: Sequence[Entity]) -> None:
    """Refuse to store a body past the cap every other layer already declares.

    EntityCreate.content and the add tool both cap content at 50,000
    characters, but anything constructing an Entity directly reached the table
    without passing either, so the limit was advisory. The live graph holds a
    520KB pasted terminal transcript as a result.

    Rejecting rather than truncating is the point: a silently shortened body is
    indistinguishable from a short one, and the cost of an outsized row is not
    just storage. Its embedding is computed over text the embedder may itself
    truncate without saying so, and BM25 length normalization is skewed by
    outliers, which the A1 work identified as the mechanism behind selection
    dilution -- one half-megabyte row can distort ranking corpus-wide.

    Deliberately not enforced in ``_entity_record``: migrations reshape rows
    that already exist, including legacy oversized ones, and must stay able to
    move them.
    """
    oversized = [
        f"{entity.id} ({len(entity.content or ''):,} chars)"
        for entity in entities
        if len(entity.content or "") > MAX_ENTITY_CONTENT_CHARS
    ]
    if oversized:
        msg = (
            f"entity content exceeds the {MAX_ENTITY_CONTENT_CHARS:,} character "
            f"limit: {', '.join(oversized)}. Split the body or store it as a "
            f"document rather than a single entity."
        )
        raise WriteRefusedError(msg)


def titles_over_limit(*titles: object) -> list[object]:
    return [title for title in titles if len(str(title or "")) > MAX_TITLE_LENGTH]


def enforce_title_limit(*titles: object) -> None:
    """Refuse a title that is too long for a task. Other entities can have any."""
    if too_long := titles_over_limit(*titles):
        raise WriteRefusedError(
            f"Title exceeds {MAX_TITLE_LENGTH} characters, the limit for a task. "
            f"It has {len(str(too_long[0])):,}."
        )


def _enforce_entity_limits(entities: Sequence[Entity]) -> None:
    _enforce_entity_content_limit(entities)
    for entity in entities:
        if entity.entity_type == EntityType.TASK:
            title = getattr(entity, "title", None) or (entity.metadata or {}).get("title")
            enforce_title_limit(entity.name, title)


async def entries_of_texts(
    client: SurrealGraphClient, raw_memory_ids: Sequence[str], *, group_id: str
) -> dict[str, tuple[str, ...]]:
    """The IDs of the entries that have each of these captures for their text."""
    lookup, clumps = clumped(
        "SELECT uuid, attributes.raw_memory_id AS raw_memory_id "
        "FROM entity WITH INDEX idx_entity_raw_memory "
        "WHERE attributes.raw_memory_id IN $raw_memory_ids AND group_id = $group_id",
        "raw_memory_ids",
        raw_memory_ids,
    )
    if not clumps:
        return {}
    rows = normalize_records(
        await client.execute_query(f"RETURN {lookup};", group_id=group_id, **clumps)
    )
    entries: dict[str, tuple[str, ...]] = {}
    for row in rows:
        text = str(row["raw_memory_id"])
        entries[text] = (*entries.get(text, ()), str(row["uuid"]))
    return entries


async def _replace_entity(
    client: SurrealGraphClient,
    entity: Entity,
    *,
    group_id: str,
    made_from: Entity | None = None,
) -> SurrealRecord:
    _enforce_entity_limits([entity])
    record = _entity_record(entity, group_id=group_id)
    await heal_entity_metadata_snapshots(client, [record], group_id=group_id)
    try:
        result = await _execute_replace_entities_with_schema_retry(client, [record], made_from)
    except Exception as exc:
        if not _is_transient_connection_error(exc):
            raise
        mark_graph_schema_dirty(client.group_id)
        await prepare_graph_schema(client)
        result = await _execute_replace_entities_with_schema_retry(client, [record], made_from)
    rows = normalize_records(result)
    if made_from is not None and rows and "source_gone" in rows[0]:
        raise EntityNotFoundError(made_from.entity_type.value, made_from.id)
    if rows:
        return rows[0]
    stored = await _select_one(
        client, "SELECT * FROM entity WHERE uuid = $uuid LIMIT 1;", uuid=entity.id
    )
    if stored is None:
        raise RuntimeError(f"failed to persist entity {entity.id}")
    return stored


async def _insert_entity_if_absent(
    client: SurrealGraphClient | None,
    entity: Entity,
    *,
    group_id: str,
    derivation: Mapping[str, object] | None = None,
    execute_query: SurrealExecute | None = None,
) -> tuple[SurrealRecord, bool]:
    """Arbitrate creation by physical record ID without rewriting a retry."""
    if execute_query is None:
        if client is None:
            raise ValueError("graph insertion requires an executor")
        execute_query = client.execute_query
    elif derivation is None:
        raise ValueError("explicit insertion requires a typed derivation")
    _enforce_entity_limits([entity])
    record = _entity_record(entity, group_id=group_id)
    record["id"] = entity.id
    if derivation is not None:
        record["derivation_required"] = True
        from sibyl_core.services.graph_derivations import graph_target_digest

        association = dict(derivation)
        if (
            association.get("organization_id") != group_id
            or association.get("target_id") != entity.id
            or association.get("target_kind") != "graph_entity"
        ):
            raise ValueError("derivation does not match graph target")
        published = entity_from_surreal_row(record)
        association["body_sha256"] = graph_target_digest(published)
        result = normalize_records(
            await execute_query(
                f"RETURN {{ {_INSERT_ENTITY_IF_ABSENT}"
                """
                IF array::len($written) > 0 {
                    CREATE memory_derivations CONTENT $association;
                    RETURN {row: $written[0], created: true};
                };
                LET $existing = (SELECT * FROM memory_derivations WHERE organization_id=$org
                    AND target_kind='graph_entity' AND target_id=$uuid LIMIT 1)[0];
                RETURN {row: (SELECT * FROM entity WHERE uuid=$uuid LIMIT 1)[0], created: false, association: $existing};
            };""",
                rows=[record],
                association=association,
                org=group_id,
                uuid=entity.id,
            )
        )
        stored = result[0].get("row") if len(result) == 1 else None
        if not isinstance(stored, dict):
            raise RuntimeError("graph derivation publication returned no target")
        created = result[0]["created"] is True
        if not created:
            from sibyl_core.services.memory_derivations import observation_from_record

            # Its authority stays the one it was published with, also when the author
            # has joined or left a project since.
            existing = result[0].get("association")
            if not isinstance(existing, dict) or (
                existing.get("principal_id") != association.get("principal_id")
            ):
                raise ValueError("graph derivation replay mismatch")
            # An entry that was edited since is still the one that was published, but one
            # that is closed can't stand for it. The caller compares its identity, which
            # has the readers.
            now = entity_from_surreal_row(stored)
            proven = existing.get("body_sha256") == graph_target_digest(now)
            if existing.get("active") is not True or not proven:
                raise OutdatedEvidenceError(f"{entity.id} isn't shown any more")
            saved_observations = existing.get("observations")
            expected_observations = association.get("observations")
            if not isinstance(saved_observations, list) or not isinstance(
                expected_observations, list
            ):
                raise ValueError("graph derivation replay mismatch")
            saved = [observation_from_record(record) for record in saved_observations]
            expected = [observation_from_record(record) for record in expected_observations]
            if any(
                before.source == now.source and before.generation < now.generation
                for before in saved
                for now in expected
            ):
                raise OutdatedEvidenceError(f"{entity.id} was made from an earlier state")
            if len(saved) != len(expected) or any(
                not before.same_evidence(now) for before, now in zip(saved, expected, strict=True)
            ):
                raise ValueError("graph derivation replay mismatch")
        return stored, created
    try:
        result = await _insert_rows(
            execute_query, _INSERT_ENTITY_IF_ABSENT, [record], uuid=entity.id
        )
    except Exception as exc:
        if not _is_legacy_updated_at_string_schema_error(exc):
            raise
        result = await _insert_rows(
            execute_query,
            _INSERT_ENTITY_IF_ABSENT,
            _records_with_legacy_updated_at_strings([record]),
            uuid=entity.id,
        )
    rows = normalize_records(result)
    if rows:
        return rows[0], True
    assert client is not None
    stored = await _select_one(
        client,
        "SELECT * FROM entity WHERE uuid = $uuid LIMIT 1;",
        uuid=entity.id,
    )
    if stored is None:
        raise RuntimeError(f"failed to insert or find entity {entity.id}")
    return stored, False


async def _replace_entities_bulk(
    client: SurrealGraphClient,
    entities: Sequence[Entity],
    *,
    group_id: str,
    projection_source=None,
) -> list[SurrealRecord]:
    _enforce_entity_limits(entities)
    records = [_entity_record(entity, group_id=group_id) for entity in entities]
    if not records:
        return []
    await heal_entity_metadata_snapshots(client, records, group_id=group_id)
    if projection_source is not None:
        return await _replace_projected_entities(
            client, records, group_id=group_id, projection_source=projection_source
        )
    try:
        result = await _execute_replace_entities_with_schema_retry(client, records)
    except Exception as exc:
        if not _is_transient_connection_error(exc):
            raise
        mark_graph_schema_dirty(client.group_id)
        await prepare_graph_schema(client)
        result = await _execute_replace_entities_with_schema_retry(client, records)
    return normalize_records(result)


async def heal_entity_metadata_snapshots(
    client: SurrealGraphClient,
    records: Sequence[SurrealRecord],
    *,
    group_id: str,
) -> None:
    """Normalize any pre-flattening row these records are about to overwrite.

    Every path that writes entity rows calls this first, including the
    migrations, which write rows with a query of their own. They clear keys on
    rollback, so they are the ones that most need it.
    """
    await _heal_metadata_snapshots_for_write(
        client,
        {
            uuid: attributes
            for record in records
            if (uuid := str(record.get("uuid") or ""))
            and isinstance(attributes := record.get("attributes"), Mapping)
        },
        group_id=group_id,
    )


async def _heal_metadata_snapshots_for_write(
    client: SurrealGraphClient,
    payloads: Mapping[str, Mapping[str, object]],
    *,
    group_id: str,
) -> None:
    """Fold a pre-flattening row's snapshot into its flattened bag, before the write.

    A row written before the flattened bag existed carries its metadata only as
    the JSON snapshot, so the read merges one where it finds one. That merge is
    also how a removal gets undone: Surreal drops a field written as NONE, and
    the snapshot then answers for the empty slot, so a write that clears a key
    on such a row reads back unchanged.

    Clearing the snapshot alone would delete whatever lives only inside it, and
    SurrealQL cannot parse JSON (``type::object``, ``parse::json``, and the
    object cast all reject a string), so the fold cannot be expressed inside the
    caller's statement.

    It runs as its own fenced write beforehand instead. That ordering is what
    makes it safe: folding the snapshot down and dropping it changes nothing a
    reader can observe, since those values are exactly what the read was already
    merging, so no window between this and the caller's write can show anything
    new. What the caller's write then finds is an ordinary flattened row, where
    a removal is just a removal.

    Only a write that clears something can be undone by a snapshot, so only
    those rows are probed, and ordinary writes cost nothing.
    """
    uuids = [uuid for uuid, payload in payloads.items() if uuid and _clears_a_key(payload)]
    if not uuids:
        return
    carriers = await _rows_with_metadata_snapshots(client, uuids, group_id=group_id)
    for uuid in carriers:
        await _heal_one_metadata_snapshot(client, uuid, group_id=group_id)


def _clears_a_key(payload: Mapping[str, object]) -> bool:
    """Whether this payload removes a key rather than only setting keys.

    Both spellings count. Most removals are a plain None, but a column promoted
    out of the bag cannot say it that way: an absent key and a null one are the
    same value to Surreal, and both mean "this write does not speak to it", so
    those keys carry a sentinel the upsert turns into NONE. A probe that only
    knew about None saw the sentinel as an ordinary string and skipped the row.
    """
    return any(
        value is None or (isinstance(value, str) and value in CLEAR_SENTINEL_VALUES)
        for value in payload.values()
    )


async def _heal_one_metadata_snapshot(
    client: SurrealGraphClient,
    uuid: str,
    *,
    group_id: str,
) -> None:
    """Fold one row's snapshot into its flattened bag under an optimistic fence.

    Read, fold, write is not atomic, and the values being written are by
    definition stale: they came off a snapshot of the row's pre-flattening past.
    Without a fence a writer landing between the read and the write had its
    newer value overwritten by that stale one. Every real writer bumps
    ``revision``, so the write refuses to land unless the row is still the one
    that was read, and a refusal means re-reading and folding again, by which
    point the newer value sits in the flattened bag and is no longer folded at
    all.

    A usage stamp is not a real writer: it adds or raises recall keys without
    touching ``revision``, so the fence cannot see it. The fold covers that
    window itself by only ever filling slots that are still empty when the
    write lands. Existing keys win, so a stamp that arrived after the read
    survives the fold, and the fold still needs nothing from the stamp.
    """
    for _ in range(_MAX_SNAPSHOT_HEAL_ATTEMPTS):
        row = await _select_one(
            client,
            """
            SELECT uuid, revision, attributes
            FROM entity
            WHERE group_id = $group_id AND uuid = $uuid
            LIMIT 1;
            """,
            group_id=group_id,
            uuid=uuid,
        )
        if row is None:
            return
        attributes = row.get("attributes")
        if not isinstance(attributes, Mapping):
            return
        snapshot = _parsed_metadata_snapshot(attributes.get("metadata"))
        if snapshot is None:
            return
        patch: dict[str, object] = {
            key: value
            for key, value in _snapshot_without_owned_keys(snapshot).items()
            if key not in attributes
        }
        # The stored bag is concatenated after the patch, so a key that exists
        # when the write lands keeps its stored value; the snapshot then goes
        # the same way any other removal drops a key.
        applied = normalize_records(
            await client.execute_query(
                """
                UPDATE entity SET
                    attributes = object::from_entries(array::concat(
                        object::entries($patch),
                        object::entries(attributes ?? {})
                    )),
                    attributes.metadata = NONE
                WHERE group_id = $group_id
                    AND uuid = $uuid
                    AND revision = $seen_revision
                RETURN AFTER;
                """,
                group_id=group_id,
                uuid=uuid,
                patch=patch,
                seen_revision=row.get("revision"),
            )
        )
        if applied:
            return
    raise RuntimeError(
        f"metadata snapshot for {uuid} could not be folded under contention "
        f"after {_MAX_SNAPSHOT_HEAL_ATTEMPTS} attempts; the write was not attempted"
    )


async def _rows_with_metadata_snapshots(
    client: SurrealGraphClient,
    uuids: Sequence[str],
    *,
    group_id: str,
) -> dict[str, tuple[Mapping[str, object], dict[str, object]]]:
    """The rows among ``uuids`` still carrying a JSON metadata snapshot.

    Probed in two passes because the first one is the one that always runs: it
    projects the snapshot field alone, so the common answer (nobody has one)
    costs a handful of indexed lookups returning almost nothing. Only a row that
    really is pre-flattening pays for its full attributes bag, and only until it
    is healed.
    """
    # Clumps of at most 32 uuids, each a client param, stay on the unique
    # index on every version; a closure argument as the operand is unknown when
    # 4.0 plans the statement, so each lookup scanned the table. The group
    # guard is applied to the returned rows (uuid is unique table-wide).
    probe, probe_clumps = clumped(
        "SELECT uuid, group_id, attributes.metadata AS snapshot FROM entity WHERE uuid IN $uuids",
        "uuids",
        uuids,
    )
    probed = {
        str(row.get("uuid") or ""): row
        for row in normalize_records(await client.execute_query(f"RETURN {probe};", **probe_clumps))
    }
    carriers = [
        uuid
        for uuid in dict.fromkeys(uuids)
        if (row := probed.get(uuid)) is not None
        and str(row.get("group_id") or "") == group_id
        and _parsed_metadata_snapshot(row.get("snapshot")) is not None
    ]
    if not carriers:
        return {}
    hydrate, hydrate_clumps = clumped(
        "SELECT uuid, group_id, attributes FROM entity WHERE uuid IN $uuids", "uuids", carriers
    )
    hydrated = normalize_records(await client.execute_query(f"RETURN {hydrate};", **hydrate_clumps))
    resolved: dict[str, tuple[Mapping[str, object], dict[str, object]]] = {}
    for row in hydrated:
        uuid = str(row.get("uuid") or "")
        attributes = row.get("attributes")
        if not uuid or str(row.get("group_id") or "") != group_id:
            continue
        if not isinstance(attributes, Mapping):
            continue
        snapshot = _parsed_metadata_snapshot(attributes.get("metadata"))
        if snapshot is None:
            continue
        resolved[uuid] = (attributes, snapshot)
    return resolved


def _parsed_metadata_snapshot(raw: object) -> dict[str, object] | None:
    if isinstance(raw, str):
        parsed = parsed_json(raw)
        return parsed if isinstance(parsed, dict) else None
    if isinstance(raw, Mapping):
        return {str(key): value for key, value in raw.items()}
    return None


_ENTITY_EMBEDDING_BACKFILL_TARGETS = (
    "SELECT VALUE id FROM entity WHERE group_id = $group_id AND uuid IN $uuids"
)
# Only the vector and its stamp move, as in the embedding sweep: a backfill is
# not an edit, so it leaves the revision a client may be about to name.
# SurrealDB copies a parameter each time that a row names it, so the vectors have
# one of their own, which the comparisons leave alone.
_ENTITY_EMBEDDING_BACKFILL_ASSIGNMENTS = f"""
SET
    name_embedding = <array<float, {EMBEDDING_DIM}>>$vectors_by_uuid[uuid],
    attributes.embedding_metadata = $rows_by_uuid[uuid].embedding_metadata
WHERE group_id = $group_id
  AND entity_type = $rows_by_uuid[uuid].entity_type
  AND name = $rows_by_uuid[uuid].name
  AND description = $rows_by_uuid[uuid].description
  AND content = $rows_by_uuid[uuid].content
  AND (attributes.summary ?? '') = $rows_by_uuid[uuid].summary
RETURN uuid;
"""


async def _complete_embedding_manifest(
    client: SurrealGraphClient,
    expected: Entity,
    *,
    group_id: str,
    embedding_metadata: Mapping[str, object],
    complete: bool,
    operational_source: OperationalProjectionSource | None = None,
    embedding_pending: bool = False,
) -> str:
    """Fence completion against the current inventory and embedding coverage."""
    source_prefix = ""
    source_parameters: dict[str, object] = {}
    if embedding_pending and operational_source is None:
        raise ValueError("pending completion requires a retained operational source")
    if operational_source is not None:
        from sibyl_core.services.operational_relationships import (
            OPERATIONAL_SNAPSHOT_WRITE_WITNESS,
            _snapshot,
            operational_relationship_inventory_current,
            snapshot_statement,
        )
        from sibyl_core.services.source_observations import SourceUnavailableError

        if operational_source.observation.source.organization_id != group_id:
            raise SourceUnavailableError()
        projection = await operational_source.projection()
        supporting_ids = sorted(
            set(expected.metadata["expected_entity_ids"])
            | {
                endpoint
                for edge in projection.relationships
                for endpoint in (edge.source_id, edge.target_id)
            }
        )
        snapshot = await _snapshot(
            client,
            organization_id=group_id,
            ids=supporting_ids,
            relationship_ids=expected.metadata["expected_relationship_ids"],
        )
        if not await operational_relationship_inventory_current(operational_source, snapshot):
            raise SourceUnavailableError()
        from sibyl_core.services.graph_derivations import graph_target_digest
        from sibyl_core.services.graph_records import entity_from_surreal_row
        from sibyl_core.services.memory_derivations import observation_from_record

        desired = {entity.id: entity for entity in projection.entities}
        targets = [row for row in snapshot["targets"] if row["uuid"] in desired]
        associations = {row["target_id"]: row for row in snapshot["associations"]}
        if {row["uuid"] for row in targets} != set(desired):
            raise SourceUnavailableError()
        for row in targets:
            binding = associations.get(row["uuid"])
            actual = entity_from_surreal_row(row)
            expected_entity = entity_from_surreal_row(
                _entity_record(desired[row["uuid"]], group_id=group_id)
            )
            observations = binding.get("observations") if isinstance(binding, dict) else None
            if (
                row.get("derivation_required") is not True
                or actual.created_by != operational_source.creator_id
                or graph_target_digest(actual) != graph_target_digest(expected_entity)
                or not isinstance(binding, dict)
                or binding.get("active") is not True
                or binding.get("body_sha256") != graph_target_digest(actual)
                or binding.get("principal_id") != operational_source.authority.principal_id
                or binding.get("authority_ceiling")
                != operational_source.authority.ceiling_metadata()
                or not isinstance(observations, list)
                or len(observations) != 1
                or not observation_from_record(observations[0]).same_evidence(
                    operational_source.observation
                )
            ):
                raise SourceUnavailableError()
        fence, lookups = snapshot_statement(
            group_id, supporting_ids, expected.metadata["expected_relationship_ids"]
        )
        source_prefix = (
            fence
            + """
            IF $operational_snapshot_fingerprint != $operational_fingerprint {
                THROW 'operational inventory changed before completion';
            };
        """
            + OPERATIONAL_SNAPSHOT_WRITE_WITNESS
        )
        source_parameters = {
            "org": group_id,
            **lookups,
            "operational_fingerprint": snapshot["fingerprint"],
        }
        await operational_source.current()
    expected_ids = list(dict.fromkeys(expected.metadata["expected_entity_ids"]))
    # Read whatever their group, so a source another group owns stays incomplete.
    expected_sources, expected_lookups = clumped(
        "SELECT uuid, group_id, entity_type, name_embedding,"
        " attributes.embedding_metadata AS embedding_metadata FROM entity"
        " WHERE uuid IN $expected_source_ids",
        "expected_source_ids",
        expected_ids,
    )
    rows = normalize_records(
        await client.execute_query(
            """
            RETURN {
                __OPERATIONAL_SNAPSHOT__
                LET $manifest = (SELECT * FROM entity
                    WHERE group_id = $group_id AND uuid = $uuid LIMIT 1)[0];
                IF $manifest = NONE { RETURN {state: 'missing'}; };
                IF $manifest.entity_type != 'artifact'
                    OR $manifest.attributes.projection_kind != 'manifest'
                    OR $manifest.attributes.operational_source_id != $expected.operational_source_id
                    OR $manifest.attributes.operational_schema_version != $expected.operational_schema_version
                    OR $manifest.attributes.operational_content_hash != $expected.operational_content_hash
                    OR $manifest.attributes.project_id != $expected.project_id
                    OR ($operational = false AND $manifest.attributes.expected_entity_ids != $expected.expected_entity_ids)
                    OR ($operational = false AND $manifest.attributes.expected_relationship_ids != $expected.expected_relationship_ids)
                    OR ($manifest.attributes.operational_projection_state NOT IN ['embedding_pending', 'complete']
                        AND NOT ($operational AND $manifest.attributes.operational_projection_state = 'pending'))
                { RETURN {state: 'stale'}; };
                LET $witnesses = $source_identities.map(|$identity|
                    type::record(string::concat('source_states:',
                        crypto::sha256(type::string($identity)))));
                LET $source_states_to_fence = SELECT * FROM $witnesses;
                IF array::len($source_states_to_fence) != array::len($witnesses)
                    OR array::len($source_states_to_fence.filter(|$state| $state.deleted != false)) > 0
                    { RETURN {state: 'incomplete'}; };
                LET $sources = __EXPECTED_SOURCES__;
                IF array::len($sources) != array::len($witnesses)
                    { RETURN {state: 'incomplete'}; };
                LET $missing = SELECT uuid FROM $sources WHERE group_id != $group_id
                    OR ($embedding_pending = false AND entity_type != 'artifact' AND (
                        name_embedding = NONE OR name_embedding = NULL
                        OR array::len(name_embedding ?? []) != $dimensions
                        OR embedding_metadata = NONE OR __SOURCE_STAMP_DIFFERS__));
                IF array::len($missing) > 0 { RETURN {state: 'incomplete'}; };
                IF $manifest.attributes.operational_projection_state = 'complete'
                    { RETURN {state: 'complete'}; };
                IF $embedding_pending AND $manifest.attributes.operational_projection_state = 'embedding_pending'
                    { RETURN {state: 'embedding_pending'}; };
                IF $complete = false { RETURN {state: 'ready'}; };
                __SOURCE_STATE_WRITE_WITNESS__
                UPDATE $manifest.id SET
                    attributes.operational_projection_state = IF $embedding_pending { 'embedding_pending' } ELSE { 'complete' },
                    attributes.expected_entity_ids = $expected.expected_entity_ids,
                    attributes.expected_relationship_ids = $expected.expected_relationship_ids,
                    revision = (revision ?? 0) + 1,
                    attributes.updated_at = time::now(), updated_at = time::now();
                RETURN {state: IF $embedding_pending { 'embedding_pending' } ELSE { 'completed' }};
            };
            """.replace("__SOURCE_STATE_WRITE_WITNESS__", SOURCE_STATE_WRITE_WITNESS)
            .replace(
                "__SOURCE_STAMP_DIFFERS__",
                vector_identity_differs_predicate("embedding_metadata", "embedding_metadata"),
            )
            .replace("__EXPECTED_SOURCES__", expected_sources)
            .replace("__OPERATIONAL_SNAPSHOT__", source_prefix),
            group_id=group_id,
            uuid=expected.id,
            expected=expected.metadata,
            dimensions=embedding_metadata["dimensions"],
            embedding_metadata=dict(embedding_metadata),
            complete=complete,
            operational=operational_source is not None,
            embedding_pending=embedding_pending,
            **source_parameters,
            **expected_lookups,
            source_identities=[[group_id, "graph_entity", identity] for identity in expected_ids],
        )
    )
    if len(rows) != 1 or not isinstance(rows[0].get("state"), str):
        raise RuntimeError("invalid embedding manifest completion result")
    if operational_source is not None:
        await operational_source.current()
    return str(rows[0]["state"])


async def _update_entity_embeddings_if_current(
    client: SurrealGraphClient,
    entities: Sequence[Entity],
    *,
    group_id: str,
    derivation_snapshot: Mapping[str, Any] | None = None,
) -> set[str]:
    """Write the vectors of the entities whose stored text is the text they have."""
    rows = [
        {
            "uuid": entity.id,
            "entity_type": entity.entity_type.value,
            "name": entity.name,
            "description": entity.description or "",
            "content": entity.content or "",
            "summary": str(entity.metadata.get("summary") or ""),
            "embedding_metadata": entity.metadata.get("embedding_metadata"),
        }
        for entity in entities
        if entity.embedding
    ]
    if not rows:
        return set()
    rows_by_uuid = {str(row["uuid"]): row for row in rows}
    targets, uuid_lookups = clumped(_ENTITY_EMBEDDING_BACKFILL_TARGETS, "uuids", list(rows_by_uuid))
    query = f"UPDATE {targets}{_ENTITY_EMBEDDING_BACKFILL_ASSIGNMENTS}"
    parameters: dict[str, object] = {}
    if derivation_snapshot is not None:
        from sibyl_core.services.operational_relationships import (
            _ENDPOINT_WRITE_WITNESS,
            snapshot_statement,
        )

        fence, lookups = snapshot_statement(
            group_id, [row["uuid"] for row in derivation_snapshot["targets"]], []
        )
        query = (
            "RETURN {"
            + fence
            + "IF $operational_snapshot_fingerprint != $expected_fingerprint { RETURN []; };"
            + _ENDPOINT_WRITE_WITNESS
            + "RETURN ("
            + query.strip().removesuffix(";")
            + "); };"
        )
        parameters = {
            "org": group_id,
            **lookups,
            "expected_fingerprint": derivation_snapshot["fingerprint"],
        }
    rows = normalize_records(
        await client.execute_query(
            # Each row is still addressed through idx_entity_uuid and fenced
            # atomically against its current text. Sending the batch as one
            # query keeps HNSW writes on one database request instead of
            # flooding every pool socket with an independent indexed UPDATE.
            query,
            group_id=group_id,
            **uuid_lookups,
            rows_by_uuid=rows_by_uuid,
            vectors_by_uuid={
                entity.id: entity.embedding for entity in entities if entity.embedding
            },
            **parameters,
        )
    )
    return {str(row["uuid"]) for row in rows if str(row.get("uuid") or "")}


async def _stamp_entities_owed_a_vector(
    client: SurrealGraphClient, entities: Sequence[Entity], *, group_id: str
) -> None:
    """Name the model on rows that hold neither a vector nor a stamp."""
    stamps = {
        entity.id: stamp
        for entity in entities
        if (stamp := entity.metadata.get("embedding_metadata"))
    }
    if not stamps:
        return
    targets, lookups = clumped(
        "SELECT VALUE id FROM entity WHERE uuid IN $uuids", "uuids", list(stamps)
    )
    await client.execute_query(
        f"""
        UPDATE {targets}
            SET attributes.embedding_metadata = $stamps[uuid]
            WHERE group_id = $group_id AND name_embedding = NONE
                AND attributes.embedding_metadata IN [NONE, NULL]
            RETURN NONE;
        """,
        group_id=group_id,
        stamps=stamps,
        **lookups,
    )


def _persisted_entity_embedding_text(entity: Entity) -> str:
    # Mirrors entity_from_surreal_row's read-side fallbacks; any divergence
    # makes the currency fence refuse rows that are byte-identical on disk.
    summary = entity.description[:500] if entity.description else entity.name
    persisted = entity.model_copy(
        update={
            "name": entity.name.strip(),
            "description": (entity.description or summary).strip(),
            "content": _first_content(entity.content, entity.metadata.get("content"), summary),
        }
    )
    return entity_embedding_text(persisted)


async def _execute_replace_entity_query(
    client: SurrealGraphClient,
    record: SurrealRecord,
) -> object:
    return await _execute_replace_entities_bulk_query(client, [record])


async def _execute_replace_entities_bulk_query(
    client: SurrealGraphClient,
    records: Sequence[SurrealRecord],
    made_from: Entity | None = None,
) -> object:
    written: list[SurrealRecord] = []
    for rows in _one_row_per_uuid(records):
        stored, lookups = clumped(
            "SELECT VALUE uuid FROM entity WHERE uuid IN $row_uuids",
            "row_uuids",
            [str(row["uuid"]) for row in rows],
        )
        upsert = entity_upsert(stored, url=client._url)
        if made_from is not None:
            upsert = _WHILE_SOURCE_IS_STORED + upsert
            lookups["made_from"] = made_from.observed_record
        result = await _insert_rows(client.execute_query, upsert, rows, **lookups)
        written.extend(normalize_records(result))
    return written


def _one_row_per_uuid(records: Sequence[SurrealRecord]) -> list[list[SurrealRecord]]:
    """The records in as few batches as it takes to have none meet another."""
    batches: list[dict[object, SurrealRecord]] = []
    for record in records:
        uuid = record["uuid"]
        batch = next((batch for batch in batches if uuid not in batch), None)
        if batch is None:
            batches.append(batch := {})
        batch[uuid] = record
    return [list(batch.values()) for batch in batches]


async def _insert_rows(
    execute_query: SurrealExecute, statements: str, records: Sequence[SurrealRecord], **lookups: Any
) -> object:
    async def insert(rows: list[SurrealRecord], guard: str, params: dict[str, Any]) -> object:
        query = f"RETURN {{ {guard} {statements} RETURN $written; }};"
        return await execute_query(query, rows=rows, **lookups, **params)

    return await insert_where_they_belong(records, insert)


async def _execute_replace_entities_with_schema_retry(
    client: SurrealGraphClient,
    records: Sequence[SurrealRecord],
    made_from: Entity | None = None,
) -> object:
    try:
        return await _execute_replace_entities_bulk_query(client, records, made_from)
    except Exception as exc:
        if not _is_legacy_updated_at_string_schema_error(exc):
            raise
        legacy_records = _records_with_legacy_updated_at_strings(records)
        return await _execute_replace_entities_bulk_query(client, legacy_records, made_from)


def _is_legacy_updated_at_string_schema_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "coerce value for field `updated_at`" in message and (
        "expected `none | string`" in message or "expected none | string" in message
    )


def _records_with_legacy_updated_at_strings(
    records: Sequence[SurrealRecord],
) -> list[SurrealRecord]:
    converted: list[SurrealRecord] = []
    for record in records:
        patched = dict(record)
        patched["updated_at"] = _legacy_updated_at_value(patched.get("updated_at"))
        attributes = patched.get("attributes")
        if isinstance(attributes, dict):
            patched_attributes = dict(attributes)
            patched_attributes["updated_at"] = _legacy_updated_at_value(
                patched_attributes.get("updated_at")
            )
            patched["attributes"] = patched_attributes
        converted.append(patched)
    return converted


def _legacy_updated_at_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _entity_record(
    entity: Entity,
    *,
    group_id: str,
    canonicalize_parent_task_id: bool = True,
    named_only: bool = False,
) -> SurrealRecord:
    metadata = _entity_metadata(entity, named_only=named_only)
    now = datetime.now(UTC)
    updated_at = _metadata_datetime(metadata.get("updated_at")) or entity.updated_at or now
    created_at = entity.created_at or now
    project_id = _metadata_str(metadata, "project_id")
    # Promoted from metadata like the other denormalized columns. The scope is
    # already stamped into attributes at capture; the column is what lets a
    # query filter on it and what makes its absence a fact rather than a guess.
    #
    # The upsert preserves the stored scope when this is None, because a write
    # is a full replace and most callers rebuild an Entity without carrying the
    # scope forward -- a reprojection or restore would otherwise silently
    # unscope a private row and open it to its project. A caller that
    # genuinely means "no scope" says so with CLEAR_MEMORY_SCOPE, which reaches
    # the query as a value and overwrites rather than being skipped.
    memory_scope = _metadata_str(metadata, "memory_scope")
    # The writer's exact-match declaration, promoted for the same reason the
    # scope is: only a column can carry the index the exact-match arm reads.
    # Coerced rather than validated here because this is the storage edge and a
    # single malformed key must not fail an otherwise valid write; the surfaces
    # that accept keys from a caller validate strictly instead.
    retrieval_keys = coerce_retrieval_keys(metadata.get("retrieval_keys"))
    # A key written as None means "remove it", the same as anywhere else in the
    # bag. Promotion would otherwise swallow that: the coercion returns None for
    # a removal and for a write that never mentioned keys alike, the columns get
    # skipped, and the upsert's preserve-on-absence keeps the retired key
    # exact-matching. Empty lists say the removal out loud in column form.
    clears_retrieval_keys = retrieval_keys is None and metadata.get("retrieval_keys", ...) is None
    epic_id = _metadata_str(metadata, "epic_id")
    parent_task_id = _metadata_str(metadata, "parent_task_id")
    if canonicalize_parent_task_id and not parent_task_id and entity.entity_type == EntityType.TASK:
        parent_task_id = epic_id
    task_id = _metadata_str(metadata, "task_id")
    status = _metadata_str(metadata, "status")
    priority = _metadata_str(metadata, "priority")
    complexity = _metadata_str(metadata, "complexity")
    feature = _metadata_str(metadata, "feature")
    tags = _metadata_str_list(metadata.get("tags"))
    last_recalled_at = _metadata_datetime(metadata.get("last_recalled_at"))
    last_used_at = _metadata_datetime(metadata.get("last_used_at"))
    retrieval_count = _metadata_optional_int(metadata.get("retrieval_count"))
    citation_count = _metadata_optional_int(metadata.get("citation_count"))
    misled_count = _metadata_optional_int(metadata.get("misled_count"))
    # No ``metadata`` snapshot beside the flattened bag. Both copies came from
    # this same dict, so the snapshot never held anything the flattened keys did
    # not, while an update merges into the flattened copy alone and cannot reach
    # a JSON string. That left the snapshot a frozen picture of pre-update state
    # whose only observable effect was resurrecting keys an update removed:
    # Surreal drops a field written as NONE, so removal empties the flattened
    # slot and the read then filled it back in from the stale picture.
    attributes: dict[str, object] = {
        **metadata,
        "description": entity.description or "",
        "updated_at": updated_at,
        "_direct_insert": True,
        "entity_type": entity.entity_type.value,
    }
    if entity.source_file or not named_only:
        attributes["source_file"] = entity.source_file or ""
    record: SurrealRecord = {
        "uuid": entity.id,
        "name": entity.name,
        "entity_type": entity.entity_type.value,
        "summary": entity.description[:500] if entity.description else entity.name,
        "description": entity.description or "",
        "content": entity.content or "",
        "labels": [entity.entity_type.value, "Entity"],
        "attributes": attributes,
        "group_id": group_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "created_by": entity.created_by,
        "modified_by": entity.modified_by,
        "revision": entity.revision,
        "project_id": project_id,
        "memory_scope": memory_scope,
        "epic_id": epic_id,
        "parent_task_id": parent_task_id,
        "task_id": task_id,
        "status": status,
        "priority": priority,
        "complexity": complexity,
        "feature": feature,
        "tags": tags,
        "name_embedding": entity.embedding,
    }
    # Absent rather than NONE when the entity declares no keys, so a namespace
    # that has not reached graph schema v18 still accepts an ordinary write.
    if retrieval_keys is not None:
        record["retrieval_keys"] = retrieval_keys[0]
        record["retrieval_keys_normalized"] = retrieval_keys[1]
    elif clears_retrieval_keys:
        record["retrieval_keys"] = []
        record["retrieval_keys_normalized"] = []
    if last_recalled_at is not None:
        record["last_recalled_at"] = last_recalled_at
    if last_used_at is not None:
        record["last_used_at"] = last_used_at
    if retrieval_count is not None:
        record["retrieval_count"] = retrieval_count
    if citation_count is not None:
        record["citation_count"] = citation_count
    if misled_count is not None:
        record["misled_count"] = misled_count
    return record


def _entity_update_patch(updates: Mapping[str, Any], *, updated_at: datetime) -> SurrealRecord:
    metadata_patch = _entity_update_metadata_patch(updates)
    attributes_patch: dict[str, object] = {
        **metadata_patch,
        "updated_at": updated_at,
        "_direct_insert": True,
    }
    patch: SurrealRecord = {
        "updated_at": updated_at,
        "attributes": attributes_patch,
    }

    name = updates.get("name") or updates.get("title")
    if name:
        patch["name"] = str(name)
    if "description" in updates:
        description = str(updates.get("description") or "")
        patch["description"] = description
        attributes_patch["description"] = description
    if "content" in updates:
        patch["content"] = str(updates.get("content") or "")
    if source_file := updates.get("source_file"):
        source_file_text = str(source_file)
        patch["source_file"] = source_file_text
        attributes_patch["source_file"] = source_file_text
    elif "source_file" in updates:
        patch["source_file"] = None
        attributes_patch["source_file"] = ""
    if modified_by := updates.get("modified_by"):
        patch["modified_by"] = str(modified_by)
    if "embedding" in updates:
        embedding = updates.get("embedding")
        patch["name_embedding"] = embedding if isinstance(embedding, list) else None

    for key in (
        "project_id",
        "memory_scope",
        "epic_id",
        "parent_task_id",
        "task_id",
        "status",
        "priority",
        "complexity",
        "feature",
        "last_recalled_at",
        "last_used_at",
        "retrieval_count",
        "citation_count",
        "misled_count",
    ):
        if key in metadata_patch and key in {"last_recalled_at", "last_used_at"}:
            value = _metadata_datetime(metadata_patch.get(key))
            patch[key] = value
            attributes_patch[key] = value
        elif key in metadata_patch and key in {
            "retrieval_count",
            "citation_count",
            "misled_count",
        }:
            value = _metadata_int(metadata_patch.get(key))
            patch[key] = value
            attributes_patch[key] = value
        elif key in metadata_patch:
            value = _metadata_str(metadata_patch, key)
            patch[key] = value
            attributes_patch[key] = value
    if "tags" in metadata_patch:
        tags = _metadata_str_list(metadata_patch.get("tags")) or []
        patch["tags"] = tags
        attributes_patch["tags"] = tags
    if "retrieval_keys" in metadata_patch:
        # Naming the field in an update IS the explicit statement the bulk
        # upsert's absence rule refuses to infer, so an empty list clears.
        display, match = coerce_retrieval_keys(metadata_patch.get("retrieval_keys")) or ([], [])
        patch["retrieval_keys"] = display
        patch["retrieval_keys_normalized"] = match
        attributes_patch["retrieval_keys"] = display
    return patch


def _entity_update_metadata_patch(updates: Mapping[str, Any]) -> dict[str, object]:
    metadata: dict[str, object] = {}
    update_metadata = updates.get("metadata")
    if isinstance(update_metadata, Mapping):
        metadata.update({str(key): _jsonable(value) for key, value in update_metadata.items()})
    if "embedding" not in updates:
        # An update that keeps the stored vector cannot relabel it: a stamp
        # moves only together with the vector it describes.
        metadata.pop(EMBEDDING_STAMP_KEY, None)
    metadata.pop(METADATA_COPY_KEY, None)

    excluded_keys = {
        "content",
        "description",
        "embedding",
        "metadata",
        "name",
        "source_file",
        "title",
    }
    metadata.update(
        {
            str(key): _jsonable(value)
            for key, value in updates.items()
            if key not in excluded_keys
            and not (key == EMBEDDING_STAMP_KEY and "embedding" not in updates)
        }
    )
    return metadata


_KEPT_APART = {"embedding", "id", "metadata"}


def entity_as_updated(stored: Entity, updates: Mapping[str, Any]) -> Entity:
    """The entity that readers get once ``updates`` are stored over ``stored``.

    A check of an edit asks this and not the edit itself. The writer's own patch
    goes through the readers' own decoder here, so whatever readers make of a
    value, the check sees it too.
    """
    row = {
        **{key: getattr(stored, key) for key in Entity.model_fields if key not in _KEPT_APART},
        "uuid": stored.id,
        # Readers unwrap one copy, and ``stored`` has been through that already.
        "attributes": {
            key: value for key, value in stored.metadata.items() if key != METADATA_COPY_KEY
        },
    }
    return entity_from_surreal_row(
        _merged(row, _entity_update_patch(updates, updated_at=datetime.now(UTC)))
    )


def _merged(stored: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """What MERGE leaves of ``stored``: objects are merged, and None removes a key."""
    merged = {**stored, **patch}
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(before := stored.get(key), Mapping):
            merged[key] = _merged(before, value)
    return {key: value for key, value in merged.items() if value is not None or key not in patch}


__all__ = [
    "CLEAR_MEMORY_SCOPE",
    "MAX_ENTITY_CONTENT_CHARS",
    "entity_as_updated",
    "heal_entity_metadata_snapshots",
]


if TYPE_CHECKING:
    from sibyl_core.models.experience import OperationalExperienceProjection
    from sibyl_core.services.operational_projection import OperationalProjectionSource


async def _publish_operational_entities(
    client: SurrealGraphClient,
    source: OperationalProjectionSource,
    *,
    group_id: str,
    retired_ids: tuple[str, ...] = (),
) -> OperationalExperienceProjection:
    """Publish only the deterministic pending projection of retained raw evidence."""
    projection = await source.projection()
    return await _publish_operational_inventory(
        client, source, projection, group_id=group_id, retired_ids=retired_ids
    )


async def _publish_operational_inventory(
    client: SurrealGraphClient,
    source: OperationalProjectionSource,
    projection: OperationalExperienceProjection,
    *,
    group_id: str,
    retired_ids: tuple[str, ...] = (),
) -> OperationalExperienceProjection:
    """Commit a source-owned inventory through the shared snapshot transaction."""
    from dataclasses import asdict

    from sibyl_core.services.graph_derivations import graph_target_digest
    from sibyl_core.services.graph_records import entity_from_surreal_row
    from sibyl_core.services.memory_derivations import observation_from_record
    from sibyl_core.services.operational_omission import (
        omission_allows_regeneration,
        omission_receipt,
    )
    from sibyl_core.services.operational_relationships import (
        relationship_rows,
        target_snapshot_statement,
    )
    from sibyl_core.services.source_observations import SourceUnavailableError

    if source.observation.source.organization_id != group_id:
        raise SourceUnavailableError()
    await source.current()
    _enforce_entity_limits(projection.entities)
    records = [_entity_record(entity, group_id=group_id) for entity in projection.entities]
    statement, lookups = target_snapshot_statement(
        group_id, {entity.id for entity in projection.entities} | set(retired_ids)
    )
    if set(retired_ids) & {record["uuid"] for record in records}:
        raise SourceUnavailableError()
    snapshots = normalize_records(
        await client.execute_query(
            "RETURN {"
            + statement
            + """
                RETURN {targets:$targets, associations:$associations, states:$states,
                    fingerprint:$target_fingerprint};
            };""",
            org=group_id,
            **lookups,
        )
    )
    if len(snapshots) != 1:
        raise SourceUnavailableError()
    snapshot = snapshots[0]
    target_rows, association_rows, state_rows = (
        snapshot.get("targets"),
        snapshot.get("associations"),
        snapshot.get("states"),
    )
    if not all(isinstance(rows, list) for rows in (target_rows, association_rows, state_rows)):
        raise SourceUnavailableError()
    targets = {row["uuid"]: row for row in normalize_records(target_rows)}
    associations = {row["target_id"]: row for row in normalize_records(association_rows)}
    states = {row["source_id"]: row for row in normalize_records(state_rows)}
    legacy = (
        await source.legacy_adoption_proof(client)
        if any(row.get("derivation_required") is not True for row in targets.values())
        else None
    )
    retirements = []
    for target_id in retired_ids:
        old = targets.get(target_id)
        if old is None:
            continue
        binding = associations.get(target_id)
        state = states.get(target_id)
        observations = binding.get("observations") if isinstance(binding, dict) else None
        if (
            old.get("group_id") != group_id
            or not isinstance(state, dict)
            or state.get("deleted") is not False
            or state.get("revision") != old.get("revision")
            or not old.get("derivation_required")
            or old.get("created_by") != source.creator_id
            or not isinstance(binding, dict)
            or binding.get("organization_id") != group_id
            or binding.get("target_kind") != "graph_entity"
            or binding.get("target_id") != target_id
            or (
                binding.get("active") is not True
                and not omission_allows_regeneration(source, binding)
            )
            or binding.get("body_sha256") != graph_target_digest(entity_from_surreal_row(old))
            or not isinstance(observations, list)
            or len(observations) != 1
            or observation_from_record(observations[0]).source != source.observation.source
        ):
            raise SourceUnavailableError()
        previous_source = observation_from_record(observations[0])
        if (
            previous_source.effective_incarnation != source.observation.effective_incarnation
            or previous_source.generation > source.observation.generation
        ):
            raise SourceUnavailableError()
        receipt = omission_receipt(source, binding)
        if binding.get("active") is not False or binding.get("operational_omission") != receipt:
            retirements.append({"uuid": target_id, "receipt": receipt})
    entries = []
    for record in records:
        old = targets.get(record["uuid"])
        association = associations.get(record["uuid"])
        previous = None
        if old is None:
            if association is not None or states.get(record["uuid"]) is not None:
                raise SourceUnavailableError()
        else:
            if legacy is not None and legacy.permits_entity(old):
                if association is not None:
                    raise SourceUnavailableError()
            else:
                state = states.get(record["uuid"])
                observations = association.get("observations") if association is not None else None
                if (
                    not isinstance(old, dict)
                    or old.get("group_id") != group_id
                    or old.get("created_by") != source.creator_id
                    or old.get("derivation_required") is not True
                    or not isinstance(state, dict)
                    or state.get("deleted") is not False
                    or state.get("revision") != old.get("revision")
                    or not isinstance(association, dict)
                    or (
                        association.get("active") is not True
                        and not omission_allows_regeneration(source, association)
                    )
                    or association.get("target_id") != record["uuid"]
                    or association.get("body_sha256")
                    != graph_target_digest(entity_from_surreal_row(old))
                    or not isinstance(observations, list)
                    or len(observations) != 1
                ):
                    raise SourceUnavailableError()
                previous = observation_from_record(observations[0])
                if previous.source != source.observation.source:
                    raise SourceUnavailableError()
            record["created_by"] = old.get("created_by")
            record["created_at"] = old.get("created_at")
        desired = {
            "organization_id": group_id,
            "target_kind": "graph_entity",
            "target_id": record["uuid"],
            "body_sha256": graph_target_digest(entity_from_surreal_row(record)),
            "principal_id": source.authority.principal_id,
            "authority_ceiling": source.authority.ceiling_metadata(),
            "observations": [asdict(source.observation)],
            "active": True,
        }
        old_attributes = old.get("attributes") if old is not None else None
        desired_attributes = record.get("attributes")
        if not isinstance(desired_attributes, dict):
            raise SourceUnavailableError()
        if (
            record["uuid"] == projection.manifest.manifest_entity_id
            and isinstance(old_attributes, dict)
            and previous is not None
            and not previous.same_evidence(source.observation)
        ):
            # Pending publication retains the outstanding inventory across a
            # crash before omitted rows and relationships have been retired.
            for key, expected_ids in (
                ("expected_entity_ids", projection.manifest.entity_ids),
                ("expected_relationship_ids", projection.manifest.relationship_ids),
            ):
                retained = old_attributes.get(key, [])
                if not isinstance(retained, list) or not all(
                    isinstance(value, str) for value in retained
                ):
                    raise SourceUnavailableError()
                desired_attributes[key] = sorted(set(retained).union(expected_ids))
        if (
            old is not None
            and isinstance(old_attributes, dict)
            and old.get("name_embedding") == record.get("name_embedding")
            and old_attributes.get("embedding_metadata")
            == desired_attributes.get("embedding_metadata")
        ):
            # Taken over from the stored row, so this write makes no vector.
            record["name_embedding"] = None
        replay = (
            association is not None
            and association.get("active") is True
            and all(
                association.get(key) == desired[key]
                for key in ("body_sha256", "principal_id", "authority_ceiling")
            )
            and previous is not None
            and previous.same_evidence(source.observation)
            and isinstance(old_attributes, dict)
            and record.get("name_embedding") is None
            and all(
                old_attributes.get(key) == desired_attributes.get(key)
                for key in ("operational_schema_version", "operational_content_hash")
            )
        )
        entries.append(
            {
                "uuid": record["uuid"],
                "record": {**record, "derivation_required": True},
                "association": desired,
                "replay": replay,
                "adopting": old is not None and association is None,
            }
        )
    # Inspect graph state before this recheck: an older worker must not adopt
    # a newer graph projection as the baseline for its stale replacement.
    await source.current()
    upsert = entity_upsert("$targets.uuid", url=client._url)
    legacy_edges, legacy_lookups = relationship_rows(
        [row[0] for row in legacy.relationship_rows] if legacy is not None else []
    )
    written = await client.execute_query(
        "RETURN {"
        + statement
        + """
        IF $target_fingerprint != $fingerprint {
            THROW 'operational graph target changed during publication';
        };
        IF $legacy_fingerprint != NONE {
            LET $legacy_edges = SELECT * FROM """
        + legacy_edges
        + """ ORDER BY uuid;
            IF crypto::sha256(type::string($legacy_edges)) != $legacy_fingerprint {
                RETURN {applied:false};
            };
            -- Include supporting edges in the write set so concurrent edits
            -- conflict with adoption even after the snapshot read succeeds.
            UPDATE $legacy_edges.id SET attributes.operational_write_witness = <string>rand::uuid();
        };
        FOR $entry IN $entries {
            IF !$entry.replay {
                LET $rows = [$entry.record];
                """
        + upsert
        + """
                UPDATE $written.id SET derivation_required=true WHERE group_id=$org;
                LET $association = $associations[WHERE target_id=$entry.uuid][0];
                IF $association = NONE {
                    CREATE memory_derivations CONTENT $entry.association;
                    IF $entry.adopting { """
        + advance_graph_state("$entry.uuid")
        + """ };
                }
                ELSE {
                    UPDATE $association.id CONTENT $entry.association;
                    """
        + advance_graph_state("$entry.uuid")
        + """
                };
            };
        };
        FOR $retirement IN $retirements {
            LET $target = $targets[WHERE uuid=$retirement.uuid][0];
            LET $association = $associations[WHERE target_id=$retirement.uuid][0];
            UPDATE $target.id SET attributes.operational_write_witness = type::string(rand::uuid())
                WHERE group_id=$org;
            UPDATE $association.id SET active=false, operational_omission=$retirement.receipt
                WHERE organization_id=$org;
            """
        + advance_graph_state("$retirement.uuid")
        + """
        };
        RETURN {applied:true};
        };""",
        entries=entries,
        retirements=retirements,
        fingerprint=snapshot["fingerprint"],
        org=group_id,
        **lookups,
        **legacy_lookups,
        legacy_fingerprint=legacy.relationship_snapshot_sha256 if legacy is not None else None,
    )
    if normalize_records(written) != [{"applied": True}]:
        raise SourceUnavailableError()
    await source.current()
    return projection


async def _replace_projected_entities(client, records, *, group_id, projection_source):
    """Write projections and their protected parent observations atomically."""
    from dataclasses import asdict

    from sibyl_core.memory_pipeline.observations import legacy_source_incarnation
    from sibyl_core.services.graph_derivations import graph_target_digest
    from sibyl_core.services.graph_records import entity_from_surreal_row
    from sibyl_core.services.operational_relationships import association_rows

    snapshot, parent_association = projection_source
    observation = snapshot.observation
    if observation.source.organization_id != group_id or not observation.durable:
        raise ValueError("projection source does not match organization")
    associations = []
    for record in records:
        entity = entity_from_surreal_row(record)
        if (
            entity.entity_type is not EntityType.PASSAGE
            and entity.metadata.get("category")
            not in {"memory_projection", "memory_fact_projection"}
        ) or (entity.metadata.get("source_entity_id") != observation.source.id):
            raise ValueError("projection target does not match parent")
        associations.append(
            {
                "organization_id": group_id,
                "target_kind": "graph_entity",
                "target_id": entity.id,
                "body_sha256": graph_target_digest(entity),
                "principal_id": parent_association["principal_id"],
                "authority_ceiling": parent_association["authority_ceiling"],
                "observations": [asdict(observation)],
                "active": True,
            }
        )
    upsert = entity_upsert("$previous_targets.uuid", url=client._url)
    target_ids = [record["uuid"] for record in records]
    previous_targets, previous_lookups = clumped(
        "SELECT uuid FROM entity WHERE group_id=$org AND uuid IN $target_ids",
        "target_ids",
        target_ids,
    )
    previous_associations, association_lookups = association_rows(target_ids)
    query = (
        """RETURN {
        LET $parent_row = (SELECT * FROM entity WHERE group_id=$org AND uuid=$parent_id LIMIT 1)[0];
        LET $state = (SELECT * FROM source_states WHERE organization_id=$org AND source_kind='graph_entity' AND source_id=$parent_id LIMIT 1)[0];
        LET $parent_derivation = (SELECT * FROM memory_derivations WHERE organization_id=$org AND target_kind='graph_entity' AND target_id=$parent_id LIMIT 1)[0];
        IF $parent_row = NONE OR $state = NONE OR $parent_row.revision != $revision
            OR $state.revision != $revision OR $state.generation != $generation OR $state.deleted
            OR $state.incarnation != $incarnation
            OR $parent_derivation.active != true
            OR $parent_derivation.body_sha256 != $parent_association.body_sha256
            OR $parent_derivation.observations != $parent_association.observations
            OR $parent_derivation.authority_ceiling != $parent_association.authority_ceiling {
            THROW 'projection parent observation changed';
        };
        LET $previous_targets = """
        + previous_targets
        + """;
        LET $previous_associations = """
        + previous_associations
        + """;
        -- Checked before the write: an embedded engine breaks when it takes back a vector.
        FOR $association IN $associations {
            LET $old = $previous_associations[WHERE target_id=$association.target_id][0];
            IF $old != NONE AND (array::len($old.observations) != 1
                OR $old.observations[0].source != $association.observations[0].source) {
                THROW 'projection association belongs to another source';
            };
        };
        """
        + upsert
        + """
        FOR $association IN $associations {
            LET $old = $previous_associations[WHERE target_id=$association.target_id][0];
            LET $was_present = array::len($previous_targets[WHERE uuid=$association.target_id]) > 0;
            IF $was_present AND ($old = NONE
                OR $old.observations[0].generation != $association.observations[0].generation
                OR ($old.observations[0].incarnation ?? $legacy_incarnation)
                    != ($association.observations[0].incarnation ?? $legacy_incarnation)
                OR $old.observations[0].content_sha256 != $association.observations[0].content_sha256
                OR $old.active != true) {
                """
        + advance_graph_state("$association.target_id")
        + """
            };
            IF $old = NONE { CREATE memory_derivations CONTENT $association; }
            ELSE { UPDATE $old.id CONTENT $association; };
        };
        RETURN $written;
    };"""
    )
    return normalize_records(
        await client.execute_query(
            query,
            rows=[{**record, "derivation_required": True} for record in records],
            **previous_lookups,
            **association_lookups,
            associations=associations,
            org=group_id,
            parent_id=observation.source.id,
            revision=observation.revision,
            generation=observation.generation,
            incarnation=observation.effective_incarnation,
            legacy_incarnation=legacy_source_incarnation(observation.source),
            parent_association=parent_association,
        )
    )
