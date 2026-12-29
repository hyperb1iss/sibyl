"""Time-boxed captures that retire themselves through the correction path.

A capture written with an expiry is state rather than knowledge: a live
incident, a deploy freeze, a "don't touch staging" notice. When the expiry
passes, the sweep applies the same `mark_stale` correction an operator runs by
hand, so every retrieval lane, projection and graph row drops it through
machinery that already retires corrected memories. Nothing on the read path
checks expiry.

The stamp lives in capture metadata under `expires_at`, which is server-owned
(`auth/memory_policy.py`): callers state a duration or an instant, this module
validates it against the cap, and only the write path stores it. Once the sweep
has handled a capture it clears the stamp, which takes the row out of the due
index, so a resolved-early capture is never corrected twice and a later restore
is never undone by the next sweep. The correction that retires a capture moves
the stamp to `expired_at` in the same write. So that key says that the capture
ran out, which is not the same as somebody marking it stale: see
`capture_ran_out`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog

from sibyl_core.auth.memory_policy import CAPTURE_EXPIRES_AT_METADATA_KEY
from sibyl_core.errors import RevisionConflictError, ValidationError
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.reflection import MemoryLifecycleState, memory_lifecycle_from_metadata
from sibyl_core.services import content_client
from sibyl_core.services.content_models import RawMemory, raw_memory_from_record
from sibyl_core.services.content_raw_persistence import get_raw_memory

if TYPE_CHECKING:
    from sibyl_core.models.entities import Entity

log = structlog.get_logger()

CAPTURE_EXPIRED_AT_METADATA_KEY = "expired_at"
CAPTURE_EXPIRY_REFUSED_METADATA_KEY = "expiry_refused_reason"
CAPTURE_EXPIRY_REASON = "expired"
KEPT_FOR_GOOD = "never"
MIN_CAPTURE_TTL = timedelta(minutes=1)
MAX_CAPTURE_TTL = timedelta(days=30)
EXPIRY_SWEEP_BATCH_SIZE = 200
EXPIRY_INDEX = "idx_raw_captures_expires_at"

_TTL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86_400, "w": 604_800}
_TTL_PART = re.compile(r"(\d+)([smhdw])")
_TTL_SHAPE = re.compile(r"(?:\d+[smhdw])+")

# Stamps are fixed-width UTC strings, so string order is time order and the
# index range below is a time range. Seconds precision keeps them stable
# across the write and the sweep.
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# `''` is the least string, and NONE sorts below every string, so the lower
# bound keeps captures without a stamp out of the range the index serves.
DUE_CAPTURES_STATEMENT = (
    f"SELECT uuid, organization_id FROM raw_captures WITH INDEX {EXPIRY_INDEX} "
    f"WHERE metadata.{CAPTURE_EXPIRES_AT_METADATA_KEY} > '' "
    f"AND metadata.{CAPTURE_EXPIRES_AT_METADATA_KEY} <= $now LIMIT $limit;"
)


def parse_capture_ttl(text: str) -> timedelta:
    """Read a duration such as `30m`, `2h`, `1d` or `1h30m`."""
    compact = text.strip().lower().replace(" ", "")
    if not _TTL_SHAPE.fullmatch(compact):
        msg = f"expiry {text!r} is not a duration; use forms like 30m, 2h, 1d or 1h30m"
        raise ValidationError(msg)
    seconds = sum(int(amount) * _TTL_UNITS[unit] for amount, unit in _TTL_PART.findall(compact))
    try:
        return timedelta(seconds=seconds)
    except OverflowError as exc:
        raise ValidationError("expiry can be at most 30 days out") from exc


def resolve_capture_expiry(
    *,
    expires_in: str | None = None,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """Turn a requested duration or instant into the instant the server stamps."""
    if expires_in is not None and expires_at is not None:
        raise ValidationError("give either expires_in or expires_at, not both")
    current = now or datetime.now(UTC)
    if expires_in is not None and expires_in.strip().lower() == KEPT_FOR_GOOD:
        return None
    if expires_in is not None:
        target = current + parse_capture_ttl(expires_in)
    elif expires_at is not None:
        if expires_at.tzinfo is None:
            raise ValidationError("expires_at needs a timezone offset")
        target = expires_at
    else:
        return None
    remaining = target - current
    if remaining < MIN_CAPTURE_TTL:
        raise ValidationError("expiry must be at least one minute in the future")
    if remaining > MAX_CAPTURE_TTL:
        raise ValidationError("expiry can be at most 30 days out")
    return target.astimezone(UTC).replace(microsecond=0)


def capture_expiry_stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime(_STAMP_FORMAT)


def capture_expiry_metadata(expires_at: datetime | None) -> dict[str, str]:
    """The metadata the write path adds after its caller-supplied keys are stripped."""
    if expires_at is None:
        return {}
    return {CAPTURE_EXPIRES_AT_METADATA_KEY: capture_expiry_stamp(expires_at)}


def stored_expiry_metadata(memory: RawMemory) -> dict[str, str]:
    """The end that this memory is stored with, for the entry that shows its text."""
    stamp = memory.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY)
    return {CAPTURE_EXPIRES_AT_METADATA_KEY: str(stamp)} if stamp else {}


async def expiry_of_save(
    edited: Entity | None,
    *,
    organization_id: str,
    expires_in: str | None = None,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """When the text of a save ends that edits this entry, or makes a new one.

    A save leaves what it doesn't mention as it is stored. So without a word about
    it, the new text ends when the one before would have. The memory behind the
    entry says when that is, for the date on the entry can be one that it had once.
    An end that no save could ask for any more says nothing about a new text.
    """
    if expires_in is not None or expires_at is not None:
        return resolve_capture_expiry(expires_in=expires_in, expires_at=expires_at, now=now)
    memory_id = edited.metadata.get("raw_memory_id") if edited else None
    if not memory_id:
        return None
    memory = await get_raw_memory(organization_id=organization_id, memory_id=str(memory_id))
    stamp = memory.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY) if memory else None
    try:
        end = datetime.strptime(str(stamp), _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
    return end if end - (now or datetime.now(UTC)) >= MIN_CAPTURE_TTL else None


def capture_ran_out(metadata: Mapping[str, Any]) -> bool:
    """Whether its expiry retired this capture, and nobody has restored it since.

    The key alone doesn't say so for every stored row: the sweep used to set it
    on a capture that somebody had retired before its time as well.
    """
    if not metadata.get(CAPTURE_EXPIRED_AT_METADATA_KEY):
        return False
    history = metadata.get("correction_history") or ()
    for entry in reversed([entry for entry in history if isinstance(entry, Mapping)]):
        if entry.get("action") == "restore":
            return False
        if (entry.get("action"), entry.get("reason")) == ("mark_stale", CAPTURE_EXPIRY_REASON):
            return True
    return False


def capture_is_over(metadata: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """Whether this capture ran out, or will as soon as the sweep gets to it."""
    stamp = metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY)
    due = bool(stamp) and str(stamp) <= capture_expiry_stamp(now or datetime.now(UTC))
    return due or capture_ran_out(metadata)


async def captures_run_out(organization_id: str, capture_ids: Iterable[str]) -> bool:
    """Whether an expiry will retire one of these captures, or one that they were made from.

    Asked before another memory is marked as replaced by them. The mark is
    written into that memory, so it would outlast what it names.
    """
    # The CLI reads stamps with this module, and is installed without the
    # database client that this one needs.
    from sibyl_core.services.memory_source_validation import _stored_source_ids

    seen: set[str] = set()
    frontier = set(capture_ids)
    while frontier:
        seen |= frontier
        async with content_client.surreal_content_client() as client:
            records = [
                record
                for batch in content_client.value_batches(
                    sorted(frontier), batch_size=content_client.ID_LOOKUP_BATCH_SIZE
                )
                for record in await content_client.select_many(
                    client,
                    "SELECT * OMIT raw_content, embedding FROM raw_captures WHERE uuid IN $ids;",
                    ids=batch,
                )
            ]
        captures = [
            memory
            for memory in map(raw_memory_from_record, records)
            if memory.organization_id == organization_id
        ]
        if any(memory.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY) for memory in captures):
            return True
        frontier = {source for memory in captures for source in _stored_source_ids(memory)} - seen
    return False


@dataclass(frozen=True, slots=True)
class ExpiredCapture:
    memory: RawMemory
    expires_at: str
    corrected: bool
    affected_entity_ids: tuple[str, ...] = ()
    refused_reason: str | None = None


@dataclass(slots=True)
class ExpirySweepResult:
    expired: list[ExpiredCapture] = field(default_factory=list)
    already_retired: int = 0
    refused: int = 0
    conflicts: int = 0
    failed: int = 0


def _capture_authority(memory: RawMemory) -> dict[str, Any]:
    """Grants scoped to the capture's own audience, acting as its author.

    The author chose the expiry when the write was authorized, so the sweep
    retires the capture on their behalf. It holds exactly the scope the
    capture lives in and nothing else: a projection outside that audience is
    refused by the correction path the same way an operator's would be.
    """
    key = memory.scope_key
    projects: tuple[str, ...] = (key,) if memory.memory_scope is MemoryScope.PROJECT and key else ()
    teams: tuple[str, ...] = (key,) if memory.memory_scope is MemoryScope.TEAM and key else ()
    delegations: tuple[str, ...] = (
        (key,) if memory.memory_scope is MemoryScope.DELEGATED and key else ()
    )
    return {
        "accessible_projects": projects,
        "writable_projects": projects,
        "accessible_teams": teams,
        "accessible_delegations": delegations,
    }


async def due_capture_ids(*, now: datetime, limit: int) -> list[tuple[str, str]]:
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            DUE_CAPTURES_STATEMENT,
            now=capture_expiry_stamp(now),
            limit=limit,
        )
    return [
        (str(row["organization_id"]), str(row["uuid"]))
        for row in rows
        if row.get("uuid") and row.get("organization_id")
    ]


async def _retire_expiry_stamp(
    memory: RawMemory,
    *,
    refused_reason: str | None = None,
) -> RawMemory:
    from sibyl_core.services.surreal_content import save_raw_memory

    # The save merges metadata into the stored row, so dropping the key would
    # leave the stored stamp behind; an explicit null clears it.
    metadata = {**memory.metadata, CAPTURE_EXPIRES_AT_METADATA_KEY: None}
    if refused_reason:
        metadata[CAPTURE_EXPIRY_REFUSED_METADATA_KEY] = refused_reason
    return await save_raw_memory(
        replace(memory, metadata=metadata),
        expected_revision=memory.observed_revision,
    )


async def expire_capture(memory: RawMemory, *, now: datetime) -> ExpiredCapture | None:
    """Retire one due capture, or only clear its stamp when it is already retired."""
    from sibyl_core.services.memory_correction import (
        SOURCE_REVISION_UNAVAILABLE_REASON,
        apply_memory_correction,
    )

    stamp = memory.metadata.get(CAPTURE_EXPIRES_AT_METADATA_KEY)
    if not isinstance(stamp, str) or stamp > capture_expiry_stamp(now):
        return None
    lifecycle = memory_lifecycle_from_metadata(
        memory.metadata,
        source_id=memory.id,
        review_state=memory.review_state,
    )
    if str(lifecycle.state) != MemoryLifecycleState.ACTIVE.value:
        # Resolved early (`sibyl correct --action stale`) or otherwise retired:
        # the correction already ran, so only the stamp leaves the due range.
        await _retire_expiry_stamp(memory)
        return ExpiredCapture(memory=memory, expires_at=stamp, corrected=False)
    result = await apply_memory_correction(
        organization_id=memory.organization_id,
        source_id=memory.id,
        principal_id=memory.principal_id,
        action="mark_stale",
        reason=CAPTURE_EXPIRY_REASON,
        expected_revision=memory.observed_revision,
        stamps={CAPTURE_EXPIRED_AT_METADATA_KEY: stamp, CAPTURE_EXPIRES_AT_METADATA_KEY: None},
        **_capture_authority(memory),
    )
    if not result.applied or result.updated_memory is None:
        # A refused correction would be refused again, and leaving the stamp
        # would keep the row at the head of every sweep, so the capture records
        # why instead. A row the store has not given a revision yet is only
        # early: its content migration fills one in, and the capture is still due.
        reason = result.preview.reason
        log.warning("capture_expiry_refused", source_id=memory.id, reason=reason)
        if reason != SOURCE_REVISION_UNAVAILABLE_REASON:
            await _retire_expiry_stamp(memory, refused_reason=reason)
        return ExpiredCapture(
            memory=memory, expires_at=stamp, corrected=False, refused_reason=reason
        )
    return ExpiredCapture(
        memory=result.updated_memory,
        expires_at=stamp,
        corrected=True,
        affected_entity_ids=tuple(result.affected_entity_ids),
    )


async def expire_due_captures(
    *,
    now: datetime | None = None,
    limit: int = EXPIRY_SWEEP_BATCH_SIZE,
) -> ExpirySweepResult:
    """Retire every capture whose expiry has passed, up to one batch per call."""
    from sibyl_core.services.surreal_content import get_raw_memory

    current = now or datetime.now(UTC)
    result = ExpirySweepResult()
    for organization_id, memory_id in await due_capture_ids(now=current, limit=limit):
        try:
            memory = await get_raw_memory(organization_id=organization_id, memory_id=memory_id)
            if memory is None:
                continue
            expired = await expire_capture(memory, now=current)
        except RevisionConflictError:
            # Written while the sweep held it; the next tick sees the new revision.
            result.conflicts += 1
            continue
        except Exception as exc:
            log.warning(
                "capture_expiry_failed",
                source_id=memory_id,
                error_type=type(exc).__name__,
            )
            result.failed += 1
            continue
        if expired is None:
            continue
        if expired.refused_reason:
            result.refused += 1
        elif not expired.corrected:
            result.already_retired += 1
        result.expired.append(expired)
    return result


__all__ = [
    "CAPTURE_EXPIRED_AT_METADATA_KEY",
    "CAPTURE_EXPIRES_AT_METADATA_KEY",
    "CAPTURE_EXPIRY_REASON",
    "DUE_CAPTURES_STATEMENT",
    "EXPIRY_INDEX",
    "MAX_CAPTURE_TTL",
    "MIN_CAPTURE_TTL",
    "ExpiredCapture",
    "ExpirySweepResult",
    "capture_expiry_metadata",
    "capture_expiry_stamp",
    "capture_is_over",
    "capture_ran_out",
    "captures_run_out",
    "expire_capture",
    "expire_due_captures",
    "expiry_of_save",
    "parse_capture_ttl",
    "resolve_capture_expiry",
    "stored_expiry_metadata",
]
