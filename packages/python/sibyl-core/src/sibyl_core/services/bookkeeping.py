"""What a stored row gains without being edited.

Four kinds of write put down what happened around a row and leave its text,
scope and lifecycle as they were: a recall is counted (usage._STAMP_SET), a
task moves its project (EntityManager.write_bookkeeping), a memory's probes
are asked (rehearsal.store_probe_receipt), and a vector arrives. None of them
raises the revision, and any of them can land between two reads of one row.

A comparison that asks whether a row was edited leaves these fields out, as
columns and inside the row's metadata. An edit moves the revision, which every
such comparison keeps. That is also why updated_at may be left out for an
entity: activity moves it alone, and an edit never does. Captures take no
activity, so theirs are the counts and the vector only.

A write that replaces a row leaves them as the row has them, since it read the
row earlier, or not at all.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from sibyl_core.memory_pipeline.structure import (
    PROBE_LAST_REPLAY_METADATA_KEY,
    PROBE_REHEARSAL_METADATA_KEY,
)
from sibyl_core.services.usage import USAGE_STAMP_FIELDS

# All that EntityManager.write_bookkeeping accepts; it adds updated_at itself.
ACTIVITY_FIELDS: Final = frozenset(
    {"completed_tasks", "in_progress_tasks", "last_activity_at", "total_tasks"}
)

ENTITY_BOOKKEEPING: Final = (
    USAGE_STAMP_FIELDS
    | ACTIVITY_FIELDS
    | {
        "embedding_metadata",
        "name_embedding",
        "updated_at",
        PROBE_LAST_REPLAY_METADATA_KEY,
        PROBE_REHEARSAL_METADATA_KEY,
    }
)
CAPTURE_BOOKKEEPING: Final = USAGE_STAMP_FIELDS | {"embedding", "embedding_metadata"}


def without_bookkeeping(
    values: Mapping[str, Any] | None, bookkeeping: frozenset[str]
) -> dict[str, Any]:
    """A row, or its metadata, with only the fields that an edit writes."""
    return {key: value for key, value in (values or {}).items() if key not in bookkeeping}


def _edited_fields(bookkeeping: frozenset[str], metadata: str) -> str:
    return "* OMIT " + ", ".join(f"{key}, {metadata}.{key}" for key in sorted(bookkeeping))


# What a statement selects to hash a row, or compare it, for edits alone.
EDITED_ENTITY_FIELDS: Final = _edited_fields(ENTITY_BOOKKEEPING, "attributes")
EDITED_CAPTURE_FIELDS: Final = _edited_fields(CAPTURE_BOOKKEEPING, "metadata")
