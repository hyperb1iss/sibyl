"""What a projected row inherits from the memory it was derived from.

Every projection mints rows that carry some of a parent memory's text: spans
carry its words verbatim, projected entities carry its candidate context,
projected facts carry their span and content. Each of those rows is
independently indexed and independently servable, so a reader can reach the
parent's content through a row the parent's own lifecycle never touched.

Scope inheritance has always been here. Lifecycle inheritance is the same idea
applied to the same problem one level down: a derived row of a retired memory
that reads as active serves retired text under an id the retirement never
named.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import structlog

from sibyl_core.memory_pipeline.lifecycle import RECONCILE_PENDING_KEY
from sibyl_core.memory_pipeline.source_lifecycle import (
    CORRECTION_BLOCKERS_KEY,
    SOURCE_BINDINGS_KEY,
    SOURCE_VALIDATION_PENDING_KEY,
)

log = structlog.get_logger()

# What a correction stamps onto a memory. A derived row that does not carry
# these keeps serving the retired body under its own id.
LIFECYCLE_METADATA_KEYS = (
    RECONCILE_PENDING_KEY,
    "lifecycle_state",
    "lifecycle_flags",
    "lifecycle_action",
    "excluded_from_recall",
    "superseded_by_source_id",
    "duplicate_of_source_id",
    CORRECTION_BLOCKERS_KEY,
    SOURCE_BINDINGS_KEY,
    SOURCE_VALIDATION_PENDING_KEY,
)


def inherited_lifecycle_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """The lifecycle half of what a derived row inherits from its parent."""

    fields = metadata if isinstance(metadata, Mapping) else {}
    return {
        key: fields[key]
        for key in LIFECYCLE_METADATA_KEYS
        if key in fields and fields[key] is not None
    }


async def parent_as_stored(
    entity_manager: Any,
    source: Any,
    *,
    source_id: str,
) -> Any:
    """The memory that rows are derived from as it is stored now, or None if it is gone.

    Projection is never one write, and every projection runs after its parent
    was written, a queued one long after. By then the parent can have been
    corrected, and a correction that found no derived rows has nothing to stamp.
    It can have been saved again, and two saves can have their projections run
    in either order. So the stored row says what the text is and what the
    verdict on it is, and the caller's copy says only which row to read.

    A read that fails raises, and the caller decides. This is the pre-write
    half of a bracket: the post-write pass in `projection/reconcile.py` reads
    the same verdict again after the rows commit and refuses to leave an
    unverified row servable, so a caller that cannot read the parent here does
    not have to choose between poisoning its job and minting a recallable copy
    of possibly-retired text.

    A parent that is not there was deleted. Its text must not live on in rows
    derived from the caller's copy.
    """

    get = getattr(entity_manager, "get", None)
    if not callable(get):
        return source
    try:
        stored = await get(source_id)
    except KeyError:
        stored = None
    if stored is None:
        log.info("projection_parent_gone", source_id=source_id)
    return stored


__all__ = [
    "LIFECYCLE_METADATA_KEYS",
    "inherited_lifecycle_metadata",
    "parent_as_stored",
]
