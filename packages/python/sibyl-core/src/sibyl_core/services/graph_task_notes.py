"""A task and the notes that its project's people read are in one project.

A note names its readers by the project it is in, unless it has a scope of its
own. So when a task moves, the notes that the people of its old project read
go along, passages included, and those readers change with the task's. A note
for anybody else, private or a team's or another project's, stays as it is.

A task outside every project is its writer's own, or for the readers it names,
and a note without a project would be its own writer's instead. So the notes that
leave with a task are stamped with the task's readers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from sibyl_core.backends.surreal.in_clumps import IN_CLUMP, clumped
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.services.graph_common import normalize_graph_records

type Record = dict[str, Any]
type Insert = Callable[[list[Record], str, dict[str, Any]], Awaitable[object]]

# How many clumps of notes get an index lookup each. What is left after them
# shares one lookup that reads the table.
_INDEXED_CLUMPS = 4


def _passages_in(clump: str) -> str:
    """The passages cut from a clump of notes, or none when there is no such clump."""
    return f"""(IF {clump} THEN (
        SELECT VALUE id FROM entity WITH INDEX idx_entity_projection_parent
        WHERE attributes.parent_entity_id IN {clump}
            AND group_id = $group_id AND entity_type = 'passage'
    ) ELSE [] END)"""


_PASSAGES = ",\n    ".join(
    [
        *(_passages_in(f"$clumps[{index}]") for index in range(_INDEXED_CLUMPS)),
        _passages_in(f"array::flatten(array::slice($clumps, {_INDEXED_CLUMPS}))"),
    ]
)

# Runs in the transaction that updates an entity, where `$before` is the row it
# found and `$updated` the row it left, if any. `$readers` holds the audience of
# a task that is leaving every project, and nothing on any other move.
NOTES_GO_ALONG = f"""
LET $home = $before.project_id;
LET $project = $updated[0].project_id;
LET $notes = IF $updated AND $project != $home THEN (
    SELECT id, uuid FROM entity WITH INDEX idx_entity_task
    WHERE task_id = $uuid AND group_id = $group_id AND entity_type = 'note'
        AND IF (attributes.memory_scope ?? memory_scope) = NONE THEN
            (attributes.project_id ?? project_id) = $home
        ELSE
            (attributes.memory_scope ?? memory_scope) = 'project'
                AND attributes.scope_key = $home AND $home != NONE AND $project != NONE
        END
) ELSE [] END;
LET $clumps = array::clump($notes.uuid, {IN_CLUMP});
LET $passages = array::flatten([
    {_PASSAGES}
]);
UPDATE array::concat($notes.id, $passages) SET
    project_id = $project,
    attributes.project_id = $project,
    attributes.scope_key = IF $readers.memory_scope != NONE THEN
        $readers.scope_key
    ELSE IF (attributes.memory_scope ?? memory_scope) = 'project' THEN
        $project
    ELSE
        attributes.scope_key
    END,
    attributes.principal_id = $readers.principal_id ?? attributes.principal_id,
    attributes.memory_scope = $readers.memory_scope ?? attributes.memory_scope,
    memory_scope = $readers.memory_scope ?? memory_scope,
    updated_at = $patch.updated_at,
    attributes.updated_at = $patch.updated_at,
    revision += 1
RETURN NONE;
"""

# Stops a block that stores rows when what they go with is not in the project they
# name, and answers which one it is in. The two writes leave the row they go with
# as it was. But only a transaction that wrote it conflicts with one that moves or
# deletes it, and an UPDATE that changes nothing writes nothing. A project that
# isn't text is answered as false, which reads back the same on every engine.
_WHERE_THEY_SAY = """
LET $holders = @holders@;
LET $found = object::from_entries($holders.map(|$row| [$row.uuid,
    IF string::concat($row.project ?? '') = ($row.project ?? '') THEN
        $row.project ?? ''
    ELSE
        false
    END
]));
IF $found != $projects { RETURN [{ holder_projects: $found }]; };
UPDATE $holders.id SET attributes.joined = rand::uuid() RETURN NONE;
UPDATE $holders.id SET attributes.joined = NONE RETURN NONE;
"""


async def insert_where_they_belong(records: Sequence[Record], insert: Insert) -> object:
    """Store ``records``, each note beside its task and each passage beside its note.

    ``insert`` gets the rows, the statements its block starts with, and their
    parameters. The writer read the task before it wrote the note, and the note
    before it cut the passages, and both can move or go in between. A row then
    takes the project that they are in now, and none is stored beside something
    that is gone. Beside something whose project isn't text, a row stays in the
    project it names.
    """
    rows = list(records)
    stored = {row["uuid"] for row in rows}
    projects: dict[str, str | bool] = {
        holder: row.get("project_id") or ""
        for row in rows
        if (holder := _holder(row)) and holder not in stored
    }
    if not projects:
        return await insert(rows, "", {})
    # A statement can't read the copy of its metadata that an older row holds, so
    # where only that can say which project it is in, the writer's word counts.
    lookup, params = clumped(
        "SELECT id, uuid, attributes.project_id ?? project_id"
        " ?? (IF attributes.metadata != NONE THEN $projects[uuid] END) AS project"
        " FROM entity WHERE uuid IN $holder_ids",
        "holder_ids",
        list(projects),
    )
    guard = _WHERE_THEY_SAY.replace("@holders@", lookup)
    while True:
        rows = [_in_project(row, projects.get(_holder(row) or "")) for row in rows]
        result = await insert(rows, guard, {**params, "projects": projects})
        answer = normalize_graph_records(result)
        found = answer[0].get("holder_projects") if answer else None
        if not isinstance(found, Mapping):
            return result
        for row in rows:
            if (holder := _holder(row)) in projects and holder not in found:
                raise EntityNotFoundError(
                    "Task" if row["entity_type"] == "note" else "Note", str(holder)
                )
        projects = dict(found)


def _holder(row: Record) -> str | None:
    """What a row goes with: a note its task, and a passage the note it was cut from."""
    if row["entity_type"] == "note":
        return row.get("task_id")
    attributes = row["attributes"]
    if row["entity_type"] == "passage" and attributes.get("source_entity_type") == "note":
        return attributes.get("parent_entity_id")
    return None


def _in_project(row: Record, project: str | bool | None) -> Record:
    """The row in ``project``, unless it names readers that are not a project's."""
    scope = row.get("memory_scope")
    if not isinstance(project, str) or scope not in (None, "project") or (scope and not project):
        return row
    moved = {"project_id": project or None} | ({"scope_key": project} if scope else {})
    return {**row, "project_id": project or None, "attributes": {**row["attributes"], **moved}}
