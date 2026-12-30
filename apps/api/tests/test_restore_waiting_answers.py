"""An answer of the model outlives a restore, wherever it waits.

A validation keeps its answer in a receipt until its record has it. If the database is
away at that moment, it stays there until the next job. Two servers can go on from one
backup and both ask the model the same.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.services import source_archive_store, validation_receipts
from sibyl_core.services.content_client import normalize_records
from sibyl_core.services.validation_execution import ValidationExecution
from sibyl_core.services.validation_stages import run_validation_stage
from sibyl_core.tasks.memory_validation import MemoryValidationResult
from sibyl_core.tasks.procedure_review import review_digest
from tests.test_restore_past_deleted_memories import (
    memory,
    open_store as open_store,  # noqa: PLC0414
    records,
    stops_after_the_records,
    store as store,  # noqa: PLC0414
    url as url,  # noqa: PLC0414
)
from tests.test_validation_receipt_archive import completed_result

Ask = Callable[[], Awaitable[MemoryValidationResult]]
THERE = ["failed", "stopped", "came too late", "its answer waits", "answered"]


async def answers() -> MemoryValidationResult:
    return completed_result()


async def no_answer() -> MemoryValidationResult:
    raise TimeoutError


async def not_again() -> MemoryValidationResult:
    raise AssertionError("asked the model again")


async def asked(
    server, org: str, source: str, ask: Ask, *, away: tuple[str, ...] = (), checks: Any = None
) -> str:
    """The dream job has a memory validated. The database is ``away`` in these steps."""
    [state] = normalize_records(
        await server.execute_query(
            "SELECT source_id, incarnation, generation FROM source_states WHERE source_id = $it;",
            it=source,
        )
    )
    request = {
        "org": org,
        "principal": "owner",
        "parent": source,
        "source_bindings": [state],
        "policy": "{}",
    }
    execution = ValidationExecution(review_digest(request), org, "owner")
    for step in away:
        setattr(execution, step, AsyncMock(side_effect=OSError("the database is away")))

    async def run() -> MemoryValidationResult:
        await execution.before_dispatch()
        return await ask()

    result = await run_validation_stage(
        execution=execution,
        parent_id=source,
        source_ids=[source],
        request=request,
        policy="{}",
        check_current=AsyncMock(side_effect=checks),
        run=run,
    )
    return result["status"]


async def one_run(server, org: str, source: str, how: str) -> None:
    if how == "answered":
        await asked(server, org, source, answers)
    elif how == "its answer waits":
        with pytest.raises(OSError, match="away"):
            await asked(server, org, source, answers, away=("_finish", "reconcile_result"))
    elif how == "came too late":
        with pytest.raises(OSError, match="away"):
            await asked(server, org, source, answers, checks=[None, OSError("away")])
    elif how == "failed":
        with pytest.raises(TimeoutError):
            await asked(server, org, source, no_answer)
    elif how == "stopped":
        with pytest.raises(OSError, match="away"):
            await asked(server, org, source, no_answer, away=("record_failure",))


async def restored(archive: dict, *, clean: bool = False) -> None:
    result = await content_archive.restore_content_archive_payload(archive, clean=clean)
    assert result.success, result.errors


async def the_answer_is_there(server, org: str, source: str) -> None:
    """The next backup comes back, and the next job has the answer without the model."""
    await restored(await content_archive.export_content_archive_payload(org))
    assert await asked(server, org, source, not_again) == "no_findings"
    [row] = (await records(server, "memory_validation_executions")).values()
    assert validation_receipts.capture(row["request_json"]) is None


@pytest.fixture
async def two_servers(store, open_store):
    """Both have the same memory, and only the first one's run is in the backup."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    before = await content_archive.export_content_archive_payload(org)

    async def start(there: str):
        await one_run(store, org, source, there)
        archive = await content_archive.export_content_archive_payload(org)
        for row in (await records(store, "memory_validation_executions")).values():
            validation_receipts.discard(row["request_json"])
        server = await open_store()
        await restored(before)
        return server, org, source, archive

    return start


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("there", THERE)
async def test_an_answer_that_waits_here(two_servers, there, clean):
    server, org, source, archive = await two_servers(there)
    await one_run(server, org, source, "its answer waits")

    await restored(archive, clean=clean)

    await the_answer_is_there(server, org, source)


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("here", ["failed", "stopped", "answered", "never ran"])
async def test_an_answer_that_waits_in_the_backup(two_servers, here, clean):
    server, org, source, archive = await two_servers("its answer waits")
    await one_run(server, org, source, here)

    for _ in range(2):
        await restored(archive, clean=clean)

    await the_answer_is_there(server, org, source)


@pytest.mark.parametrize("there", THERE)
@pytest.mark.parametrize("moment", ["before the answer", "before the record"])
async def test_a_restore_while_the_server_waits_for_the_model(
    two_servers, monkeypatch, there, moment
):
    server, org, source, archive = await two_servers(there)
    finish = ValidationExecution._finish

    async def answers_after_the_restore() -> MemoryValidationResult:
        if moment == "before the answer":
            await restored(archive)
        answer = completed_result()
        answer.usage.input_tokens += 1
        answer.usage.total_tokens += 1
        return answer

    async def finish_after_the_restore(self, *args, **said) -> None:
        if moment == "before the record":
            await restored(archive)
        await finish(self, *args, **said)

    with monkeypatch.context() as patched:
        patched.setattr(ValidationExecution, "_finish", finish_after_the_restore)
        try:
            await asked(server, org, source, answers_after_the_restore)
        except Exception:
            assert there in ("answered", "its answer waits"), "nothing else is in the way"

    assert await asked(server, org, source, not_again) == "no_findings"
    await the_answer_is_there(server, org, source)


@pytest.mark.parametrize("there", THERE)
@pytest.mark.parametrize("before", ["plan_source_restore", "apply_source_restore"])
async def test_a_run_that_starts_during_the_restore(two_servers, monkeypatch, there, before):
    """The restore has read by then which validations the server has."""
    server, org, source, archive = await two_servers(there)
    step = getattr(source_archive_store, before)

    async def after_a_run(*args, **kwargs):
        await one_run(server, org, source, "its answer waits")
        return await step(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(source_archive_store, before, after_a_run)
        await restored(archive)

    await the_answer_is_there(server, org, source)


@pytest.mark.parametrize("there", ["failed", "stopped"])
async def test_a_receipt_without_a_record_holds_nothing_up(two_servers, monkeypatch, there):
    """Also if the restore stops right after it wrote the records."""
    server, org, source, archive = await two_servers(there)
    await one_run(server, org, source, "its answer waits")
    await server.execute_query("DELETE memory_validation_executions;")

    with monkeypatch.context() as patched:
        patched.setattr(content_archive, "_drop_unused_receipts", stops_after_the_records())
        result = await content_archive.restore_content_archive_payload(archive)
    assert not result.success

    await restored(await content_archive.export_content_archive_payload(org))
