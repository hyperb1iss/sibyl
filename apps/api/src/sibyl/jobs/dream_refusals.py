"""Tell a dream refusal from a failure, and say where each was raised.

A refusal is a verdict a check reaches on one item: its evidence no longer
verifies for its author, the author is gone, the author's or the org's monthly
budget is spent, or the item is larger than the configured model's input
budget. The item stays pending and runs once that changes. Anything else, such
as a store or provider outage, is a failure.
"""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any

import structlog

from sibyl.persistence.auth_common import InvalidAuthClaimsError, UserNotFoundError
from sibyl_core.ai.errors import LLMBudgetExceededError, LLMRunBudgetExceededError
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


def is_refusal(exc: BaseException) -> bool:
    # The run's own token ceiling stops every item alike, so it judges none.
    return isinstance(exc, REFUSALS) and not isinstance(exc, LLMRunBudgetExceededError)


def raised_at(exc: BaseException) -> str:
    """Name the check that raised, since every evidence denial shares one message."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return type(exc).__name__
    frame = frames[-1]
    return f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"


def log_source_error(exc: BaseException, **fields: Any) -> bool:
    """Log why a source pass ended in error, and return whether it was refused."""
    refused = is_refusal(exc)
    if refused:
        log.info(
            "reflection_dream_source_refused",
            error=str(exc),
            raised_at=raised_at(exc),
            **fields,
        )
    else:
        log.warning(
            "reflection_dream_source_failed",
            error=str(exc),
            raised_at=raised_at(exc),
            exc_info=(type(exc), exc, exc.__traceback__),
            **fields,
        )
    return refused
