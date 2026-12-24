"""Privacy lifecycle jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog

from sibyl.persistence.auth_runtime import (
    list_unfinished_deletions,
    log_memory_audit_event,
    schedule_private_memory_purge,
)
from sibyl.persistence.content_runtime import (
    clear_pending_purge_receipt,
    list_pending_purge_receipts,
    purge_due_deleted_raw_captures,
)

log = structlog.get_logger()

PURGED_ACTION = "memory.delete.personal_purged"


async def purge_due_deleted_personal_memories(ctx: dict[str, Any]) -> dict[str, int]:
    """Purge personal memories whose retention window has elapsed, one audit receipt each.

    Captures live in the content store and receipts in the auth store, so no
    transaction spans both. The purge records each deleted capture's receipt
    fields as a pending row in the statement that deletes it, and receipts are
    written from those rows and then cleared. Each row carries the receipt id
    its deletion minted, so a row left behind by an audit outage or a crash
    is written on the next run, one whose receipt had already landed is
    cleared without a second receipt, and a capture purged twice gets two.

    For the same reason a deletion can stop between the account and its
    memories. Those are scheduled here first.
    """
    del ctx
    waiting = await _finish_deletions()
    purged = await purge_due_deleted_raw_captures()
    receipts = 0
    pending = 0
    for row in await list_pending_purge_receipts():
        try:
            await _write_purge_receipt(row)
        except Exception as exc:
            pending += 1
            log.warning(
                "personal_memory_purge_receipt_pending",
                capture_id=_optional_str(row.get("uuid")),
                error=str(exc),
            )
            continue
        receipts += 1
    log.info("deleted_personal_memories_purged", count=purged, receipts=receipts, pending=pending)
    if pending:
        msg = f"{pending} personal memory purge receipts could not be written and stay pending"
        raise RuntimeError(msg)
    if waiting:
        msg = f"{waiting} deleted accounts still wait for their private memories to be scheduled"
        raise RuntimeError(msg)
    return {"purged": purged, "receipts": receipts}


async def _finish_deletions() -> int:
    waiting = 0
    for user_id, purge_after in await list_unfinished_deletions():
        scheduled = await schedule_private_memory_purge(user_id=user_id, purge_after=purge_after)
        if scheduled is None:
            waiting += 1
        else:
            log.info("account_deletion_finished", user_id=str(user_id), count=scheduled)
    return waiting


async def _write_purge_receipt(row: dict[str, Any]) -> None:
    capture_id = str(row["uuid"])
    receipt_id = str(row["receipt_id"])
    written = await log_memory_audit_event(
        action=PURGED_ACTION,
        user_id=_optional_str(row.get("principal_id")),
        organization_id=_optional_str(row.get("organization_id")),
        request=None,
        memory_scope="private",
        source_ids=[capture_id],
        policy_allowed=True,
        policy_reason="retention_window_elapsed",
        details={
            "deleted_at": _optional_instant(row.get("deleted_at")),
            "purge_after": _optional_instant(row.get("purge_after")),
            "purged_at": _optional_instant(row.get("purged_at")),
        },
        audit_id=receipt_id,
    )
    if written is None:
        msg = "the audit store skipped the receipt write"
        raise RuntimeError(msg)
    await clear_pending_purge_receipt(receipt_id)


def _optional_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _optional_instant(value: object) -> str | None:
    """ISO 8601, matching the personal_scheduled receipt that opened the window."""
    return value.isoformat() if isinstance(value, datetime) else _optional_str(value)
