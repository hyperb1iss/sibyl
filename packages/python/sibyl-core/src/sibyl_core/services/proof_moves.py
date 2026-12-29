"""Keep the proof of a protected entry on the words and the readers that it has.

A copy that was shared or promoted is shown only while its association names the
text and the audience that are stored, see `graph_target_digest`. The same holds
for a passage or a fact that was drawn from one. So a write that changes either
takes the association along, in the transaction that changes the row.

Nothing but the digest moves. What an entry was made from, and by whose authority,
stays as it was, so a correction of the original closes an edited copy like any
other. An entry that wasn't proven before the write isn't proven after it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sibyl_core.backends.surreal.schema_source_witness import advance_graph_state
from sibyl_core.errors import SharedByAnotherError
from sibyl_core.models.entities import Entity
from sibyl_core.services.bookkeeping import FACTS_DUE
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_entity_store import (
    _CONTENT_MIRRORS_DESCRIPTION_TYPES,
    _merged,
)
from sibyl_core.services.graph_records import entity_from_surreal_row, observed_row

_WORDS = frozenset({"name", "description", "content"})

_LOAD_PROOF = """
RETURN {
    LET $proofs = SELECT body_sha256, principal_id FROM memory_derivations
        WHERE organization_id = $group_id AND target_kind = 'graph_entity'
            AND target_id = $uuid AND active = true;
    RETURN IF array::len($proofs) = 1 THEN {
        proof: $proofs[0],
        row: (SELECT * OMIT embedding, name_embedding FROM entity
            WHERE group_id = $group_id AND uuid = $uuid LIMIT 1)[0]
    } END;
};
"""

# Runs in the transaction that updates an entity, where `$updated` is the row that
# it left, if any, and `$proof` has the digests before and after. A new generation
# closes what was drawn from the entry until it is drawn again, because that has
# the words and the readers from before. A copy is marked for that, see `redraw_copy`.
MOVE_PROOF = f"""
IF $updated AND $proof.before != $proof.after {{
    LET $org = $group_id;
    {advance_graph_state("$uuid")}
    UPDATE memory_derivations SET body_sha256 = $proof.after
        WHERE organization_id = $group_id AND target_kind = 'graph_entity'
            AND target_id = $uuid AND active = true AND body_sha256 = $proof.before
        RETURN NONE;
    UPDATE (SELECT VALUE id FROM entity WHERE uuid = $uuid)
        SET attributes.{FACTS_DUE} = revision
        WHERE group_id = $group_id AND attributes.reflection_identity != NONE
        RETURN NONE;
}};
"""


def _row_as_updated(row: Mapping[str, Any], patch: Mapping[str, Any], *, mirrors: bool) -> Entity:
    """The entity that `EntityManager.update` leaves of a stored row.

    A row without a description shows its summary, which an update writes anew.
    """
    after = _merged(row, patch)
    after["summary"] = str(after.get("description") or "")[:500] or after.get("name")
    if mirrors and after.get("entity_type") in _CONTENT_MIRRORS_DESCRIPTION_TYPES:
        after["content"] = after.get("description")
    return entity_from_surreal_row(after)


async def proof_move(
    client: SurrealGraphClient,
    entity_id: str,
    patch: Mapping[str, Any],
    *,
    group_id: str,
    mirrors: bool,
) -> dict[str, object] | None:
    """The `$proof` of an update to words or readers, and the row that it was decided on.

    An entry whose proof doesn't fit what is stored was closed before, so it has none.
    One that says what is stored already has one, because another update can come first.
    """
    # Validating a proof imports the managers that write one.
    from sibyl_core.services.graph_derivations import (
        TARGET_READER_KEYS,
        graph_target_digest,
        same_target_readers,
    )

    attributes = patch.get("attributes") or {}
    if _WORDS.isdisjoint(patch) and not any(key in attributes for key in TARGET_READER_KEYS):
        return None
    found = normalize_graph_records(
        await client.execute_query(_LOAD_PROOF, group_id=group_id, uuid=entity_id)
    )
    row, proof = (found[0].get("row"), found[0].get("proof")) if found else (None, None)
    if not isinstance(row, Mapping) or not isinstance(proof, Mapping):
        return None
    stored = entity_from_surreal_row(row)
    updated = _row_as_updated(row, patch, mirrors=mirrors)
    # A route that can change the readers has to put its caller here, from the credentials
    # and never from the request. Without one it's a job of the server.
    editor = patch.get("modified_by")
    if editor not in (None, proof["principal_id"]) and not same_target_readers(stored, updated):
        raise SharedByAnotherError
    before = graph_target_digest(stored)
    if proof["body_sha256"] != before:
        return None
    return {"row": observed_row(stored), "before": before, "after": graph_target_digest(updated)}


def proof_of_change(row: Entity, values: Mapping[str, Any]) -> dict[str, str] | None:
    """The digests of a protected row as it was read, and with these values on it."""
    from sibyl_core.services.graph_derivations import graph_target_digest

    if not row.derivation_required:
        return None
    metadata = {**row.metadata, **values.get("metadata", {})}
    changed = Entity.model_validate({**row.model_dump(), **values, "metadata": metadata})
    return {"before": graph_target_digest(row), "after": graph_target_digest(changed)}


__all__ = ["MOVE_PROOF", "proof_move", "proof_of_change"]
