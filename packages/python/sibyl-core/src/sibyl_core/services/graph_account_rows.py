"""Which private rows of an organization go together with deleted accounts.

Deleting is final, so in doubt a row stays. A private scope names who reads a
row, and that isn't always who wrote it: a note is read by the readers of its
task, and `migrate scope-backfill` gives the organization's owner what nobody
else can be found for.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Set
from itertools import chain
from typing import TYPE_CHECKING

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.migrate.scope_backfill import SCOPE_BACKFILL_SOURCE_KEY, SOURCE_ORGANIZATION_OWNER
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_common import normalize_graph_records, parsed_json

if TYPE_CHECKING:
    from sibyl_core.services.graph_client import SurrealGraphClient

_READERS = ("principal_id", "scope_key")
_IN_ATTRIBUTES = (
    "memory_scope",
    *_READERS,
    "created_by",
    "source_entity_id",
    "task_id",
    SCOPE_BACKFILL_SOURCE_KEY,
    METADATA_COPY_KEY,
)


async def private_rows_going_with(
    client: SurrealGraphClient, accounts: Set[str], *, group_id: str
) -> dict[str, dict[str, object]]:
    """The rows to delete with these accounts: each id, and the stored row it was read from.

    A row without a writer was made from another entry, or belongs to a task. It
    stays as long as that one does.
    """
    # An OR here would read the whole table on the embedded engine.
    rows = normalize_graph_records(
        await client.execute_query(
            "SELECT id AS record, uuid, revision ?? 1 AS revision, memory_scope, created_by, "
            f"{', '.join(f'attributes.{key}' for key in _IN_ATTRIBUTES)} "
            "FROM entity WITH INDEX idx_entity_memory_scope "
            "WHERE memory_scope = 'private' AND group_id = $group_id "
            "AND [attributes.principal_id, attributes.scope_key] CONTAINSANY $accounts;",
            group_id=group_id,
            accounts=sorted(accounts),
        )
    )
    going: dict[str, dict[str, object]] = {}
    part_of: dict[str, set[str]] = {}
    for row in rows:
        said = _said(row)
        if said is None or not _belongs_to(accounts, said):
            continue
        uuid = str(row["uuid"])
        going[uuid] = {"record": row["record"], "revision": row["revision"]}
        if not _writers(said):
            part_of[uuid] = said["source_entity_id"] or said["task_id"]
    others = {*chain.from_iterable(part_of.values())} - going.keys()
    staying = await _stored(client, others, group_id=group_id)
    while staying:
        # A passage is part of a note, and the note of a task.
        staying = {uuid for uuid, named in part_of.items() if uuid in going and staying & named}
        for uuid in staying:
            del going[uuid]
    return going


def _said(row: Mapping[str, object]) -> dict[str, set[str]] | None:
    """What a row says about itself anywhere, or None when a part of it can't be read.

    The oldest rows hold a second copy of their metadata, maybe as text, and
    readers take from it what the row says nowhere else.
    """
    attributes = row.get("attributes")
    copy = attributes.get(METADATA_COPY_KEY) if isinstance(attributes, dict) else None
    if isinstance(copy, str) and copy:
        copy = parsed_json(copy)
        if copy is None:
            return None
    parts = [part for part in (row, attributes, copy) if isinstance(part, dict)]
    return {
        key: {str(part[key]) for part in parts if part.get(key) is not None}
        for key in _IN_ATTRIBUTES
    }


def _writers(said: Mapping[str, set[str]]) -> set[str]:
    return said["created_by"] - {""}


def _belongs_to(accounts: Set[str], said: Mapping[str, set[str]]) -> bool:
    """Whether every part of a row says that it is private to, and written by, these accounts."""
    readers = {who for key in _READERS for who in said[key]} - {""}
    return (
        said["memory_scope"] == {MemoryScope.PRIVATE.value}
        and SOURCE_ORGANIZATION_OWNER not in said[SCOPE_BACKFILL_SOURCE_KEY]
        and (readers | _writers(said)) <= accounts
    )


async def _stored(client: SurrealGraphClient, uuids: Collection[str], *, group_id: str) -> set[str]:
    lookup, params = clumped(
        "SELECT uuid FROM entity WHERE uuid IN $uuids AND group_id = $group_id",
        "uuids",
        sorted(uuids),
    )
    if not params:
        return set()
    rows = await client.execute_query(f"RETURN {lookup};", group_id=group_id, **params)
    return {str(row["uuid"]) for row in normalize_graph_records(rows)}
