"""Mark the memories whose last correction still has rows to reach.

A correction sets the mark in the write that saves the memory, and takes it
away once every row made from the memory has the change. What is still marked is
finished by the minute job (services.unfinished_corrections).

An upgrade and a restore can't tell which corrections were interrupted, so they
mark every memory that was ever corrected. Finishing one that was finished
before writes nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from sibyl_core.backends.surreal.schema_version import SurrealExecute

CORRECTION_DUE_INDEX = "idx_raw_captures_correction_due"
CORRECTION_DUE_DEFINITIONS = (
    "DEFINE FIELD IF NOT EXISTS correction_due_at ON raw_captures TYPE option<datetime>",
    # Finished corrections have no value, so a range over this index reads only the marked ones.
    f"DEFINE INDEX IF NOT EXISTS {CORRECTION_DUE_INDEX} ON raw_captures FIELDS correction_due_at",
)
_BATCH_SIZE = 200


async def mark_corrected_captures(
    execute_query: SurrealExecute, organizations: Sequence[str] | None = None
) -> None:
    """Have every correction of these organizations, or of all, looked at once more."""
    within = "" if organizations is None else "AND organization_id IN $organizations"
    corrected = await execute_query(
        f"SELECT VALUE id FROM raw_captures WHERE metadata.correction_history[0] != NONE {within};",
        organizations=organizations,
    )
    captures = corrected if isinstance(corrected, list) else []
    now = datetime.now(UTC)
    for start in range(0, len(captures), _BATCH_SIZE):
        await execute_query(
            "UPDATE $captures SET correction_due_at = $now RETURN NONE;",
            captures=captures[start : start + _BATCH_SIZE],
            now=now,
        )
