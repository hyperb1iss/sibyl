"""Source-local archive snapshots and checked restoration through existing stores."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain, groupby
from types import MappingProxyType
from typing import Any

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import coerce_datetime, normalize_records
from sibyl_core.backends.surreal.schema_derivations import DERIVATION_TARGET_ID_INDEX
from sibyl_core.backends.surreal.schema_invariants import fetch_vector_field_dimension
from sibyl_core.backends.surreal.schema_version import SurrealExecute
from sibyl_core.backends.surreal.schema_work_item_columns import missing_work_item_columns
from sibyl_core.embeddings.provenance import leave_out_misfit_vector, mark_unverified_vector
from sibyl_core.memory_pipeline.observations import SourceKind
from sibyl_core.memory_pipeline.source_lifecycle import TEXT_CHANGED_AT_KEY
from sibyl_core.migrate.source_integrity import (
    ArchiveDatetime,
    build_integrity_archive,
    native_archive_parameters,
)
from sibyl_core.services import bookkeeping
from sibyl_core.services.bookkeeping import CORRECTION_DUE_AT


def source_table(kind: SourceKind) -> tuple[str, str]:
    if kind is SourceKind.GRAPH_ENTITY:
        return "entity", "group_id"
    return "raw_captures", "organization_id"


def _graph_auxiliary_snapshot_sql() -> str:
    return """LET $graph_auxiliary = {
        episode: (SELECT *, type::string(id) AS archive_record_key OMIT id
            FROM episode WHERE group_id IN $organizations ORDER BY uuid DESC, archive_record_key),
        relates_to: (SELECT *, type::string(id) AS archive_record_key,
            type::string(in) AS source_record_key, type::string(out) AS target_record_key OMIT id, in, out
            FROM relates_to WHERE group_id IN $organizations ORDER BY created_at DESC, uuid DESC, archive_record_key),
        mentions: (SELECT *, type::string(id) AS archive_record_key,
            type::string(in) AS source_record_key, type::string(out) AS target_record_key OMIT id, in, out
            FROM mentions WHERE group_id IN $organizations ORDER BY uuid DESC, archive_record_key)
    };"""


type DatetimePath = tuple[Any, str | int, str]


def datetime_paths(root: Any) -> list[DatetimePath]:
    """Every datetime under ``root``: its parent, its key, and its SurrealQL field path."""
    dates: list[DatetimePath] = []

    def collect(value: Any, path: str) -> None:
        if isinstance(value, dict | list):
            items = value.items() if isinstance(value, dict) else enumerate(value)
            for key, item in items:
                if isinstance(key, int):
                    child = f"{path}[{key}]"
                else:
                    escaped = key.replace("\\", "\\\\").replace("`", "\\`")
                    child = f"{path}.`{escaped}`" if path else f"`{escaped}`"
                if isinstance(item, datetime):
                    dates.append((value, key, child))
                else:
                    collect(item, child)

    collect(root, "")
    return dates


def apply_datetime_texts(dates: list[DatetimePath], texts: object) -> None:
    """Replace each truncated SDK datetime with the server's own text for it."""
    if not isinstance(texts, list) or len(texts) != len(dates):
        raise ValueError("source archive datetime capture returned an invalid shape")
    for (parent, key, _), text in zip(dates, texts, strict=True):
        parent[key] = ArchiveDatetime.parse(text)


def _ledger_lookup(
    table: str, kind_column: str, source_column: str, organizations: Sequence[str] | None
) -> str:
    """One kind's rows of a ledger table, by organization and then by source.

    Every organization is a lookup of its own, bound as `$organization_<n>`. The
    embedded engine finds nothing for a list on a unique index unless the query
    names all the columns of that index.
    """
    rows = f"SELECT * OMIT id FROM {table} WHERE {kind_column} = $kind"
    if organizations is None:
        return f"({rows} ORDER BY organization_id, {source_column})"
    lookups = ", ".join(
        f"({rows} AND organization_id = $organization_{index} ORDER BY {source_column})"
        for index in range(len(organizations))
    )
    return f"array::flatten([{lookups}])"


async def read_source_archive_snapshot(
    execute_query: SurrealExecute,
    *,
    kind: SourceKind,
    organizations: list[str] | None,
    include_graph_auxiliary: bool = False,
) -> dict[str, Any]:
    """Read live sources, absent-source history, and target associations together."""
    table, org_field = source_table(kind)
    row_scope = f"{org_field} IN $organizations" if organizations is not None else "true"
    if organizations is not None:
        organizations = sorted(set(organizations))
    scope = {
        "organizations": organizations,
        "kind": kind.value,
        **{f"organization_{index}": one for index, one in enumerate(organizations or ())},
    }
    if include_graph_auxiliary and (kind is not SourceKind.GRAPH_ENTITY or organizations is None):
        raise ValueError("graph companion inventory requires explicit organization scope")
    companion_sql = _graph_auxiliary_snapshot_sql() if include_graph_auxiliary else ""
    companion_field = ", graph_auxiliary: $graph_auxiliary" if include_graph_auxiliary else ""
    # A restore marks what was ever corrected itself, so an archive has no marks.
    snapshot_sql = f"""LET $rows = SELECT *, type::string(id) AS archive_record_key
        OMIT id, {CORRECTION_DUE_AT} FROM {table} WHERE {row_scope} ORDER BY {org_field}, uuid;
        LET $states = {_ledger_lookup("source_states", "source_kind", "source_id", organizations)};
        LET $derivations = {_ledger_lookup("memory_derivations", "target_kind", "target_id", organizations)};
        {companion_sql}
        LET $snapshot = {{ source_rows: $rows, source_states: $states,
            derivations: $derivations {companion_field} }};"""
    result = normalize_records(
        await execute_query(
            f"RETURN {{ {snapshot_sql} RETURN {{snapshot: $snapshot, fingerprint: crypto::sha256(type::string($snapshot))}}; }};",
            **scope,
        )
    )
    if len(result) != 1:
        raise ValueError("source archive snapshot returned an invalid shape")
    snapshot = result[0].get("snapshot")
    fingerprint = result[0].get("fingerprint")
    if (
        not isinstance(snapshot, dict)
        or not isinstance(fingerprint, str)
        or any(
            not isinstance(snapshot.get(key), list)
            for key in ("source_rows", "source_states", "derivations")
        )
    ):
        raise ValueError("source archive snapshot returned an invalid shape")

    # The SDK truncates native nanoseconds. Capture typed datetime text only
    # after proving the second source-local read matches the original snapshot.
    dates = datetime_paths(snapshot)
    if dates:
        captured = normalize_records(
            await execute_query(
                f"""RETURN {{ {snapshot_sql}
                IF crypto::sha256(type::string($snapshot)) != $fingerprint {{
                    THROW 'archive source changed during datetime capture';
                }};
                RETURN SELECT array::map($paths, |$path| type::string(type::field($path))) AS datetimes
                    FROM ONLY $snapshot;
            }};""",
                **scope,
                fingerprint=fingerprint,
                paths=[path for _, _, path in dates],
            )
        )
        apply_datetime_texts(dates, captured[0].get("datetimes") if len(captured) == 1 else None)
    snapshot["fingerprint"] = fingerprint
    return snapshot


async def export_source_integrity(
    execute_query: SurrealExecute, *, kind: SourceKind, organizations: list[str] | None
) -> dict[str, Any]:
    snapshot = await read_source_archive_snapshot(
        execute_query, kind=kind, organizations=organizations
    )
    if organizations is None:
        organizations = sorted({state["organization_id"] for state in snapshot["source_states"]})
    return build_integrity_archive(
        kind=kind,
        organizations=organizations,
        source_rows=snapshot["source_rows"],
        source_states=snapshot["source_states"],
        derivations=snapshot["derivations"],
    )


