"""Privacy lifecycle jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import structlog

from sibyl.persistence.auth_runtime import log_memory_audit_event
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
    written from those rows and then cleared. Every pending row is written
    under an id derived from its capture, so a row left behind by an audit
    outage or a crash is written on the next run, and one whose receipt had
    already landed is cleared without a second receipt.
    """
    del ctx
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
    return {"purged": purged, "receipts": receipts}


async def _write_purge_receipt(row: dict[str, Any]) -> None:
    capture_id = str(row["uuid"])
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
        audit_id=str(uuid5(NAMESPACE_URL, f"sibyl:{PURGED_ACTION}:{capture_id}")),
    )
    if written is None:
        msg = "the audit store skipped the receipt write"
        raise RuntimeError(msg)
    await clear_pending_purge_receipt(capture_id)


def _optional_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _optional_instant(value: object) -> str | None:
    """ISO 8601, matching the personal_scheduled receipt that opened the window."""
    return value.isoformat() if isinstance(value, datetime) else _optional_str(value)
