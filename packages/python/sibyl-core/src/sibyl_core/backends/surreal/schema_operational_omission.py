"""A retained omitted projection loses regeneration permission on deletion."""

CLEAR_OMISSION_EVENT = """DEFINE EVENT OVERWRITE clear_operational_omission ON entity
    WHEN $event = 'DELETE' THEN {
        LET $organization = $before.group_id;
        LET $target = $before.uuid;
        UPDATE (SELECT VALUE id FROM memory_derivations WHERE organization_id = $organization
            AND target_kind = 'graph_entity' AND target_id = $target
            AND operational_omission != NONE) SET operational_omission = NONE;
    };"""

OPERATIONAL_OMISSION_STATEMENTS = (
    "DEFINE FIELD IF NOT EXISTS operational_omission ON memory_derivations "
    "TYPE option<object> FLEXIBLE;",
    CLEAR_OMISSION_EVENT,
)