def _source_visibility(row: dict[str, Any], kind: SourceKind) -> tuple[bool, tuple[object, ...]]:
    """Read lifecycle and audience through the same adapters used by source reads."""
    from sibyl_core.memory_pipeline.lifecycle import (
        graph_metadata_recallable,
        raw_memory_lifecycle_recallable,
    )
    from sibyl_core.services.content_models import raw_memory_from_record
    from sibyl_core.services.graph_records import _entity_from_row

    if kind is SourceKind.RAW_CAPTURE:
        memory = raw_memory_from_record(row)
        return (
            memory.deleted_at is None and raw_memory_lifecycle_recallable(memory),
            (
                memory.principal_id,
                memory.memory_scope.value,
                memory.scope_key,
                memory.project_id,
                memory.agent_id,
            ),
        )
    entity = _entity_from_row(row)
    return graph_metadata_recallable(entity.metadata), tuple(
        entity.metadata.get(key) or None
        for key in ("principal_id", "memory_scope", "scope_key", "project_id", "agent_id")
    )


def _mark_unverified_entity_vector(record: dict[str, Any]) -> None:
    """An archived vector that does not name its model is not trusted as current.

    Archives written since vectors were stamped carry the stamp in the row's
    attributes and keep it, so the embedding sweep compares it against the
    configured provider like any other row. Older archives carry none.
    """
    attributes = record.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}
        record["attributes"] = attributes
    mark_unverified_vector(attributes, has_vector=bool(record.get("name_embedding")))


_MARK_OF_REPLACED_TEXT = frozenset({bookkeeping.TEXT_REPLACED_AT, bookkeeping.TEXT_REPLACED_BY})
# What alone is no reason to write a row again: that it was recalled, or got
# another vector for the same text. A project's task counts are a reason, because
# the tasks come back as well, and so is a mark that only the archive has.
_LEFT_OUT = {
    SourceKind.GRAPH_ENTITY: bookkeeping.ENTITY_BOOKKEEPING - bookkeeping.ACTIVITY_FIELDS,
    SourceKind.RAW_CAPTURE: bookkeeping.CAPTURE_BOOKKEEPING - _MARK_OF_REPLACED_TEXT,
}


def _with_stored_mark(row: dict[str, Any], stored: Mapping[str, Any]) -> dict[str, Any]:
    """An archived capture with the mark of a replaced text that the stored one has.

    Whether the text is an earlier one is up to its entry, which a graph restore
    asks (tools.admin.restore_backup). The capture alone takes no mark away.
    """
    metadata = stored.get("metadata") or {}
    if not metadata.get(bookkeeping.TEXT_REPLACED_AT):
        return row
    mark = {key: metadata[key] for key in _MARK_OF_REPLACED_TEXT if key in metadata}
    kept = bookkeeping.without_bookkeeping(row.get("metadata"), _MARK_OF_REPLACED_TEXT)
    return {**row, "metadata": {**kept, **mark}}


