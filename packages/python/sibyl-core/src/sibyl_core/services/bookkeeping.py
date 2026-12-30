"""What a stored row gains without being edited.

Seven kinds of write put down what happened around a row and leave its text,
scope and lifecycle as they were: a recall is counted (usage._STAMP_SET), a
task moves its project (EntityManager.write_bookkeeping), a memory's probes
are asked (rehearsal.store_probe_receipt), a vector arrives, an entry gets
another text than this one (content_raw_persistence.mark_texts_replaced), an
entry's facts are queued (revised_entries.queue_facts), and a correction has
reached every row (unfinished_corrections.settle_mark). None of them raises
the revision, and any of them can land between two reads of one row.

A comparison that asks whether a row was edited leaves these fields out, as
columns and inside the row's metadata. An edit moves the revision, which every
such comparison keeps. That is also why updated_at may be left out for an
entity: activity moves it alone, and an edit never does. Captures take no
activity, so theirs are the counts, the vector, the text that came after and the
mark of a correction.

A write that replaces a row leaves them as the row has them, since it read the
row earlier, or not at all.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from sibyl_core.memory_pipeline.source_lifecycle import TEXT_CHANGED_AT_KEY
from sibyl_core.memory_pipeline.structure import (
    PROBE_LAST_REPLAY_METADATA_KEY,
    PROBE_REHEARSAL_METADATA_KEY,
)
from sibyl_core.services.usage import USAGE_STAMP_FIELDS

# All that EntityManager.write_bookkeeping accepts; it adds updated_at itself.
ACTIVITY_FIELDS: Final = frozenset(
    {"completed_tasks", "in_progress_tasks", "last_activity_at", "total_tasks"}
)

# On an entry since its text or its return to recall was stored, until the queue has taken
# the job that draws its facts. The value is the revision of the memory that did it. A
# shared copy has one from an edit until all that is drawn from it is drawn again. There it
# is the copy's own revision, or how often that was tried and when to try again.
FACTS_DUE: Final = "facts_due"

ENTITY_BOOKKEEPING: Final = (
    USAGE_STAMP_FIELDS
    | ACTIVITY_FIELDS
    | {
        FACTS_DUE,
        "embedding_metadata",
        "name_embedding",
        "updated_at",
        PROBE_LAST_REPLAY_METADATA_KEY,
        PROBE_REHEARSAL_METADATA_KEY,
    }
)
# What an entity's metadata shows and no request may write.
UNREQUESTED_ENTITY_FIELDS: Final = ENTITY_BOOKKEEPING | {
    "created_by",
    "organization_id",
    "reflection_identity",
    TEXT_CHANGED_AT_KEY,
}
# Since when the entry made from a capture has another text, and the capture of that one
# when the same person wrote it for the same readers.
TEXT_REPLACED_AT: Final = "text_replaced_at"
TEXT_REPLACED_BY: Final = "text_replaced_by"
# Set while the last correction still has rows to reach. See schema_correction_due.
CORRECTION_DUE_AT: Final = "correction_due_at"
# A save of a capture never writes these. Its own copy may be older than they are.
KEPT_CAPTURE_FIELDS: Final = USAGE_STAMP_FIELDS | {TEXT_REPLACED_AT, TEXT_REPLACED_BY}
CAPTURE_BOOKKEEPING: Final = KEPT_CAPTURE_FIELDS | {
    CORRECTION_DUE_AT,
    "embedding",
    "embedding_metadata",
}


def without_bookkeeping(
    values: Mapping[str, Any] | None, bookkeeping: frozenset[str]
) -> dict[str, Any]:
    """A row, or its metadata, with only the fields that an edit writes."""
    return {key: value for key, value in (values or {}).items() if key not in bookkeeping}


def requested_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """What an entity takes of the metadata in a request, on every way in.

    A client that sends an entry back as it got it sends what only Sibyl writes
    along, so that is left out and never refused. With created_by, a request
    could name the author of a row that was stored without one.
    """
    return without_bookkeeping(metadata, UNREQUESTED_ENTITY_FIELDS)


def _edited_fields(bookkeeping: frozenset[str], metadata: str) -> str:
    return "* OMIT " + ", ".join(f"{key}, {metadata}.{key}" for key in sorted(bookkeeping))


# What a statement selects to hash a row, or compare it, for edits alone.
EDITED_ENTITY_FIELDS: Final = _edited_fields(ENTITY_BOOKKEEPING, "attributes")
EDITED_CAPTURE_FIELDS: Final = _edited_fields(CAPTURE_BOOKKEEPING, "metadata")
