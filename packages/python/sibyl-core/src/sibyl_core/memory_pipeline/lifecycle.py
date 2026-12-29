"""Lifecycle policy for raw memories in the canonical memory pipeline."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Protocol

from sibyl_core.auth.memory_policy import EVAL_CONSOLIDATION_METADATA_KEY
from sibyl_core.memory_pipeline.source_lifecycle import (
    CORRECTION_BLOCKERS_KEY,
    SOURCE_BINDINGS_KEY,
    SOURCE_VALIDATION_PENDING_KEY,
    correction_blocked,
    correction_event,
    merge_source_correction,
)
from sibyl_core.models.reflection import MemoryLifecycleState, memory_lifecycle_from_metadata

RECALL_EXCLUDED_REVIEW_STATES = frozenset(
    {
        "archived",
        "deleted",
        "hidden",
        "redacted",
        "superseded",
    }
)
RECALL_EXCLUDED_LIFECYCLE_STATES = frozenset(
    {
        MemoryLifecycleState.ARCHIVED.value,
        MemoryLifecycleState.CONTESTED.value,
        MemoryLifecycleState.DELETED.value,
        MemoryLifecycleState.SUPERSEDED.value,
    }
)
RECALL_EXCLUDED_LIFECYCLE_FLAGS = frozenset({"hidden", "redacted", "sensitive"})
# Naming another memory under any of these takes a raw memory out of recall.
RECALL_EXCLUDED_METADATA_KEYS = (
    "duplicate_of_source_id",
    "superseded_by_raw_memory_id",
    "superseded_by_source_id",
)


class MemoryLifecycleView(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def source_id(self) -> str: ...

    @property
    def revision(self) -> int: ...

    @property
    def review_state(self) -> str: ...

    @property
    def metadata(self) -> Mapping[str, object]: ...


def _normalized_state(value: object) -> str:
    return str(value or "").strip().lower()


def memory_lifecycle_state(
    metadata: Mapping[str, object],
    *,
    source_id: str = "",
    review_state: str = "pending",
) -> str:
    lifecycle = memory_lifecycle_from_metadata(
        dict(metadata),
        source_id=source_id,
        review_state=review_state,
    )
    return _normalized_state(lifecycle.state)


def raw_memory_lifecycle_recallable(
    memory: MemoryLifecycleView, *, include_source_corrections: bool = True
) -> bool:
    metadata = dict(memory.metadata)
    if (
        metadata.get(EVAL_CONSOLIDATION_METADATA_KEY)
        and _normalized_state(memory.review_state) != "promoted"
    ):
        return False
    if include_source_corrections and correction_blocked(metadata):
        return False
    review_state = _normalized_state(memory.review_state)
    lifecycle = memory_lifecycle_from_metadata(
        metadata,
        source_id=memory.source_id or memory.id,
        review_state=memory.review_state,
    )
    lifecycle_state = _normalized_state(lifecycle.state)
    if review_state in RECALL_EXCLUDED_REVIEW_STATES:
        return False
    if lifecycle_state in RECALL_EXCLUDED_LIFECYCLE_STATES:
        return False
    if RECALL_EXCLUDED_LIFECYCLE_FLAGS.intersection(lifecycle.flags):
        return False
    if lifecycle.replacement_source_id:
        return False
    if lifecycle.duplicate_of_source_id:
        return False
    return not any(metadata.get(key) for key in RECALL_EXCLUDED_METADATA_KEYS)


def lifecycle_withholds_text(memory: MemoryLifecycleView) -> bool:
    """Whether a correction took the words themselves out of reach."""
    lifecycle = memory_lifecycle_from_metadata(
        dict(memory.metadata),
        source_id=str(memory.id),
        review_state=memory.review_state,
    )
    return _normalized_state(lifecycle.state) == "deleted" or "redacted" in lifecycle.flags


def raw_memory_retirement(memory: MemoryLifecycleView) -> str | None:
    """What keeps a raw memory out of recall, or None while recall returns it.

    A superseded memory can be hidden or archived as well. That is named
    first, because it still holds if the replacement is undone.
    """
    if raw_memory_lifecycle_recallable(memory):
        return None
    lifecycle = memory_lifecycle_from_metadata(
        dict(memory.metadata),
        source_id=memory.source_id or memory.id,
        review_state=memory.review_state,
    )
    excluded = (
        RECALL_EXCLUDED_LIFECYCLE_FLAGS
        | RECALL_EXCLUDED_REVIEW_STATES
        | RECALL_EXCLUDED_LIFECYCLE_STATES
    )
    marks = map(_normalized_state, (*lifecycle.flags, memory.review_state, lifecycle.state))
    return min(
        (mark for mark in marks if mark in excluded),
        key=lambda mark: mark == MemoryLifecycleState.SUPERSEDED.value,
        default="excluded",
    )


def graph_lifecycle_stamp(memory: MemoryLifecycleView) -> dict[str, object]:
    """Inherit source verdicts without turning them into the graph row's own flags.

    Source clocks preserve independent exclusions and let a later restore clear
    only its own inherited verdict. Unknown content bindings remain conservative
    after revision; reading a current verdict does not prove which text was used.
    """
    metadata = dict(memory.metadata)
    inherited: dict[str, object] = {
        key: metadata[key]
        for key in (CORRECTION_BLOCKERS_KEY, SOURCE_BINDINGS_KEY, SOURCE_VALIDATION_PENDING_KEY)
        if key in metadata
    }
    return merge_source_correction(
        inherited,
        correction_event(
            memory,
            blocking=not raw_memory_lifecycle_recallable(memory, include_source_corrections=False),
        ),
    )


RECONCILE_PENDING_KEY = "lifecycle_reconciliation_pending"

# Unfinished work that keeps a row from readers until it is done.
PENDING_KEYS = (RECONCILE_PENDING_KEY, SOURCE_VALIDATION_PENDING_KEY)


GRAPH_RECALL_EXCLUSION_KEYS = (
    RECONCILE_PENDING_KEY,
    "excluded_from_recall",
    "superseded_by_source_id",
    "superseded_by_raw_memory_id",
    "duplicate_of_source_id",
)
# Reflection stamps `duplicate_of_source_id` on a near-duplicate candidate,
# and promotion resets that candidate's lifecycle to ACTIVE without clearing
# the key, so on the graph lane the bare marker outlives the verdict that set
# it. An explicit ACTIVE state is the later, deliberate statement and wins.
# The other markers do not get this treatment: a correction that excludes a
# row never leaves it ACTIVE, so nothing here can soften supersession.
_STATE_OVERRIDABLE_EXCLUSION_KEYS = frozenset({"duplicate_of_source_id"})


def _flag_values(value: object) -> Iterable[str]:
    if isinstance(value, str):
        return (_normalized_state(value),)
    # A Mapping is Iterable, and iterating one yields its keys, so a
    # dict-shaped flag bag would read every key as a set flag no matter what
    # it maps to: `{"hidden": False}` would retire the row. Sequence and set
    # shapes are the only ones a flag list is ever written in.
    if isinstance(value, list | tuple | set | frozenset):
        return tuple(_normalized_state(item) for item in value)
    return ()


def graph_metadata_recallable(metadata: Mapping[str, object] | None) -> bool:
    """Report whether a projected graph row is still eligible to be served.

    The raw lane decides this from a `RawMemory`; the graph row carries the
    same verdict as flat metadata stamped by the correction write-through,
    because the graph has no lifecycle column and joining every candidate back
    to its capture at query time would cost a second round trip per row.
    """

    if not metadata:
        return True
    if correction_blocked(metadata):
        return False
    if (
        metadata.get(EVAL_CONSOLIDATION_METADATA_KEY)
        and _normalized_state(metadata.get("review_state")) != "promoted"
    ):
        return False
    state = _normalized_state(metadata.get("lifecycle_state"))
    if _normalized_state(metadata.get("review_state")) in RECALL_EXCLUDED_REVIEW_STATES:
        return False
    if state in RECALL_EXCLUDED_LIFECYCLE_STATES:
        return False
    if RECALL_EXCLUDED_LIFECYCLE_FLAGS.intersection(_flag_values(metadata.get("lifecycle_flags"))):
        return False
    active = state == MemoryLifecycleState.ACTIVE.value
    return not any(
        metadata.get(key)
        for key in GRAPH_RECALL_EXCLUSION_KEYS
        if not (active and key in _STATE_OVERRIDABLE_EXCLUSION_KEYS)
    )


def graph_metadata_retired(metadata: Mapping[str, object] | None) -> bool:
    """Report whether a verdict, not unfinished work, keeps a graph row from readers.

    A derived row is written with a hold that its own projection lifts a moment
    later, so a writer that asked `graph_metadata_recallable` would treat every
    new row as deleted. This asks the same question with the holds set aside.
    """

    return not graph_metadata_recallable(
        {key: value for key, value in (metadata or {}).items() if key not in PENDING_KEYS}
    )


def current_graph_memory_recallable(value: object) -> bool:
    """Apply the graph lifecycle verdict to a row, model, or metadata bag."""

    if isinstance(value, Mapping):
        nested = value.get("metadata") or value.get("attributes")
        metadata = nested if isinstance(nested, Mapping) else value
    else:
        nested = getattr(value, "metadata", None)
        metadata = nested if isinstance(nested, Mapping) else {}
    return graph_metadata_recallable(metadata)
