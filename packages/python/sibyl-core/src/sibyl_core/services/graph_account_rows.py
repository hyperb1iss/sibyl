"""Which private rows of an organization go together with deleted accounts.

Deleting is final, so a row goes only if it proves that it belongs to one of
them. All of its parts have to say that it is private, and whoever they name as
a reader or a writer has to be one and the same account. Then it needs one of
two proofs:

- It names its writer.
- It names no writer, but the entry it was made from or the task it is about,
  and that one goes too. Names found in a text, what a finished task taught and
  notes that came over MCP are such rows. A note must also be as it was saved.
  When a task leaves its project, or `migrate scope-backfill` looks for readers,
  the notes of everybody become private to the task's only reader.

Any other row stays, also when nothing speaks against it. Its private scope only
says who reads it. That can be whoever took it out of a project, or the
organization's owner, who gets what the migration finds no other reader for.

An entry or a task that is gone is no proof, because what is left of it can be
the note of somebody else. So a row is never deleted later than the one it needs
as its proof.
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from typing import TYPE_CHECKING

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_common import normalize_graph_records, parsed_json

if TYPE_CHECKING:
    from sibyl_core.services.graph_client import SurrealGraphClient

_IN_ATTRIBUTES = (
    "memory_scope",
    "principal_id",
    "scope_key",
    "created_by",
    "source_entity_id",
    "task_id",
    METADATA_COPY_KEY,
)


async def private_rows_going_with(
    client: SurrealGraphClient, accounts: Set[str], *, group_id: str
) -> dict[str, dict[str, object]]:
    """The rows to delete with these accounts: each id, and the stored row it was read from.

    Delete them in this order. Then a run that stops on the way leaves every row
    its proof, and the next one finds the rest.
    """
    # An OR here would read the whole table on the embedded engine.
    rows = normalize_graph_records(
        await client.execute_query(
            "SELECT id AS record, uuid, entity_type, revision ?? 1 AS revision, "
            "memory_scope, created_by, task_id, "
            f"{', '.join(f'attributes.{key}' for key in _IN_ATTRIBUTES)} "
            "FROM entity WITH INDEX idx_entity_memory_scope "
            "WHERE memory_scope = 'private' AND group_id = $group_id "
            "AND [attributes.principal_id, attributes.scope_key] CONTAINSANY $accounts;",
            group_id=group_id,
            accounts=sorted(accounts),
        )
    )
    going: dict[str, dict[str, object]] = {}
    parts: dict[str, tuple[set[str], dict[str, object]]] = {}
    for row in rows:
        said = _said(row)
        if said is None or not _names_only_one_of(accounts, said):
            continue
        as_read = {"record": row["record"], "revision": row["revision"]}
        if said["created_by"]:
            going[str(row["uuid"])] = as_read
        elif _as_it_was_saved(row) and (part_of := said["source_entity_id"] | said["task_id"]):
            parts[str(row["uuid"])] = (part_of, as_read)
    # A name can be from a note, and the note about a task.
    while proven := [uuid for uuid, (part_of, _) in parts.items() if part_of <= going.keys()]:
        going |= {uuid: parts.pop(uuid)[1] for uuid in proven}
    return dict(reversed(going.items()))


def _as_it_was_saved(row: Mapping[str, object]) -> bool:
    """Whether a note still has the readers it was saved with. A change of them raises `revision`.

    Any other row without a writer was made from what it names, whoever reads it.
    """
    return row["entity_type"] != EntityType.NOTE.value or row["revision"] == 1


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
        key: {str(part[key]) for part in parts if part.get(key) not in (None, "")}
        for key in _IN_ATTRIBUTES
    }


def _names_only_one_of(accounts: Set[str], said: Mapping[str, set[str]]) -> bool:
    """Whether a row is private, and all its readers and writers are one of the accounts."""
    people = said["principal_id"] | said["scope_key"] | said["created_by"]
    return (
        said["memory_scope"] == {MemoryScope.PRIVATE.value}
        and len(people) == 1
        and people <= accounts
    )
