"""Write conflicts bind source snapshots to transactions on derived records."""

SOURCE_STATE_WITNESS_DEFINITION = """
DEFINE FIELD IF NOT EXISTS validation_write_witness ON source_states TYPE option<string>;
"""

# A no-op UPDATE does not enlist a write conflict in native SurrealDB. The
# random value is bookkeeping only and must be omitted from evidence hashes.
SOURCE_STATE_WRITE_WITNESS = """
FOR $source_state IN $source_states_to_fence {
    UPDATE $source_state.id SET validation_write_witness = type::string(rand::uuid());
};
"""


def advance_graph_state(identity: str) -> str:
    """Move one graph entity's ledger to its next generation, for the `$org` in scope.

    `identity` is the SurrealQL expression of the entity's uuid. The row is
    addressed by the record key its writer gives it, so the statement reads
    one row inside a `FOR` too, where 4.0 reads the whole ledger for a filter
    on the identity. The filter that stays only confirms the row's owner.
    """
    return f"""
        UPDATE type::record(string::concat('source_states:',
            crypto::sha256(type::string([$org, 'graph_entity', {identity}]))))
            SET generation += 1
            WHERE organization_id=$org AND source_kind='graph_entity' AND source_id={identity};
    """
