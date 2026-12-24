"""A task and the notes that its project's people read are in one project.

A note names its readers by the project it is in, unless it has a scope of its
own. So when a task moves, the notes that the people of its old project read
go along, passages included, and those readers change with the task's. A note
for anybody else, private or a team's or another project's, stays as it is.
"""

from __future__ import annotations

from sibyl_core.backends.surreal.in_clumps import IN_CLUMP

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
# found and `$updated` the row it left, if any.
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
    attributes.scope_key = IF (attributes.memory_scope ?? memory_scope) = 'project' THEN
        $project
    ELSE
        attributes.scope_key
    END,
    updated_at = $patch.updated_at,
    attributes.updated_at = $patch.updated_at,
    revision += 1
RETURN NONE;
"""
