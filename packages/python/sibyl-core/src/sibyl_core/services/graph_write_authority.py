"""Native owner and project guards for authenticated synchronous writes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sibyl_core.backends.surreal.schema import render_surreal_compatible_sql
from sibyl_core.errors import EntityExistsError, WriteRefusedError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.bookkeeping import EDITED_ENTITY_FIELDS
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_common import execute_graph_transaction, normalize_graph_records
from sibyl_core.services.graph_entity_store import (
    _ENTITY_BULK_UPSERT_QUERY,
    _enforce_entity_limits,
    _entity_record,
    _parsed_metadata_snapshot,
)
from sibyl_core.services.graph_records import _snapshot_without_owned_keys, entity_from_surreal_row
from sibyl_core.services.graph_task_notes import insert_where_they_belong

# How much of its content a new row takes for a description that nobody wrote.
DESCRIPTION_EXCERPT_CHARS = 500
_WORK_ITEM_TYPES = frozenset({"task", "epic", "project"})

_FINGERPRINT = f"crypto::sha256(type::string((SELECT {EDITED_ENTITY_FIELDS} FROM $existing)))"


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


async def replace_authorized_entity(
    client: SurrealGraphClient,
    entity: Entity,
    *,
    group_id: str,
    principal_id: str,
    project_id: str | None,
    can_read: Callable[[Entity], bool],
) -> Entity:
    """Commit only while the exact row authorized by this request still exists.

    A stored row that the caller may not read is somebody else's, whether or
    not it says whose. Whether they may still change a project they made was
    settled when the write took its id.
    """
    if not principal_id:
        raise WriteRefusedError("Protected entity writes require an authenticated principal")
    _enforce_entity_limits([entity])
    snapshots = await execute_graph_transaction(
        client,
        f"""
        LET $existing = SELECT * FROM entity WHERE uuid = $uuid;
        RETURN {{rows: $existing, sha256: {_FINGERPRINT}}};
        """,
        uuid=entity.id,
    )
    if len(snapshots) != 1:
        raise RuntimeError("Protected entity write returned an invalid snapshot")
    previous = snapshots[0].get("rows")
    if not isinstance(previous, list):
        raise RuntimeError("Protected entity write returned an invalid snapshot")
    fingerprint = snapshots[0].get("sha256")
    if not isinstance(fingerprint, str) or len(previous) > 1:
        raise EntityExistsError("Entity identity already exists with ambiguous ownership")
    record = _entity_record(entity, group_id=group_id)
    if previous:
        row = previous[0]
        if not isinstance(row, dict) or row.get("group_id") != group_id:
            raise EntityExistsError("Entity identity already exists in another organization")
        stored = entity_from_surreal_row(row)
        owner, project = row_author(stored), row_project(stored)
        if (
            (owner and owner != principal_id)
            or (project and project != project_id)
            or not (can_read(stored) or creates_project(stored, principal_id))
        ):
            raise EntityExistsError("Entity identity already exists under another owner or project")
        # Fold a legacy snapshot into the replacement, never mutate it before
        # the authority fence. The canonical upsert preserves flattened keys.
        attributes = row.get("attributes") or {}
        if not isinstance(attributes, dict):
            raise EntityExistsError("Entity identity already exists with invalid metadata")
        snapshot = _parsed_metadata_snapshot(attributes.get("metadata"))
        if snapshot is not None:
            preserved = {
                key: value
                for key, value in _snapshot_without_owned_keys(snapshot).items()
                if key not in attributes
            }
            incoming_attributes = record["attributes"]
            if not isinstance(incoming_attributes, dict):
                raise RuntimeError("Protected entity write generated invalid metadata")
            record["attributes"] = {**preserved, **incoming_attributes, "metadata": None}
    upsert = (
        render_surreal_compatible_sql(_ENTITY_BULK_UPSERT_QUERY, url=client._url)
        .strip()
        .rstrip(";")
    )

    async def insert(rows: list[Any], guard: str, params: dict[str, Any]) -> object:
        return await execute_graph_transaction(
            client,
            """
            BEGIN TRANSACTION;
            LET $result = {
            LET $existing = SELECT * FROM entity WHERE uuid = $uuid;
            IF """
            + _FINGERPRINT
            + """ != $fingerprint {
                RETURN {error: 'changed write authority'};
            };
            """
            + guard
            + "LET $written = ("
            + upsert
            + """);
            RETURN {row: $written[0]};
            };
            RETURN $result;
            COMMIT TRANSACTION;
            """,
            uuid=entity.id,
            fingerprint=fingerprint,
            rows=rows,
            **params,
        )

    results = normalize_graph_records(await insert_where_they_belong([record], insert))
    if len(results) == 1 and results[0].get("error") == "changed write authority":
        raise EntityExistsError("Entity identity already exists with changed write authority")
    if len(results) != 1:
        raise RuntimeError("Protected entity write returned no transaction receipt")
    written_row = results[0].get("row")
    if not isinstance(written_row, dict):
        raise RuntimeError("Protected entity write returned no transaction receipt")
    result = entity_from_surreal_row(written_row)
    if result.id != entity.id or type(result.revision) is not int or result.revision < 1:
        raise RuntimeError("Protected entity write returned an invalid transaction receipt")
    return result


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
