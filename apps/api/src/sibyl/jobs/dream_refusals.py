"""Tell a dream refusal from a failure, and log each without leaking its text.

A refusal is a verdict a check reaches on one item: its evidence no longer
verifies for its author, the author is gone, the author's or the org's monthly
budget is spent, or the item is larger than the configured model's input
budget. The item stays pending and runs once that changes. Anything else, such
as a store or provider outage, is a failure.

Refusals carry fixed messages of Sibyl's own, so their lines keep them. A
failure's message can echo whatever its raiser saw, such as a request header
or a query with memory text in it, so its line names the exception type, the
frames it passed through and the provider's sanitized detail instead.
"""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Literal

import structlog

from sibyl.persistence.auth_common import InvalidAuthClaimsError, UserNotFoundError
from sibyl_core.ai.errors import (
    LLMBudgetExceededError,
    LLMRunBudgetExceededError,
    provider_error_detail,
)
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.tasks.consolidation import ConsolidationInputBudgetExceeded

log = structlog.get_logger()

REFUSALS = (
    SourceUnavailableError,
    UserNotFoundError,
    InvalidAuthClaimsError,
    LLMBudgetExceededError,
    ConsolidationInputBudgetExceeded,
)

_TRACE_FRAMES = 8

_EVENTS = {
    "source": ("reflection_dream_source_refused", "reflection_dream_source_failed"),
    "candidate": ("reflection_dream_candidate_refused", "reflection_dream_candidate_failed"),
}


def is_refusal(exc: BaseException) -> bool:
    # The run's own token ceiling stops every item alike, so it judges none.
    return isinstance(exc, REFUSALS) and not isinstance(exc, LLMRunBudgetExceededError)


def raised_at(exc: BaseException) -> str:
    """Name the check that raised, since every evidence denial shares one message."""
    trace = _frames(exc)
    return trace[-1] if trace else type(exc).__name__


def _frames(exc: BaseException) -> list[str]:
    return [
        f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)[-_TRACE_FRAMES:]
    ]


def log_dream_error(
    exc: BaseException,
    *,
    subject: Literal["source", "candidate"],
    refused: bool | None = None,
    **fields: Any,
) -> bool:
    """Log why a dream item ended in error, and return whether it was refused.

    A source is refused whenever its exception is a refusal; the draft drain
    passes its own verdict, since a refusal after a paid call still counts.
    """
    if refused is None:
        refused = is_refusal(exc)
    refused_event, failed_event = _EVENTS[subject]
    if refused:
        log.info(refused_event, error=str(exc), raised_at=raised_at(exc), **fields)
    else:
        log.warning(
            failed_event,
            error_type=type(exc).__name__,
            raised_at=raised_at(exc),
            trace=_frames(exc),
            provider_error=provider_error_detail(exc),
            **fields,
        )
    return refused
