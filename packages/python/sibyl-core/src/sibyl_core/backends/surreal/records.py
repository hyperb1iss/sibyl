"""Canonical SurrealDB result-normalization and value-coercion helpers.

These were historically copy-pasted into every persistence module. Keeping a
single source of truth closes a real drift hazard: divergent ``query_error``
copies once missed an error shape, so an errored write could be read as
success. Every persistence module imports from here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sibyl_core.backends.surreal.connection import SurrealQueryError

type SurrealRecord = dict[str, object]


def utcnow() -> datetime:
    """Return the current time in UTC, with its zone.

    Times read back have their zone too, and Python refuses to compare a time
    that has one with a time that has none.
    """
    return datetime.now(UTC)


def normalize_record(record: object) -> SurrealRecord | None:
    if not isinstance(record, dict):
        return None
    out = {str(key): value for key, value in record.items()}
    if "result" in out and ("status" in out or "time" in out):
        return None
    out.pop("id", None)
    return out


def normalize_records(result: object) -> list[SurrealRecord]:
    if result is None:
        return []
    if isinstance(result, dict):
        payload = {str(key): value for key, value in result.items()}
        if "result" in payload and ("status" in payload or "time" in payload):
            return normalize_records(payload.get("result"))
        record = normalize_record(payload)
        return [record] if record is not None else []
    if not isinstance(result, list):
        return []

    records: list[SurrealRecord] = []
    for item in result:
        records.extend(normalize_records(item))
    return records


def query_error(result: object) -> str | None:
    """Return the error detail if a SurrealDB result reports an error, else None.

    Detects every error shape any caller might receive: a bare error string,
    a statement envelope with ``status == "ERR"``, a raw ``query_raw`` envelope
    whose ``result`` holds the per-statement list, the RPC error envelope a
    server answers a refused request with, and any list nesting of the above. The bare nested-result branch is load-bearing: without it an errored
    statement returned inside ``{"result": [...]}`` is silently read as success.
    """
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        payload = {str(key): value for key, value in result.items()}
        rpc_error = payload.get("error")
        if (
            "result" not in payload
            and isinstance(rpc_error, dict)
            and "code" in rpc_error
            and "message" in rpc_error
        ):
            # The RPC-level error envelope: the server refused the request as a
            # whole (a parse error, for one) and returned no statement result.
            return str(rpc_error["message"])
        if (
            "result" in payload
            and "status" not in payload
            and isinstance(payload.get("result"), list)
        ):
            return query_error(payload["result"])
        status = payload.get("status")
        if isinstance(status, str) and status.upper() == "ERR":
            detail = payload.get("detail") or payload.get("result") or payload
            return str(detail)
        return None
    if not isinstance(result, list):
        return None
    for item in result:
        error = query_error(item)
        if error is not None:
            return error
    return None


def raise_on_error(result: object, *, query: str = "") -> None:
    """Raise ``SurrealQueryError`` if ``result`` reports a SurrealDB error.

    Destructive call sites use this so an errored statement can never be
    mistaken for a successful write.
    """
    error = query_error(result)
    if error is not None:
        raise SurrealQueryError(query, error)


def coerce_uuid(value: object | None, *, field_name: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str) and value:
        return UUID(value)
    msg = f"{field_name} is required"
    raise TypeError(msg)


def coerce_datetime(value: object | None) -> datetime | None:
    """Read a stored time in UTC, with its zone.

    A stored time without one is UTC, as the SDK sends it. The zone stays on:
    an answer without it is read as local time by a browser.
    """
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


__all__ = [
    "SurrealQueryError",
    "SurrealRecord",
    "coerce_datetime",
    "coerce_uuid",
    "normalize_record",
    "normalize_records",
    "query_error",
    "raise_on_error",
    "utcnow",
]