def _comparable(value: Any) -> Any:
    """A value as the server keeps it: without empty fields, and with true unlike 1."""
    if isinstance(value, Mapping):
        return {key: _comparable(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_comparable(item) for item in value]
    return (value,) if isinstance(value, bool) else value


def _edited_values(row: Mapping[str, Any], kind: SourceKind) -> Any:
    """What a row says, to compare an archived one with the one that is stored.

    ``ArchiveDatetime`` and the SDK both cut a time to microseconds, so equal
    times stay equal, and no edit moves one by less.
    """
    bag = "attributes" if kind is SourceKind.GRAPH_ENTITY else "metadata"
    set_by_restore = {"archive_record_key", "derivation_required", "revision"}
    fields = bookkeeping.without_bookkeeping(row, _LEFT_OUT[kind] | set_by_restore)
    fields[bag] = bookkeeping.without_bookkeeping(row.get(bag), _LEFT_OUT[kind])
    return _comparable(fields)


# A restore carries at most this many source units, companions, or deleted rows
# in one request and one transaction, whatever the size of the organization.
ARCHIVE_RESTORE_BATCH_SIZE = 200

_CAPTURE_WITHOUT_WORDS = (
    "SELECT * OMIT raw_content, embedding, metadata.content_revisions, metadata.correction_history"
)

_DESTINATION_CHANGED = "archive destination changed before restore"
_DELETED_SINCE = "retained_tombstone"
_HIDDEN_SINCE = "retained_source_revocation"
_NOT_ADOPTED = "incoming_lineage_not_adopted"
_PRESERVED = "existing_source_preserved"


def restore_batches[T](items: Sequence[T]) -> list[list[T]]:
    """Cut restore work into the bounded batches one transaction carries."""
    size = ARCHIVE_RESTORE_BATCH_SIZE
    return [list(items[start : start + size]) for start in range(0, len(items), size)]


@dataclass
class _UnitDecision:
    """What restoring one source unit does to the destination."""

    delete: str | None = None
    write: dict[str, Any] | None = None
    ledger: dict[str, Any] | None = None
    association: dict[str, Any] | None = None
    retire_association: bool = False
    conflict: str | None = None
    # A shared copy that keeps its text, so what was drawn from it here still fits.
    drawn_here: bool = False

    @property
    def held_back(self) -> bool:
        """Whether the archive has the unit otherwise, and the destination keeps its own."""
        return self.conflict not in (None, _NOT_ADOPTED)


def _saved_again(
    row: dict[str, Any], state: dict[str, Any], stored: dict[str, Any], held: dict[str, Any]
) -> bool:
    """Whether the stored row was deleted since the archive was made, and then saved again.

    An ID can come from a title, so the new row has the old one's. It goes on with
    the same history, which outlives a deletion, but its record is new. A row from
    another server has another history. A server of another version can write the
    same record in other quotes.

    A record can also be from an older backup that was restored here first. Then
    the row is no younger than the archive's, because no edit changes that time.
    """
    record, stored_record = (
        re.sub("[`⟨⟩]", "", each["archive_record_key"]) for each in (row, stored)
    )
    created, stored_created = (coerce_datetime(each.get("created_at")) for each in (row, stored))
    return (
        held["incarnation"] == state["incarnation"]
        and held["generation"] > state["generation"]
        and stored_record != record
        and (created is None or stored_created is None or stored_created > created)
    )


def _moved_association(
    archived: dict[str, Any] | None,
    stored: dict[str, Any] | None,
    row: dict[str, Any] | None,
    record: dict[str, Any],
) -> dict[str, Any] | None:
    """The association of a shared copy that gets an earlier text back, as an edit leaves it.

    It stays the one that is stored here, and only names the other text. So the copy
    has to be shown for it now, and the archive has to have it from the same sources, on
    the same authority. Otherwise somebody has to share it again. A copy that has other
    readers in the archive doesn't get this far.
    """
    from sibyl_core.services.graph_derivations import graph_target_digest
    from sibyl_core.services.graph_records import _entity_from_row

    if archived is None or stored is None or row is None or stored["active"] is not True:
        return None
    before, after = _entity_from_row(row), _entity_from_row(record)
    # A job that writes a vector or a link marks the association, on each server anew.
    # That says nothing about where the copy comes from or who may read it.
    archived, moved = (
        {name: value for name, value in each.items() if name != "validation_write_witness"}
        | {"body_sha256": graph_target_digest(after)}
        for each in (archived, stored)
    )
    if stored["body_sha256"] != graph_target_digest(before) or archived != moved:
        return None
    return moved


def _decide_unit(
    *,
    kind: SourceKind,
    record_key: str | None,
    incoming_state: dict[str, Any],
    row: dict[str, Any] | None,
    association: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    previous_row: dict[str, Any] | None,
    prior_association: dict[str, Any] | None,
    skip_existing: bool,
    keep_edited: bool,
    taken_back: bool,
    clean: bool,
    reopens: bool = False,
    redrawn: bool = False,
    entry: _UnitDecision | None = None,
    entry_there: bool = False,
) -> _UnitDecision:
    """Decide one unit against its destination state, never lowering trust history.

    A passage ends where its ``entry`` does. An edit deletes passages and cuts new
    ones under the same IDs, so their own history says nothing about the entry's
    text. A clean or overwriting restore leaves an entry either as the archive has
    it, and then it has the archive's passages and no others, or held back, and
    then its passages stay as they are. Without an entry none stays. In a merge a
    passage has its own history, but none is taken from an entry that is there.
    A fact or a name has such an ``entry`` only if that is held back. Nothing that was
    drawn from a shared copy is taken from an archive, so if the copy keeps its text,
    all of that stays too. If this restore undoes an edit of the entry, a fact or a
    name is ``redrawn``: the edit deleted it, and drew it again if the new text has it
    too. So neither says that somebody wants it gone. One that was hidden stays hidden.
    The row that is here can be drawn from somebody else's entry by now. What comes back
    quotes this entry, so it is for the readers that the entry gets back.
    """
    from copy import deepcopy

    if kind is SourceKind.RAW_CAPTURE and row is not None and previous_row is not None:
        row = _with_stored_mark(row, previous_row)
    fresh = previous is None and previous_row is None and prior_association is None
    same_incarnation = (
        previous is not None and previous["incarnation"] == incoming_state["incarnation"]
    )
    same_state = previous is not None and all(
        previous.get(name) == incoming_state.get(name)
        for name in ("incarnation", "generation", "deleted")
    )
    # That a passage was deleted says nothing either.
    entry_decides = entry is not None and not skip_existing
    forward = previous is not None and (
        same_incarnation
        and previous["generation"] < incoming_state["generation"]
        and (entry_decides or not previous["deleted"])
    )
    trusted = fresh or (
        (same_state or forward) and (row is None or previous_row is not None or entry_decides)
    )
    stored = previous_row["archive_record_key"] if previous_row is not None else None
    is_entry = row is not None and _entry_of(row) is None
    if entry is not None and entry.held_back:
        goes = not (skip_existing or entry_there)
        return _UnitDecision(delete=stored if goes else None, conflict=entry.conflict)
    if entry is not None and entry.drawn_here:
        return _UnitDecision(conflict=_PRESERVED)
    if previous is not None and row is not None and not (entry_decides or redrawn):
        if previous["deleted"]:
            return _UnitDecision(conflict=_DELETED_SINCE)
        if previous_row is not None and _saved_again(row, incoming_state, previous_row, previous):
            # The new row is newer than the archive, like one that the archive doesn't have.
            return _UnitDecision(delete=stored if clean else None, conflict=_DELETED_SINCE)
    if taken_back and row is not None and previous_row is None:
        return _UnitDecision(conflict=_HIDDEN_SINCE)
    preserved = skip_existing or (keep_edited and same_incarnation and not forward)
    # The generation stands still when a status, a tag or a project changes, so
    # an equal one doesn't say that the row still has the archive's values.
    stays = preserved or (
        not forward and _edited_values(row or {}, kind) == _edited_values(previous_row or {}, kind)
    )
    keeps_history = stays if same_state else trusted
    if row is not None and previous_row is not None and not (entry_decides or keeps_history):
        recallable, audience = _source_visibility(previous_row, kind)
        recallable = (recallable or reopens) and not taken_back
        _, incoming_audience = _source_visibility(row, kind)
        if not recallable or (audience != incoming_audience and not redrawn):
            return _UnitDecision(
                conflict=_HIDDEN_SINCE if not recallable else "retained_source_authority"
            )
    decision = _UnitDecision()
    if row is None:
        # With --clean, what is here in spite of the deletion goes: it is newer than the archive.
        goes = (forward or clean) if entry is None else not (skip_existing and entry_there)
        decision.delete = stored if goes else None
        if fresh or (forward and goes):
            decision.ledger = incoming_state
        elif not same_state:
            decision.conflict = "retained_high_water"
            return decision
    elif previous_row is not None and stays:
        # Two servers can go on from one backup, and an edit on each counts the same.
        if not same_state or any(row.get(it) != previous_row.get(it) for it in ("name", "content")):
            if preserved:
                return _UnitDecision(conflict=_PRESERVED)
            shared = prior_association is not None and prior_association["active"] is True
            return _UnitDecision(conflict=_NOT_ADOPTED, drawn_here=shared and is_entry)
    else:
        record = deepcopy(row)
        record.pop("archive_record_key", None)
        if previous_row is not None:
            record_key = previous_row["archive_record_key"]
            record["revision"] = max(record["revision"], previous_row["revision"] + 1)
        if (
            association is not None
            or prior_association is not None
            or (previous_row or {}).get("derivation_required") is True
        ):
            record["derivation_required"] = True
        if kind is SourceKind.GRAPH_ENTITY:
            _mark_unverified_entity_vector(record)
        decision.write = {"key": record_key, "record": record}
        if trusted:
            decision.ledger = {**incoming_state, "revision": record["revision"]}
        else:
            if kind is SourceKind.GRAPH_ENTITY and is_entry:
                decision.association = _moved_association(
                    association, prior_association, previous_row, record
                )
            if decision.association and record["attributes"].get("reflection_identity") is not None:
                # What was drawn from the copy has the other text. The job draws it again.
                record["attributes"][bookkeeping.FACTS_DUE] = record["revision"]
            decision.retire_association = not decision.association and prior_association is not None
            decision.conflict = _NOT_ADOPTED
    if association is not None and trusted and not taken_back:
        # A link that was closed stays so. And one belongs to the row that it came with:
        # that of a suggestion names the check after which this very row was promoted.
        keeps_its_own = previous_row is not None and decision.write is None
        if prior_association is not None and (
            keeps_its_own or prior_association["active"] is False
        ):
            return decision
        decision.association = association
    return decision


def _archive_record_key(row: dict[str, Any] | None, table: str) -> str | None:
    if row is None:
        return None
    record_key = row.get("archive_record_key")
    if not isinstance(record_key, str) or not record_key.startswith(table + ":"):
        raise ValueError("archive source record key does not match its table")
    return record_key


# A restore batch finds destination rows through client parameters and writes
# to the record ids those reads return. SurrealDB 4.0 plans a statement before
# it runs and can serve a filter from an index only when its operand is a
# literal or a client parameter. A filter on a closure argument, a FOR
# variable or a block LET scans the whole table, once per restored row, so a
# batch would cost more with every row the destination already holds.


def _association_lookup(
    kind: SourceKind, fields: str, parameter: str, identities: Sequence[tuple[str, str]]
) -> tuple[str, dict[str, Any]]:
    """The derivation associations of these (organization, target) pairs, and the read's params.

    The graph store indexes associations by target id alone, so they are read
    in client-parameter clumps and narrowed to the pairs afterwards. The
    content store has only the identity index, which serves an `IN` on its
    last column by walking the organization, so its probes keep one lookup
    per pair.
    """
    if kind is not SourceKind.GRAPH_ENTITY:
        return (
            f"array::filter(${parameter}.map(|$probe| (SELECT {fields} FROM memory_derivations "
            "WHERE organization_id = $probe.organization AND target_kind = $probe.kind "
            "AND target_id = $probe.target LIMIT 1)[0]), |$row| $row != NONE)",
            {
                parameter: [
                    {"organization": organization, "kind": kind.value, "target": target}
                    for organization, target in identities
                ]
            },
        )
    lookup, parameters = clumped(
        f"SELECT {fields} FROM memory_derivations WITH INDEX {DERIVATION_TARGET_ID_INDEX} "
        f"WHERE target_id IN ${parameter} AND target_kind = '{kind.value}'",
        parameter,
        sorted({target for _, target in identities}),
    )
    pairs = f"{parameter}_pairs"
    return (
        f"(SELECT * FROM {lookup} WHERE [organization_id, target_id] IN ${pairs})",
        {**parameters, pairs: [list(identity) for identity in sorted(set(identities))]},
    )


def _source_write_statements(
    kind: SourceKind, org_field: str, batch: _UnitBatch
) -> tuple[str, dict[str, Any]]:
    """One batch's writes and the parameters its association reads name."""
    written, written_parameters = _association_lookup(
        kind,
        "id, organization_id, target_id",
        "association_targets",
        [(row["organization_id"], row["target_id"]) for row in batch.association_writes],
    )
    retired, retired_parameters = _association_lookup(
        kind,
        "id, organization_id, target_id",
        "retired_targets",
        [(row["organization"], row["source"]) for row in batch.retired_associations],
    )
    by_pair = ".map(|$row| [type::string([$row.organization_id, $row.target_id]), $row.id])"
    return (
        f"""
        FOR $key IN $deletes {{ DELETE type::record($key); }};
        FOR $entry IN $writes {{
            LET $existing = (SELECT * FROM type::record($entry.key))[0];
            IF $existing != NONE AND ($existing.{org_field} != $entry.record.{org_field}
                OR $existing.uuid != $entry.record.uuid) {{
                THROW 'archive physical record identity conflicts with destination';
            }};
            UPSERT type::record($entry.key) CONTENT $entry.record;
        }};
        FOR $state IN $ledger_writes {{
            LET $key = type::record(string::concat('source_states:',
                crypto::sha256(type::string([$state.organization_id, $kind, $state.source_id]))));
            UPSERT $key CONTENT $state;
        }};
        LET $written_associations = object::from_entries({written}{by_pair});
        FOR $association IN $association_writes {{
            LET $existing = $written_associations[
                type::string([$association.organization_id, $association.target_id])];
            -- A stored link never gets another check, so the archive's is a new one.
            IF $existing != NONE {{ DELETE $existing; }};
            CREATE memory_derivations CONTENT $association;
        }};
        LET $retired_associations_held = object::from_entries({retired}{by_pair});
        FOR $retired IN $retired_associations {{
            LET $existing = $retired_associations_held[
                type::string([$retired.organization, $retired.source])];
            IF $existing != NONE {{ UPDATE $existing SET active = false; }};
        }};
    """,
        {**written_parameters, **retired_parameters},
    )


def _text_of(row: Mapping[str, Any]) -> tuple[object, ...]:
    """What names and facts are drawn from. An edit deletes them, even if the next takes it back."""
    changed_at = (row.get("attributes") or {}).get(TEXT_CHANGED_AT_KEY)
    return changed_at, *(row.get(field) or "" for field in ("name", "description", "content"))


def _entry_of(row: Mapping[str, Any]) -> str | None:
    """The entry that a passage, a fact or a name was drawn from."""
    attributes = row.get("attributes") or {}
    if row.get("entity_type") == "passage":
        return attributes.get("parent_entity_id")
    return attributes.get("source_entity_id") if attributes.get("projection_kind") else None


def captures_named_by(record: dict[str, Any]) -> set[str]:
    """The captures that an entry says it is made from. Who can read it depends on them.

    One that names them in a way that no reader understands is readable for nobody.
    """
    from sibyl_core.services.graph_capture_availability import _capture_ids
    from sibyl_core.services.graph_records import _entity_from_row

    try:
        return _capture_ids(_entity_from_row(record).metadata)
    except ValueError:
        return set()


async def captures_of_entries(execute_query: SurrealExecute, organization_id: str) -> set[str]:
    """The captures named by every entry of an organization, a bounded page at a time."""
    named: set[str] = set()
    after = ""
    bound = {"organization": organization_id, "restore_page_size": ARCHIVE_RESTORE_BATCH_SIZE}
    while True:
        rows = await execute_query(
            "SELECT * OMIT content, description, summary, embedding, name_embedding FROM entity "
            f"WITH NOINDEX WHERE group_id = $organization{after} "
            "ORDER BY id LIMIT $restore_page_size;",
            **bound,
        )
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        named.update(*(captures_named_by(row) for row in rows if _entry_of(row) is None))
        if len(rows) < ARCHIVE_RESTORE_BATCH_SIZE:
            return named
        after, bound["restore_cursor"] = " AND id > $restore_cursor", rows[-1]["id"]


def _conflict(key: tuple[str, str], reason: str) -> dict[str, str]:
    return {"organization_id": key[0], "source_id": key[1], "reason": reason}


_RECORDS_PROJECTION = "$records.map(|$record| (SELECT * FROM $record)[0])"


@dataclass(frozen=True)
class CleanupPage:
    """Rows a clean restore deletes, with the digest of their planned contents."""

    records: list[Any]
    digest: str
    # The same rows as record-key strings, for the uniqueness preflight.
    keys: list[str] = field(default_factory=list)


async def plan_cleanup(
    execute_query: SurrealExecute,
    table: str,
    *,
    organization_field: str,
    scope: str,
    keep: Callable[[tuple[object, object]], bool],
    **params: Any,
) -> list[CleanupPage]:
    """Find the rows in scope that ``keep`` rejects, one bounded page at a time.

    Pages walk the table in record order and resume after the last id, so a
    page costs the same at any depth. ``WITH NOINDEX`` keeps the plan a scan
    that stops at the page limit rather than an index plan that sorts the
    whole table for every page.
    """
    cursor: object = None
    pages: list[CleanupPage] = []
    while True:
        bound = {**params, "restore_page_size": ARCHIVE_RESTORE_BATCH_SIZE}
        seek = ""
        if cursor is not None:
            seek = " AND id > $restore_cursor"
            bound["restore_cursor"] = cursor
        result = await execute_query(
            f"SELECT id, type::string(id) AS key, {organization_field} AS organization, uuid "
            f"FROM {table} "
            f"WITH NOINDEX WHERE {scope}{seek} ORDER BY id LIMIT $restore_page_size;",
            **bound,
        )
        rows = [row for row in result if isinstance(row, dict)] if isinstance(result, list) else []
        if not rows:
            return pages
        cursor = rows[-1]["id"]
        doomed_rows = [row for row in rows if not keep((row.get("organization"), row.get("uuid")))]
        doomed = [row["id"] for row in doomed_rows]
        if doomed:
            digest = await cleanup_digest(execute_query, doomed)
            pages.append(
                CleanupPage(
                    records=doomed, digest=digest, keys=[str(row["key"]) for row in doomed_rows]
                )
            )
        if len(rows) < ARCHIVE_RESTORE_BATCH_SIZE:
            return pages


async def cleanup_digest(execute_query: SurrealExecute, records: list[Any]) -> str:
    """The digest a cleanup page checks its rows against before deleting them."""
    digest = await execute_query(
        f"RETURN crypto::sha256(type::string({_RECORDS_PROJECTION}));", records=records
    )
    if not isinstance(digest, str):
        raise ValueError("archive cleanup read returned an invalid shape")
    return digest


async def apply_cleanup(
    execute_query: SurrealExecute,
    pages: Sequence[CleanupPage],
    *,
    refusal: str = _DESTINATION_CHANGED,
) -> None:
    """Delete each planned page, refusing one whose rows moved since it was read."""
    for page in pages:
        await execute_query(
            f"""BEGIN TRANSACTION;
            IF crypto::sha256(type::string({_RECORDS_PROJECTION})) != $expected {{
                THROW '{refusal}';
            }};
            FOR $record IN $records {{ DELETE $record; }};
            COMMIT TRANSACTION;""",
            records=page.records,
            expected=page.digest,
        )


def told(error: BaseException) -> str:
    """What an error says, or its name if it says nothing, as a timeout does."""
    return str(error).strip() or type(error).__name__


def interrupted_restore(error: BaseException) -> str:
    """Describe a restore that failed after its first committed write.

    A lost connection or a concurrent change is worth retrying: the next run
    replans against the destination as it stands. An end of a link that is
    missing now was there in the plan, so somebody deleted it during the
    restore. Any other refusal comes
    back the same way until its cause is resolved, and the message says so.
    """
    from sibyl_core.backends.surreal.connection import _is_transient_connection_error

    if (
        isinstance(error, ConnectionError | TimeoutError)
        or _is_transient_connection_error(error)
        or "destination changed before restore" in str(error)
        or "endpoint is missing from restore organization" in str(error)
    ):
        return (
            "restore stopped partway; the whole units already written are kept, and "
            f"running the same import again finishes it: {told(error)}"
        )
    return (
        "restore refused partway; the whole units already written are kept, and the "
        f"import is refused the same way until the reported conflict is resolved: {told(error)}"
    )


@dataclass(frozen=True)
class UniqueWrite:
    """A row a restore writes, and how it relates to the destination row it replaces.

    ``target`` is the record key the write lands on. ``identity`` names the
    fields the write replaces a destination row by: a delete-and-create by
    uuid, an upsert by uuid, an update found by a natural key. A destination
    row at ``target`` or sharing ``identity`` is the row being replaced, not
    a collision.
    """

    table: str
    record: Mapping[str, Any]
    target: str | None = None
    identity: tuple[str, ...] = ()
    # Whether the row is left out if the destination has its key in another row.
    gives_way: bool = False


# SurrealDB 4.0 charges a statement more than linearly for its subqueries
# (200 point lookups cost 15 times what 32 do), so probes go a few at a time.
_PROBES_PER_STATEMENT = 32

_INDEX_FIELDS = re.compile(r"\b(?:FIELDS|COLUMNS)\s+(.+?)\s+UNIQUE\b")


async def unique_indexes(execute_query: SurrealExecute, table: str) -> list[tuple[str, list[str]]]:
    """Every UNIQUE index the destination enforces on ``table``, read from the live schema."""
    info = await execute_query(f"INFO FOR TABLE {table};")
    indexes = info.get("indexes") if isinstance(info, dict) else None
    if not isinstance(indexes, dict):
        return []
    found = []
    for name, definition in sorted(indexes.items()):
        match = _INDEX_FIELDS.search(str(definition))
        if match:
            found.append((str(name), [part.strip() for part in match.group(1).split(",")]))
    return found


def _field_value(record: Mapping[str, Any], path: str) -> Any:
    value: Any = record
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


async def check_unique_writes(
    execute_query: SurrealExecute, writes: Sequence[UniqueWrite], *, vacated: set[str]
) -> list[UniqueWrite]:
    """Refuse a restore whose writes would collide on any UNIQUE index of the destination.

    Returns the writes that would collide too, but give way to the destination's row.

    The indexes come from the destination itself, so a restore checks exactly
    what the database will enforce, including indexes added after this code.
    Each key is a point lookup whose values are client parameters. A
    destination row the restore deletes first or replaces under the same
    identity is not a collision.
    """
    giving_way = []
    by_table: dict[str, list[UniqueWrite]] = {}
    for write in writes:
        by_table.setdefault(write.table, []).append(write)
    for table, table_writes in by_table.items():
        for name, fields in await unique_indexes(execute_query, table):
            keyed = []
            for write in table_writes:
                values = [_field_value(write.record, column) for column in fields]
                # A missing value is never indexed as a duplicate key.
                if all(value is not None for value in values):
                    keyed.append((write, values))
            identity_fields = sorted({column for write, _ in keyed for column in write.identity})
            projection = ", ".join(["type::string(id) AS key", *identity_fields])
            for start in range(0, len(keyed), _PROBES_PER_STATEMENT):
                batch = keyed[start : start + _PROBES_PER_STATEMENT]
                probes = [
                    " AND ".join(
                        f"{field} = $probe_{position}_{index}" for index, field in enumerate(fields)
                    )
                    for position in range(len(batch))
                ]
                found = await execute_query(
                    "RETURN ["
                    + ", ".join(
                        f"(SELECT {projection} FROM {table} WHERE {where} LIMIT 4)"
                        for where in probes
                    )
                    + "];",
                    **{
                        f"probe_{position}_{index}": native_archive_parameters(value)
                        for position, (_, values) in enumerate(batch)
                        for index, value in enumerate(values)
                    },
                )
                if not isinstance(found, list) or len(found) != len(batch):
                    raise ValueError("archive uniqueness read returned an invalid shape")
                for (write, values), rows in zip(batch, found, strict=True):
                    for row in rows if isinstance(rows, list) else []:
                        if not isinstance(row, dict):
                            continue
                        if row.get("key") in vacated or row.get("key") == write.target:
                            continue
                        if write.identity and all(
                            row.get(column) == _field_value(write.record, column)
                            for column in write.identity
                        ):
                            continue
                        if write.gives_way:
                            giving_way.append(write)
                            break
                        key = ", ".join(f"{f}={v!r}" for f, v in zip(fields, values, strict=True))
                        raise ValueError(
                            f"archive {table} row collides with destination row {row.get('key')} "
                            f"on unique index {name} ({key})"
                        )
    return giving_way


def _unit_state_projection(
    kind: SourceKind, units: Sequence[Mapping[str, str]]
) -> tuple[str, dict[str, Any]]:
    """Everything a batch of source units' restore decisions read, and the read's params.

    Source rows come through the uuid index in client-parameter clumps. A
    ledger state is read at the record key every writer gives it, the key the
    source event and this restore write to, so no planner is involved. Each
    collection is sorted on its identity, so its digest does not depend on
    how the lookups were served.
    """
    table, org_field = source_table(kind)
    identities = [(unit["organization"], unit["source"]) for unit in units]
    rows, row_parameters = clumped(
        f"SELECT *, type::string(id) AS archive_record_key OMIT id FROM {table} "
        "WHERE uuid IN $unit_sources",
        "unit_sources",
        sorted({source for _, source in identities}),
    )
    associations, association_parameters = _association_lookup(
        kind, "* OMIT id", "unit_targets", identities
    )
    return (
        f"""{{
        rows: (SELECT * FROM {rows} WHERE [{org_field}, uuid] IN $unit_pairs
            ORDER BY {org_field}, uuid),
        states: (SELECT * FROM (SELECT * OMIT id FROM $unit_identities.map(|$identity|
            type::record(string::concat('source_states:', crypto::sha256(type::string($identity))))))
            WHERE source_kind = '{kind.value}' AND [organization_id, source_id] IN $unit_pairs
            ORDER BY organization_id, source_id),
        associations: (SELECT * FROM {associations} ORDER BY organization_id, target_id)
    }}""",
        {
            **row_parameters,
            **association_parameters,
            "unit_pairs": [list(identity) for identity in identities],
            "unit_identities": [
                [organization, kind.value, source] for organization, source in identities
            ],
        },
    )


_UNIT_COLLECTIONS = ("rows", "states", "associations")


def _by_identity(
    rows: Sequence[object], organization: str, identity: str
) -> dict[tuple[object, object], dict[str, Any]]:
    return {
        (row.get(organization), row.get(identity)): row for row in rows if isinstance(row, dict)
    }


@dataclass
class _UnitBatch:
    """One bounded transaction of source units and the state they were planned on."""

    units: list[dict[str, str]]
    digest: str
    deletes: list[str] = field(default_factory=list)
    writes: list[dict[str, Any]] = field(default_factory=list)
    ledger_writes: list[dict[str, Any]] = field(default_factory=list)
    association_writes: list[dict[str, Any]] = field(default_factory=list)
    retired_associations: list[dict[str, str]] = field(default_factory=list)

    def changes_anything(self) -> bool:
        return bool(
            self.deletes
            or self.writes
            or self.ledger_writes
            or self.association_writes
            or self.retired_associations
        )


@dataclass
class SourceRestorePlan:
    """Every write a restore makes, decided before the first one is sent."""

    kind: SourceKind
    cleanup: list[CleanupPage]
    batches: list[_UnitBatch]
    restored: list[str]
    conflicts: list[dict[str, str]]
    # Archive identities that have a source row once the restore lands, and
    # the ones that do not (deleted or refused here, whatever the destination
    # holds for them now).
    present: set[tuple[str, str]]
    absent: set[tuple[str, str]] = field(default_factory=set)
    # The captures named by entries that stay although the archive has them otherwise. What
    # was drawn from an entry names the same ones, so it's up to the entry whether they stay.
    still_named: set[str] = field(default_factory=set)
    # The entries that a clean or overwriting restore leaves as they are, with what was
    # drawn from them.
    staying: set[tuple[str, str]] = field(default_factory=set)
    # The shared copies of which only what was drawn from them stays as it is.
    drawn_here: set[tuple[str, str]] = field(default_factory=set)
    # The incarnation and generation that each source is at then. One that was deleted
    # is not in here, even if its ID was used again.
    current: dict[tuple[str, str], tuple[str, int]] = field(default_factory=dict)
    # Every row this restore writes, for the uniqueness preflight, and the
    # record keys of the destination rows it deletes before writing.
    unique_writes: list[UniqueWrite] = field(default_factory=list)
    vacated: set[str] = field(default_factory=set)

    @property
    def gone(self) -> set[str]:
        """The archive identities that have no row here once the restore lands.

        That includes one that was deleted and whose title was used again: the row
        with that identity is another one, and nothing in the archive belongs to it.
        """
        deleted = {row["source_id"] for row in self.conflicts if row["reason"] == _DELETED_SINCE}
        return deleted | {source for _, source in self.absent}

    def has_sources(self, organization: object, observed: Sequence[Mapping[str, Any]]) -> bool:
        """Whether each of these sources is still the one observed then, or a later text of it."""
        for source in observed:
            now = self.current.get((str(organization), str(source["source_id"])))
            if now is None or now[0] != source["incarnation"] or now[1] < source["generation"]:
                return False
        return True


def _later_text(capture: Mapping[str, Any]) -> str | None:
    """The text that took the place of this one, if the mark of a replaced text names it."""
    return (capture.get("metadata") or {}).get(bookkeeping.TEXT_REPLACED_BY)


@dataclass(frozen=True)
class WithheldTexts:
    """Texts that are withheld now, for whatever reason, with their way from text to text."""

    texts: Set[str] = frozenset()
    before: Set[str] = frozenset()
    after: Set[str] = frozenset()


def _reached(start: Set[str], steps: Mapping[str, Sequence[str]]) -> set[str]:
    """Everything that these steps lead to, each visited once."""
    found: set[str] = set()
    ahead = list(start)
    while ahead:
        further = set(steps.get(ahead.pop(), ())) - found
        found |= further
        ahead += further
    return found


async def withheld_since(
    execute_query: SurrealExecute,
    texts: Iterable[str],
    *,
    organizations: Sequence[str],
    gone: bool = False,
    also: Set[str] = frozenset(),
) -> WithheldTexts:
    """Which of these texts and of their later ones are withheld, and what led to them.

    The marks of replaced texts lead from one to the next, and each is read once.
    With ``gone``, a later text that is no longer there counts as withheld. A
    first one never does: nothing is known about it here. What led to a text in
    ``also`` is part of the answer too.
    """
    first = set(texts)
    seen: set[str] = set()
    withheld: set[str] = set()
    later: dict[str, list[str]] = {}
    earlier: dict[str, list[str]] = {}
    ahead = first
    while ahead:
        ids, parameters = clumped(
            "SELECT VALUE id FROM raw_captures WHERE uuid IN $texts", "texts", sorted(ahead)
        )
        rows = normalize_records(
            await execute_query(
                f"{_CAPTURE_WITHOUT_WORDS} FROM {ids} WHERE organization_id IN $organizations;",
                organizations=organizations,
                **parameters,
            )
        )
        seen |= ahead
        if gone:
            withheld |= ahead - first - {str(row["uuid"]) for row in rows}
        ahead = set()
        for row in rows:
            text, following = str(row["uuid"]), _later_text(row)
            if not _source_visibility(row, SourceKind.RAW_CAPTURE)[0]:
                withheld.add(text)
            if following:
                later[text] = [following]
                earlier.setdefault(following, []).append(text)
                ahead |= {following} - seen
    return WithheldTexts(withheld, _reached(withheld | also, earlier), _reached(withheld, later))


_PASSAGES = (
    "SELECT group_id, uuid, attributes.parent_entity_id AS entry FROM entity "
    "WITH INDEX idx_entity_projection_parent "
    "WHERE attributes.parent_entity_id IN $entries AND entity_type = 'passage'"
)
_FACTS_AND_NAMES = (
    "SELECT group_id, uuid, attributes.source_entity_id AS entry FROM entity "
    "WITH INDEX idx_entity_projection_source "
    "WHERE attributes.source_entity_id IN $entries AND entity_type != 'passage' "
    "AND attributes.projection_kind != NONE"
)
_LINKS = (
    "SELECT group_id, uuid, target_id AS entry FROM relates_to "
    "WITH INDEX idx_relates_source WHERE source_id IN $entries"
)
_DRAWN_LINKS = f"{_LINKS} AND attributes.auto_projected = true"


async def _stored_for(
    execute_query: SurrealExecute, what: str, entries: Iterable[tuple[str, str]]
) -> dict[tuple[str, str], tuple[str, str]]:
    """What is stored for these entries, each part with its entry and each link with its end."""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for batch in restore_batches(sorted(entries)):
        lookup, parameters = clumped(what, "entries", [entry for _, entry in batch])
        for row in normalize_records(await execute_query(f"RETURN {lookup};", **parameters)):
            found[str(row["group_id"]), str(row["uuid"])] = (
                str(row["group_id"]),
                str(row["entry"]),
            )
    return found


async def _still_closing(execute_query: SurrealExecute) -> set[tuple[object, object]]:
    """Captures that a correction withholds, while it still has to reach their entries.

    Like the purge, a clean delete waits for that. Without the capture nobody
    would know that its entry is taken back.
    """
    waiting = await execute_query(
        f"{_CAPTURE_WITHOUT_WORDS} FROM raw_captures "
        f"WHERE {CORRECTION_DUE_AT} > d'1970-01-01T00:00:00Z';"
    )
    return {
        (row["organization_id"], row["uuid"])
        for row in normalize_records(waiting)
        if not _source_visibility(row, SourceKind.RAW_CAPTURE)[0]
    }


async def plan_source_restore(
    execute_query: SurrealExecute,
    payload: object,
    *,
    kind: SourceKind,
    organizations: list[str],
    clean: bool = False,
    skip_existing: bool = True,
    keep_edited: bool = False,
    taken_back: Set[str] = frozenset(),
    left_alone: Set[str] = frozenset(),
    reopened: Set[str] = frozenset(),
    closed_by: Mapping[str, Set[str]] = MappingProxyType({}),
    global_scope: bool = False,
    clean_graph_auxiliary: bool = False,
) -> SourceRestorePlan:
    """Read the destination a bounded batch at a time and decide every write.

    Nothing is written. An archive the destination refuses, such as one whose
    row lands on a physical key another source holds, fails here.
    ``keep_edited`` leaves a row alone unless the archive has a newer text of
    it, or another incarnation. The rows in ``taken_back`` count as hidden, and
    those in ``left_alone`` stay as they are, but a raw memory among them still
    takes a correction that the archive has. Those in ``reopened`` are closed
    here for no other reason than one that this restore undoes, so they go back.
    ``closed_by`` says which revised memories a row was closed by. It has their
    earlier texts, so it is no reason to keep the later ones.
    """
    from sibyl_core.migrate.source_integrity import validate_integrity_archive

    if clean_graph_auxiliary and (not clean or kind is not SourceKind.GRAPH_ENTITY):
        raise ValueError("graph companion cleanup requires a scoped clean graph restore")
    if global_scope and kind is not SourceKind.RAW_CAPTURE:
        raise ValueError("global restore scope is only supported for the shared raw source store")
    rows, states, associations = validate_integrity_archive(
        payload, kind=kind, organizations=organizations
    )
    if kind is SourceKind.GRAPH_ENTITY:
        # The upgrade that added these columns filled the server's rows the same way.
        for row in rows:
            snapshot = (row.get("attributes") or {}).get("metadata")
            row.update(missing_work_item_columns({**row, "snapshot": snapshot}))
    table, org_field = source_table(kind)
    vector_field = "name_embedding" if kind is SourceKind.GRAPH_ENTITY else "embedding"
    vector_size = await fetch_vector_field_dimension(execute_query, table, vector_field)
    incoming_rows = {(row[org_field], row["uuid"]): row for row in rows}
    incoming_states = {(state["organization_id"], state["source_id"]): state for state in states}
    incoming_associations = {
        (row["organization_id"], row["target_id"]): row for row in associations
    }
    plan = SourceRestorePlan(
        kind=kind, cleanup=[], batches=[], restored=[], conflicts=[], present=set()
    )
    # Identities whose destination row this restore deletes before it writes.
    retired: set[tuple[str, str]] = set()
    replaced_texts: set[str] = set()

    def vacated(holder: tuple[object, object]) -> bool:
        """Whether this restore deletes the source holding a physical key first."""
        return holder in retired or (
            clean and (global_scope or holder[0] in organizations) and holder not in incoming_states
        )

    # Units without an incoming row only retire destination rows. Planning and
    # writing them first frees any physical key a later unit's row reuses. Facts and
    # names are planned after their entries, and passages after both, because a long
    # fact has some too. They are those of the archive and any others that are stored
    # here, whether the archive lists them as deleted or not at all.
    # A clean restore deletes every row that isn't listed, so it has no unit.
    drawn_from = {
        key: entry
        for key, row in incoming_rows.items()
        if (entry := (key[0], str(_entry_of(row)))) in incoming_rows
    }
    cut_from = {
        key: entry
        for key, entry in drawn_from.items()
        if incoming_rows[key].get("entity_type") == "passage"
    }
    if kind is SourceKind.GRAPH_ENTITY:
        entries = [key for key in incoming_states if key not in cut_from]
        for key, entry in (await _stored_for(execute_query, _PASSAGES, entries)).items():
            has_unit = key in incoming_states or not clean
            if has_unit and key not in incoming_rows and entry in incoming_states:
                cut_from[key] = entry
    # A passage can name another passage, or itself. That one is a row like any other.
    cut_from = {key: entry for key, entry in cut_from.items() if entry not in cut_from}

    def place(key: tuple[str, str]) -> tuple[bool, ...]:
        return key in cut_from, key in drawn_from, key in incoming_rows

    keys = sorted({*incoming_states, *cut_from}, key=lambda key: (place(key), key))
    decided: dict[tuple[str, str], _UnitDecision] = {}
    # The entries that were edited since the archive and get their text back from there.
    undone: set[tuple[str, str]] = set()
    retirements: list[_UnitBatch] = []
    facts_and_names: list[_UnitBatch] = []
    others: list[_UnitBatch] = []
    written = {(False, False, False): retirements, (False, True, True): facts_and_names}
    groups = [restore_batches([*group]) for _, group in groupby(keys, key=place)]
    for batch_keys in chain.from_iterable(groups):
        batches = written.get(place(batch_keys[0]), others)
        record_keys = {
            key: record_key
            for key in batch_keys
            if (record_key := _archive_record_key(incoming_rows.get(key), table)) is not None
        }
        units = [
            {"organization": key[0], "source": key[1], "kind": kind.value} for key in batch_keys
        ]
        projection, projection_parameters = _unit_state_projection(kind, units)
        read = normalize_records(
            await execute_query(
                f"""RETURN {{
                    LET $fenced = {projection};
                    RETURN {{
                        units: $fenced,
                        digest: crypto::sha256(type::string($fenced)),
                        occupants: $keys.map(|$key|
                            (SELECT {org_field} AS organization, uuid FROM type::record($key))[0]),
                        state_keys: $units.map(|$unit| type::string(type::record(string::concat(
                            'source_states:', crypto::sha256(type::string(
                                [$unit.organization, $unit.kind, $unit.source]))))))
                    }};
                }};""",
                units=units,
                keys=list(record_keys.values()),
                **projection_parameters,
            )
        )
        found = read[0].get("units") if len(read) == 1 else None
        occupants = read[0].get("occupants") if len(read) == 1 else None
        digest = read[0].get("digest") if len(read) == 1 else None
        state_keys = read[0].get("state_keys") if len(read) == 1 else None
        if (
            not isinstance(found, dict)
            or not all(isinstance(found.get(name), list) for name in _UNIT_COLLECTIONS)
            or not isinstance(state_keys, list)
            or len(state_keys) != len(batch_keys)
            or not isinstance(occupants, list)
            or len(occupants) != len(record_keys)
            or not isinstance(digest, str)
        ):
            raise ValueError("source archive restore read returned an invalid shape")
        occupant_at = dict(zip(record_keys.values(), occupants, strict=True))
        held_rows = _by_identity(found["rows"], org_field, "uuid")
        held_states = _by_identity(found["states"], "organization_id", "source_id")
        held_associations = _by_identity(found["associations"], "organization_id", "target_id")
        if kind is SourceKind.RAW_CAPTURE:
            replaced_texts |= {str(key[1]) for key, row in held_rows.items() if _later_text(row)}
        batch = _UnitBatch(units=units, digest=digest)
        for key, state_key in zip(batch_keys, state_keys, strict=True):
            previous_row = held_rows.get(key)
            source = drawn_from.get(key)
            stays = source in plan.staying or source in plan.drawn_here
            entry = cut_from.get(key) or (source if stays else None)
            decision = _decide_unit(
                kind=kind,
                record_key=record_keys.get(key),
                # What the archive doesn't know has no history but the one here.
                incoming_state=incoming_states.get(key) or held_states.get(key) or {},
                row=incoming_rows.get(key),
                association=incoming_associations.get(key),
                previous=held_states.get(key),
                previous_row=previous_row,
                prior_association=held_associations.get(key),
                skip_existing=skip_existing
                or (kind is SourceKind.GRAPH_ENTITY and key[1] in left_alone),
                # A raw memory that stays still takes a correction from the archive.
                keep_edited=keep_edited or key[1] in left_alone,
                taken_back=key[1] in taken_back,
                clean=clean,
                reopens=key[1] in reopened,
                redrawn=source in undone
                and (previous_row is None or bool(_entry_of(previous_row))),
                entry=decided[entry] if entry else None,
                entry_there=entry in plan.present,
            )
            decided[key] = decision
            if decision.write is not None:
                leave_out_misfit_vector(decision.write["record"], vector_field, vector_size)
                occupant = occupant_at.get(decision.write["key"]) if previous_row is None else None
                if occupant is not None and not vacated(
                    (occupant.get("organization"), occupant.get("uuid"))
                ):
                    raise ValueError("archive physical record identity conflicts with destination")
                batch.writes.append(decision.write)
                plan.restored.append(key[1])
                if (
                    previous_row
                    and _entry_of(previous_row) is None
                    and _text_of(previous_row) != _text_of(decision.write["record"])
                ):
                    undone.add(key)
            if decision.conflict is not None and key in incoming_states:
                plan.conflicts.append(_conflict(key, decision.conflict))
            if decision.delete is not None:
                batch.deletes.append(decision.delete)
                if batches is retirements:
                    retired.add(key)
            if decision.ledger is not None:
                batch.ledger_writes.append(decision.ledger)
            if decision.retire_association:
                batch.retired_associations.append({"organization": key[0], "source": key[1]})
            if decision.association is not None:
                batch.association_writes.append(decision.association)
            if decision.write is not None or (previous_row is not None and decision.delete is None):
                plan.present.add(key)
                if decision.held_back and not skip_existing:
                    plan.staying.add(key)
                if decision.drawn_here:
                    plan.drawn_here.add(key)
                if (
                    kind is SourceKind.GRAPH_ENTITY
                    and previous_row is not None
                    and decision.conflict
                    and not decision.write
                    and _entry_of(previous_row) is None
                ):
                    plan.still_named |= captures_named_by(previous_row).difference(
                        closed_by.get(key[1], ())
                    )
                state = decision.ledger or held_states.get(key)
                if (
                    state is not None
                    and not state["deleted"]
                    and decision.conflict != _DELETED_SINCE
                    # An older deletion from the archive can win over an edit here.
                    and not (decision.write and decision.write["record"].get("deleted_at"))
                ):
                    plan.current[key] = (state["incarnation"], state["generation"])
            else:
                plan.absent.add(key)
            if decision.write is not None:
                plan.unique_writes.append(
                    UniqueWrite(table, decision.write["record"], target=decision.write["key"])
                )
            if decision.write is not None or decision.ledger is not None:
                # Writing a source row upserts its ledger state through an event.
                plan.unique_writes.append(
                    UniqueWrite(
                        "source_states",
                        {"organization_id": key[0], "source_kind": kind.value, "source_id": key[1]},
                        target=str(state_key),
                    )
                )
            if decision.association is not None:
                plan.unique_writes.append(
                    UniqueWrite(
                        "memory_derivations",
                        decision.association,
                        identity=("organization_id", "target_kind", "target_id"),
                    )
                )
            if decision.delete is not None:
                plan.vacated.add(decision.delete)
        if batch.changes_anything():
            batches.append(batch)
    # An entry is written after its facts and names. If the restore stops in between, it
    # still has the later text, so the next run brings them back for the same reason.
    plan.batches += [*retirements, *facts_and_names, *others]

    if clean and kind is SourceKind.GRAPH_ENTITY:
        # What was drawn since from an entry that stays isn't in the archive.
        for what in (_FACTS_AND_NAMES, _PASSAGES):
            stored = await _stored_for(execute_query, what, plan.staying | plan.drawn_here)
            plan.staying |= stored.keys() - incoming_states.keys()
    kept: set[tuple[object, object]] = {*incoming_states, *plan.staying}
    if clean_graph_auxiliary:
        # Those to an entry that goes are deleted with it.
        kept_links = {
            *await _stored_for(execute_query, _LINKS, plan.staying),
            *await _stored_for(execute_query, _DRAWN_LINKS, plan.drawn_here),
        }
        for companion in ("relates_to", "mentions", "episode"):
            plan.cleanup += await plan_cleanup(
                execute_query,
                companion,
                organization_field="group_id",
                scope="group_id IN $organizations",
                keep=(kept_links if companion == "relates_to" else set()).__contains__,
                organizations=organizations,
            )
    if clean:
        stay: Set[str] = frozenset()
        if kind is SourceKind.RAW_CAPTURE:
            kept |= await _still_closing(execute_query)
            # Without the withheld text nobody would know why the earlier ones stay
            # out, and an entry that has a later one stays as it is. An entry that
            # stays for another reason keeps its text the same way.
            since = await withheld_since(
                execute_query, replaced_texts, organizations=organizations, also=left_alone
            )
            stay = since.texts | since.before | since.after | left_alone
        plan.cleanup += await plan_cleanup(
            execute_query,
            table,
            organization_field=org_field,
            scope="true" if global_scope else f"{org_field} IN $organizations",
            keep=lambda identity: identity in kept or identity[1] in stay,
            **({} if global_scope else {"organizations": organizations}),
        )
    for page in plan.cleanup:
        plan.vacated.update(page.keys)
    return plan


async def apply_source_restore(execute_query: SurrealExecute, plan: SourceRestorePlan) -> None:
    """Send a planned restore, one bounded transaction at a time.

    Clean deletes go first, so a unit whose row reuses a vacated physical key
    finds it free. Each transaction refuses to commit when what it was planned
    against has moved. A unit's row, ledger state and derivation association
    always commit together, so a failure partway leaves whole units behind,
    and running the same restore again finishes it: units already restored
    read as unchanged and are skipped.
    """
    await apply_cleanup(execute_query, plan.cleanup)
    _, org_field = source_table(plan.kind)
    for batch in plan.batches:
        projection, projection_parameters = _unit_state_projection(plan.kind, batch.units)
        writes, write_parameters = _source_write_statements(plan.kind, org_field, batch)
        await execute_query(
            f"""BEGIN TRANSACTION;
            LET $fenced = {projection};
            IF crypto::sha256(type::string($fenced)) != $expected {{
                THROW '{_DESTINATION_CHANGED}';
            }};
            {writes}
            COMMIT TRANSACTION;
            """,
            kind=plan.kind.value,
            expected=batch.digest,
            deletes=batch.deletes,
            writes=native_archive_parameters(batch.writes),
            ledger_writes=batch.ledger_writes,
            association_writes=batch.association_writes,
            retired_associations=batch.retired_associations,
            **projection_parameters,
            **write_parameters,
        )


async def restore_source_integrity(
    execute_query: SurrealExecute,
    payload: object,
    *,
    kind: SourceKind,
    organizations: list[str],
    clean: bool = False,
    skip_existing: bool = True,
    global_scope: bool = False,
    clean_graph_auxiliary: bool = False,
) -> dict[str, Any]:
    """Restore complete source units without lowering destination trust history.

    Every write is planned before the first one is sent, and each goes out in
    a bounded, fenced transaction; see ``apply_source_restore``.
    """
    plan = await plan_source_restore(
        execute_query,
        payload,
        kind=kind,
        organizations=organizations,
        clean=clean,
        skip_existing=skip_existing,
        global_scope=global_scope,
        clean_graph_auxiliary=clean_graph_auxiliary,
    )
    await check_unique_writes(execute_query, plan.unique_writes, vacated=plan.vacated)
    await apply_source_restore(execute_query, plan)
    return {"restored_source_ids": plan.restored, "conflicts": plan.conflicts}
