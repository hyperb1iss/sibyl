"""Which private rows of an organization go together with deleted accounts.

Deleting is final, so a row goes only if it proves that it belongs to one of
them. All of its parts have to say that it is private, and whoever they name as
a reader or a writer has to be one and the same account. Then it needs one of
two proofs:

- It names its writer.
- It names no writer, but the entry it was made from or the task it is part of,
  and that one goes too. Names found in a text, what a finished task taught and
  notes that came over MCP until 1.9.1 are such rows. A note must also be as it was
  saved.
  When a task leaves its project, or `migrate scope-backfill` looks for readers,
  the notes of everybody become private to the task's only reader.

Only what the server alone writes is a proof. `task_id` is one on the parts of a
task (see `is_part_of_task`), and says anything on other rows, because whoever
edits them can set it. A field that is read here must not become one that a
request can set. `test_what_only_the_server_writes_store` tries that with the
routes and tools it lists, so a new way to write entries belongs in its list.

Any other row stays, also when nothing speaks against it. Its private scope only
says who reads it. That can be whoever took it out of a project, or the
organization's owner, who gets what the migration finds no other reader for.

An entry or a task that is gone is no proof, because what is left of it can be
the note of somebody else. So a row is never deleted later than the one it needs
as its proof.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Set
from typing import TYPE_CHECKING, NamedTuple

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_common import normalize_graph_records, parsed_json
from sibyl_core.services.graph_records import is_part_of_task

if TYPE_CHECKING:
    from sibyl_core.services.graph_client import SurrealGraphClient

_IN_ATTRIBUTES = (
    "memory_scope",
    "principal_id",
    "scope_key",
    "created_by",
    "source_entity_id",
    "task_id",
    "scope_backfill_source",
    METADATA_COPY_KEY,
)


class GoingRow(NamedTuple):
    """The stored rows of an id as they were read, and the ids that are its proof."""

    as_read: list[dict[str, object]]
    needs: set[str]


async def private_rows_going_with(
    client: SurrealGraphClient, accounts: Set[str], *, group_id: str
) -> dict[str, GoingRow]:
    """What to delete with these accounts, by id.

    Delete it in this order, and leave what a row needs for as long as the row
    is there. Then a run that stops on the way leaves every row its proof, and
    the next one finds the rest.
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
    # Some releases stored an id twice.
    stored: defaultdict[str, list[Mapping[str, object]]] = defaultdict(list)
    for row in rows:
        stored[str(row["uuid"])].append(row)
    waiting: dict[str, GoingRow] = {}
    for uuid, copies in stored.items():
        needs = [_needs(accounts, copy) for copy in copies]
        if None not in needs:
            as_read = [{"record": copy["record"], "revision": copy["revision"]} for copy in copies]
            waiting[uuid] = GoingRow(as_read, set().union(*filter(None, needs)))
    going: dict[str, GoingRow] = {}
    # A name can be from a note, and the note about a task.
    while proven := [uuid for uuid, row in waiting.items() if row.needs <= going.keys()]:
        going |= {uuid: waiting.pop(uuid) for uuid in proven}
    return dict(reversed(going.items()))


def _needs(accounts: Set[str], row: Mapping[str, object]) -> set[str] | None:
    """The ids that have to go for this row to go: none if it names its writer.

    None is the answer of a row that has no proof.
    """
    from sibyl_core.migrate.scope_backfill import SOURCE_ORGANIZATION_OWNER

    said = _said(row)
    if said is None or not _names_only_one_of(accounts, said):
        return None
    # The owner got this one because it named no writer, so one that it names
    # now isn't who wrote it.
    if SOURCE_ORGANIZATION_OWNER in said["scope_backfill_source"]:
        return None
    if said["created_by"]:
        return set()
    entity_type, uuid = str(row["entity_type"]), str(row["uuid"])
    # A change of a note's readers raises its revision. Any other part was made
    # from what it names, whoever reads it.
    if entity_type == EntityType.NOTE.value and row["revision"] != 1:
        return None
    tasks = {
        task
        for task in said["task_id"]
        if is_part_of_task(task, entity_type=entity_type, entity_id=uuid)
    }
    return said["source_entity_id"] | tasks or None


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
