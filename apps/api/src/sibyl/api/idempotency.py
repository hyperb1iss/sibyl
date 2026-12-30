"""Helpers for serialized API idempotency execution and replay."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import replace
from functools import wraps
from inspect import signature
from uuid import UUID, uuid4, uuid5

import structlog
from fastapi import HTTPException, Request
from pydantic import BaseModel

from sibyl.api.schemas.common import MutationReceipt
from sibyl.coordination.locks import LOCK_TTL_SECONDS, LockAcquisitionError, get_locks
from sibyl.persistence import content_runtime
from sibyl.persistence.content_common import ApiIdempotencyRecord

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
_MAX_IDEMPOTENCY_KEY_LENGTH = 255
_PENDING_RESPONSE_STATUS = 102
_REQUEST_CLAIM_ATTRIBUTE = "_sibyl_idempotency_claim"
_TAKEN_OVER_ATTRIBUTE = "_sibyl_idempotency_claim_was_taken_over"

log = structlog.get_logger()


def idempotency_key(request: object | None) -> str | None:
    key = getattr(request, "headers", {}).get(IDEMPOTENCY_KEY_HEADER)
    if key is None:
        return None
    key = key.strip()
    if not key:
        return None
    if len(key) > _MAX_IDEMPOTENCY_KEY_LENGTH:
        raise HTTPException(status_code=400, detail="Idempotency-Key is too long")
    return key


def mutation_receipt(
    request: Request | None,
    *,
    applied: bool,
    revision: int | None,
    affected_records: list[str],
) -> MutationReceipt:
    key = idempotency_key(request)
    return MutationReceipt(
        operation_id=key or str(uuid4()),
        applied=applied,
        revision=revision,
        affected_records=affected_records,
        idempotency_key=key,
    )


def idempotency_request_hash(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def reserve_idempotency_record(
    *,
    organization_id: UUID,
    principal_id: str,
    idempotency_key: str,
    method: str,
    path: str,
    payload: object,
    content_session: object,
) -> tuple[ApiIdempotencyRecord, bool]:
    # One write claims the scope or returns the record already holding it;
    # the scope index is unique, so there is no lookup to race against.
    pending = ApiIdempotencyRecord(
        organization_id=organization_id,
        principal_id=principal_id,
        idempotency_key=idempotency_key,
        method=method.upper(),
        path=path,
        request_hash=idempotency_request_hash(payload),
        response_status_code=_PENDING_RESPONSE_STATUS,
        response_body={},
    )
    try:
        return await content_runtime.reserve_api_idempotency_record(
            content_session,
            record=pending,
        )
    except Exception as exc:
        log.exception(
            "api_idempotency_reservation_failed",
            method=method.upper(),
            path=path,
            organization_id=str(organization_id),
        )
        raise HTTPException(
            status_code=503,
            detail="Could not reserve the idempotent operation. No mutation was attempted.",
        ) from exc


def _reconcile_first(message: str) -> HTTPException:
    """A 409 that `sibyl` parks for a person instead of sending the write again."""
    return HTTPException(
        status_code=409,
        detail={"error": "idempotency_reconciliation_required", "message": message},
    )


async def complete_idempotency_record(
    claim: ApiIdempotencyRecord,
    *,
    response_status_code: int,
    response_body: dict[str, object],
    content_session: object,
    repeatable: bool = True,
) -> None:
    """Store the answer to a finished write under its key.

    ``repeatable`` says that the same request can be sent again to finish what this
    one saved. A write that would save another copy instead, or whose caller asked not
    to run twice, must not be sent again unread.
    """
    completed = replace(
        claim,
        response_status_code=response_status_code,
        response_body=response_body,
    )
    try:
        # One UPDATE carries the body onto the reservation. The reservation
        # can only be missing if it was purged mid-request; the receipt is
        # then written whole so a retry still replays instead of re-running.
        confirmed = await content_runtime.complete_api_idempotency_record(
            content_session,
            record=completed,
        )
        if confirmed is None:
            await content_runtime.save_api_idempotency_record(
                content_session,
                record=completed,
            )
    except Exception as exc:
        try:
            confirmed = await content_runtime.get_api_idempotency_record(
                content_session,
                organization_id=claim.organization_id,
                principal_id=claim.principal_id,
                idempotency_key=claim.idempotency_key,
                method=claim.method,
                path=claim.path,
            )
        except Exception:
            confirmed = None
        if (
            confirmed is not None
            and confirmed.id == claim.id
            and confirmed.response_status_code == response_status_code
            and confirmed.response_body == response_body
        ):
            return
        log.exception(
            "api_idempotency_completion_failed",
            method=claim.method,
            path=claim.path,
            organization_id=str(claim.organization_id),
        )
        if not repeatable:
            raise _reconcile_first(
                "This was saved, but its receipt was not. Look for it before you send it again."
            ) from exc
        raise HTTPException(
            status_code=503,
            detail=(
                "The change was saved, but its receipt is still pending. Send the "
                "request again with the same idempotency key to finish it."
            ),
        ) from exc


def idempotency_record_pending(record: ApiIdempotencyRecord) -> bool:
    return record.response_status_code == _PENDING_RESPONSE_STATUS


def idempotent_progress(request: object) -> dict[str, object]:
    """What an interrupted earlier run of this request noted before it stopped.

    Empty for a first run and for a request without an ``Idempotency-Key``.
    A handler that takes over an interrupted claim reads this to finish what
    the earlier run promised, such as a notice owed for a write it made.
    """
    claim = _request_claim(request)
    if claim is None or not idempotency_record_pending(claim):
        return {}
    return dict(claim.response_body)


async def record_idempotent_progress(request: object, progress: dict[str, object]) -> None:
    """Note on the still-pending claim what this run is about to do, before it does it.

    A retry that takes the claim over after this run is interrupted reads it
    back through ``idempotent_progress``. Without an ``Idempotency-Key`` there
    is no claim and nothing to note.
    """
    claim = _request_claim(request)
    if claim is None:
        return
    noted = replace(claim, response_body=dict(progress))
    await content_runtime.complete_api_idempotency_record(None, record=noted)
    store_request_claim(request, noted)


async def note_saved_progress(request: object, progress: dict[str, object]) -> None:
    """Keep with the claim what this run has saved, so a retry goes on from there.

    The write stands whether or not the note does, so a claim that cannot be
    updated is logged and the run goes on.
    """
    try:
        await record_idempotent_progress(request, progress)
    except Exception as exc:
        log.warning("idempotent_progress_not_noted", noted=sorted(progress), error=str(exc))


async def release_refused_request(request: object) -> None:
    """Give back the key of a request that was refused before it saved anything.

    A key that stays claimed says that the write may have landed, and holds the
    refused body. Given back, it lets the client send the same request again
    once nothing stands in its way, or a changed one. The caller has to hear
    the refusal, so a key that can't be given back is logged.

    An interrupted run that this one took over may have saved something, so its
    key stays claimed: the same request can be sent again, and no other one.
    """
    claim = _request_claim(request)
    if claim is None or took_over(request):
        return
    try:
        await content_runtime.release_api_idempotency_record(None, record=claim)
    except Exception as exc:
        log.warning("api_idempotency_release_failed", path=claim.path, error=str(exc))


@contextlib.asynccontextmanager
async def refusals_give_the_key_back(request: object) -> AsyncGenerator[None]:
    """Let a request that is refused before anything is saved be sent again."""
    try:
        yield
    except HTTPException:
        await release_refused_request(request)
        raise


def took_over(request: object) -> bool:
    """Whether an earlier run under this key stopped before it had its answer."""
    return getattr(_state(request), _TAKEN_OVER_ATTRIBUTE, False)


def id_to_save_under(request: object, kind: str) -> str:
    """The ID of what this request is about to save.

    Every run under one key gets the same one. So a run that took over finds
    what the earlier one saved, and doesn't save it a second time.
    """
    return id_under(_request_claim(request), kind)


def id_under(claim: ApiIdempotencyRecord | None, kind: str) -> str:
    return str(uuid5(claim.id, kind) if claim else uuid4())


def _state(request: object) -> object:
    return getattr(request, "state", request)


def store_request_claim(
    request: object, claim: ApiIdempotencyRecord, *, taken_over: bool = False
) -> None:
    """Keep the claim with its request. One that is taken over is from a run that stopped."""
    setattr(_state(request), _REQUEST_CLAIM_ATTRIBUTE, claim)
    if taken_over:
        setattr(_state(request), _TAKEN_OVER_ATTRIBUTE, True)


def _request_claim(request: object) -> ApiIdempotencyRecord | None:
    claim = getattr(_state(request), _REQUEST_CLAIM_ATTRIBUTE, None)
    return claim if isinstance(claim, ApiIdempotencyRecord) else None


def _idempotency_lock_id(
    *,
    principal_id: str,
    method: str,
    path: str,
    key: str,
) -> str:
    scope = idempotency_request_hash(
        {
            "principal_id": principal_id,
            "method": method.upper(),
            "path": path,
            "key": key,
        }
    )
    return f"idempotency:{scope}"


@contextlib.asynccontextmanager
async def idempotency_lock(
    *,
    organization_id: str,
    principal_id: str,
    method: str,
    path: str,
    key: str | None,
) -> AsyncGenerator[None]:
    if key is None:
        yield
        return

    manager = get_locks()
    lock_id = _idempotency_lock_id(
        principal_id=principal_id,
        method=method,
        path=path,
        key=key,
    )
    token = await manager.acquire(organization_id, lock_id)
    if token is None:
        raise LockAcquisitionError(lock_id, organization_id)

    async def renew_lease() -> None:
        while True:
            await asyncio.sleep(LOCK_TTL_SECONDS / 3)
            if not await manager.extend(organization_id, lock_id, token):
                log.error(
                    "idempotency_lock_lease_lost",
                    organization_id=organization_id,
                    lock_id=lock_id,
                )
                return

    renew_task = asyncio.create_task(renew_lease())
    try:
        yield
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        await manager.release(organization_id, lock_id, token)


def serialize_idempotent_request[**P, R](
    func: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    parameters = signature(func)

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        arguments = parameters.bind_partial(*args, **kwargs).arguments
        request = arguments.get("http_request") or arguments.get("request")
        key = idempotency_key(request)
        if key is None:
            return await func(*args, **kwargs)

        org = arguments.get("org")
        organization_id = str(getattr(org, "id", "unknown"))
        actor = arguments.get("auth") or arguments.get("ctx") or arguments.get("user")
        principal_id = str(
            getattr(actor, "user_id", None)
            or getattr(getattr(actor, "user", None), "id", None)
            or getattr(actor, "id", "unknown")
        )
        method = str(getattr(request, "method", "REQUEST"))
        url = getattr(request, "url", None)
        path = str(getattr(url, "path", "/direct"))

        try:
            async with idempotency_lock(
                organization_id=organization_id,
                principal_id=principal_id,
                method=method,
                path=path,
                key=key,
            ):
                return await func(*args, **kwargs)
        except LockAcquisitionError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "idempotency_in_progress",
                    "message": "An identical idempotent request is still in progress. Please retry.",
                },
            ) from exc

    return wrapper


async def replay_idempotent_response[ResponseModelT: BaseModel](
    request: Request,
    *,
    organization_id: UUID,
    principal_id: str,
    method: str,
    path: str,
    payload: object,
    response_model: type[ResponseModelT],
    content_session: object,
    replay_interrupted: bool = True,
) -> ResponseModelT | None:
    key = idempotency_key(request)
    if key is None:
        return None

    request_hash = idempotency_request_hash(payload)
    record, claimed = await reserve_idempotency_record(
        organization_id=organization_id,
        principal_id=principal_id,
        idempotency_key=key,
        method=method,
        path=path,
        payload=payload,
        content_session=content_session,
    )
    if claimed:
        store_request_claim(request, record)
        return None
    if record.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used for a different request",
        )
    if idempotency_record_pending(record):
        if not replay_interrupted:
            raise _reconcile_first(
                "The write may have landed without its receipt. "
                "Verify the target record before resuming this operation; "
                "do not discard the ledger or retry with a new key."
            )
        # Every caller executes under serialize_idempotent_request's lock, so a
        # live executor cannot hold this key: it would still own the lock this
        # request just acquired. A pending reservation observed here was
        # interrupted before its receipt completed. Adopt the claim and let the
        # handler re-execute; completion overwrites the same record id. A truly
        # in-flight duplicate never reaches this branch, because it blocks at
        # lock acquisition and surfaces as 409 lock contention instead.
        log.warning(
            "api_idempotency_interrupted_takeover",
            method=method,
            path=path,
            organization_id=str(organization_id),
        )
        store_request_claim(request, record, taken_over=True)
        return None
    response = response_model.model_validate(record.response_body)
    receipt = getattr(response, "mutation_receipt", None)
    if isinstance(receipt, MutationReceipt):
        receipt.replayed = True
    return response


async def save_idempotent_response(
    request: Request,
    *,
    organization_id: UUID,
    principal_id: str,
    method: str,
    path: str,
    payload: object,
    response: BaseModel,
    status_code: int,
    content_session: object,
    repeatable: bool = True,
) -> None:
    key = idempotency_key(request)
    if key is None:
        return

    claim = _request_claim(request)
    if claim is None:
        claim, _ = await reserve_idempotency_record(
            organization_id=organization_id,
            principal_id=principal_id,
            idempotency_key=key,
            method=method,
            path=path,
            payload=payload,
            content_session=content_session,
        )
    await complete_idempotency_record(
        claim,
        response_status_code=status_code,
        response_body=response.model_dump(mode="json"),
        content_session=content_session,
        repeatable=repeatable,
    )
