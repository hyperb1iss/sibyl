"""Change stored rows while a server keeps serving them.

A migration reads a row, decides, and writes a while later. In between somebody
may edit that row or delete it. So a migration writes only the values it is
about, and only onto a row that is still as it was read: an edit made since
then stays, a row deleted since then stays deleted, and one saved again under
its title is a new row. The caller decides again about a row left out this way,
or leaves it to the next run.

A row's revision goes up, because who can read it is a change that those who
made something from the row have to notice. ``updated_at`` stays, because nobody
edited it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import raise_on_error
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_entity_store import heal_entity_metadata_snapshots
from sibyl_core.services.graph_records import observed_row, still_as_read
from sibyl_core.services.proof_moves import MOVE_PROOF, proof_of_change

if TYPE_CHECKING:
    from sibyl_core.models.entities import Entity
    from sibyl_core.services.graph_client import SurrealGraphClient


@dataclass(frozen=True, slots=True)
class RowChange:
    """Values to write onto one row as it was read; None takes a value off."""

    row: Entity
    metadata: dict[str, Any]
    columns: dict[str, Any] = field(default_factory=dict)


async def write_unchanged_rows(
    client: SurrealGraphClient,
    groups: Sequence[Sequence[RowChange]],
    *,
    group_id: str,
    operation: str,
) -> set[str]:
    """Write every group whose rows are all still as they were read.

    Returns the ids of the rows it wrote.

    A group is written whole or not at all, and everything lands in one
    transaction, so a failure leaves nothing half done. A row belongs to one
    change. A shared copy stays open to the people who have it, see `proof_moves`.

    Only the values are written, because reading a row and storing it again is
    not the same row: a missing description comes back filled from the summary,
    and what was taken out of a row counts as outdated once its text differs.
    """
    changes = [change for group in groups for change in group]
    if not changes:
        return set()
    # The oldest rows keep a JSON copy of their metadata, and reading one fills
    # an empty value from it. So a value taken off has to leave the copy too.
    await heal_entity_metadata_snapshots(
        client,
        [{"uuid": change.row.id, "attributes": change.metadata} for change in changes],
        group_id=group_id,
    )
    stored, lookups = clumped(
        "SELECT id, uuid, revision FROM entity WHERE group_id = $group_id AND uuid IN $uuids",
        "uuids",
        [change.row.id for change in changes],
    )
    columns = "".join(
        f"{name} = IF '{name}' IN $columns {{ $change.columns.{name} }} ELSE {{ {name} }}, "
        for name in sorted({name for change in changes for name in change.columns})
    )
    result = await client.execute_query_raw(
        f"""
        BEGIN TRANSACTION;
        LET $rows = {stored};
        LET $unchanged =
            (SELECT VALUE uuid FROM $rows WHERE {still_as_read("$changes[uuid].row")});
        LET $left = array::distinct((
            SELECT VALUE $changes[$this].group
            FROM array::complement(object::keys($changes), $unchanged)
        ));
        FOR $row IN $rows {{
            LET $change = $changes[$row.uuid];
            IF $change.group NOT IN $left {{
                LET $columns = object::keys($change.columns);
                UPDATE $row.id SET
                    attributes = object::from_entries(array::concat(
                        object::entries(attributes ?? {{}}),
                        object::entries($change.metadata)
                    )),
                    {columns}
                    revision = (revision ?? 0) + 1
                RETURN NONE;
                IF $change.proof {{
                    LET $uuid = $row.uuid;
                    LET $proof = $change.proof;
                    LET $updated = true;
                    {MOVE_PROOF}
                }};
            }};
        }};
        SELECT uuid FROM $rows WHERE $changes[uuid].group NOT IN $left;
        COMMIT TRANSACTION;
        """,
        group_id=group_id,
        changes={
            change.row.id: {
                "group": index,
                "row": observed_row(change.row),
                "metadata": change.metadata,
                "columns": change.columns,
                "proof": proof_of_change(
                    change.row, {**change.columns, "metadata": change.metadata}
                ),
            }
            for index, group in enumerate(groups)
            for change in group
        },
        **lookups,
    )
    raise_on_error(result, query=f"{operation}:{group_id}")
    return {str(row["uuid"]) for row in normalize_graph_records(result)}


__all__ = ["RowChange", "write_unchanged_rows"]
