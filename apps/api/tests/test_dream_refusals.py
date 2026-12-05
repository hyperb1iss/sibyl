"""Every source pass that ends in error says why, at the level its cause deserves."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from structlog.testing import capture_logs

from sibyl.jobs import ordinary_cohorts, reflection
from sibyl_core.ai.errors import LLMBudgetExceededError, LLMRunBudgetExceededError
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.tasks.consolidation import ConsolidationInputBudgetExceeded


def _sources(*identifiers: str) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            id=identifier,
            principal_id="owner",
            memory_scope="private",
            scope_key="owner",
            project_id=None,
            raw_content="evidence",
        )
        for identifier in identifiers
    ]


def _source_events(logs: list[dict]) -> list[dict]:
    return [
        entry
        for entry in logs
        if entry["event"] in {"reflection_dream_source_refused", "reflection_dream_source_failed"}
    ]


async def test_a_failed_cohort_preparation_logs_where_it_was_raised(monkeypatch):
    async def partition(*_args):
        raise ConnectionError("content store unreachable")

    monkeypatch.setattr(ordinary_cohorts, "writable_source_authority", AsyncMock())
    monkeypatch.setattr(ordinary_cohorts, "partition_stored_cohort", partition)

    with capture_logs() as logs:
        results, _consumed = await ordinary_cohorts.reflect_cohorts(
            "org", _sources("a", "b"), dry_run=False
        )

    assert results[0]["outcome"] == "error"
    assert results[0]["refused"] is False
    (event,) = _source_events(logs)
    assert event["event"] == "reflection_dream_source_failed"
    assert event["log_level"] == "warning"
    assert event["group_id"] == "org"
    assert event["source_ids"] == ["a", "b"]
    assert event["stage_kind"] == "ordinary_cohort_preparation"
    assert event["error_type"] == "ConnectionError"
    assert event["raised_at"].startswith("test_dream_refusals.py:")
    assert event["raised_at"].endswith(" partition")
    assert event["trace"][-1] == event["raised_at"]
    assert any(frame.endswith(" reflect_cohorts") for frame in event["trace"])


@pytest.mark.parametrize("subject", ["source", "candidate"])
async def test_a_failure_line_never_carries_the_exception_text(subject):
    """A failure's message can echo what its raiser saw, such as a header."""
    from sibyl.jobs.dream_refusals import log_dream_error

    def send():
        raise ConnectionError("Illegal header value b'Bearer SENTINEL-KEY\\n'")

    with capture_logs() as logs:
        try:
            send()
        except ConnectionError as exc:
            refused = log_dream_error(exc, subject=subject, item="x")

    assert refused is False
    (event,) = logs
    assert event["event"] == f"reflection_dream_{subject}_failed"
    assert event["error_type"] == "ConnectionError"
    assert event["raised_at"].endswith(" send")
    assert "SENTINEL" not in repr(event)
    assert "exc_info" not in event


@pytest.mark.parametrize(
    ("error", "refused"),
    [
        (SourceUnavailableError(), True),
        (LLMBudgetExceededError("LLM user monthly budget exceeded"), True),
        (ConsolidationInputBudgetExceeded(53_000, 40_000, model="claude-haiku-5-5"), True),
        (LLMRunBudgetExceededError("run token ceiling reached"), False),
        (ConnectionError("provider unreachable"), False),
    ],
)
async def test_a_cohort_proposal_error_logs_as_refused_or_failed(monkeypatch, error, refused):
    error.__dict__.update(execution_id="execution-1", execution_state="failed")
    monkeypatch.setattr(ordinary_cohorts, "writable_source_authority", AsyncMock())
    monkeypatch.setattr(
        ordinary_cohorts, "partition_stored_cohort", AsyncMock(return_value=[["a", "b"]])
    )
    monkeypatch.setattr(ordinary_cohorts, "propose_stored_cohort", AsyncMock(side_effect=error))

    with capture_logs() as logs:
        results, _consumed = await ordinary_cohorts.reflect_cohorts(
            "org", _sources("a", "b"), dry_run=False
        )

    assert results[0]["refused"] is refused
    (event,) = _source_events(logs)
    if refused:
        assert (event["event"], event["log_level"]) == ("reflection_dream_source_refused", "info")
    else:
        assert (event["event"], event["log_level"]) == ("reflection_dream_source_failed", "warning")
    assert event["stage_kind"] == "ordinary_cohort"
    assert event["source_ids"] == ["a", "b"]
    assert event["operation_id"] == "execution-1"
    assert event["execution_state"] == "failed"
    assert event["raised_at"]


async def test_each_unfinished_packet_page_logs_and_one_failure_marks_the_source_failed(
    monkeypatch,
):
    manifest = {"source_id": "source", "pages": [0, 1, 2]}
    packets = [
        SimpleNamespace(binding={"manifest": manifest, "index": index}, sha256=str(index))
        for index in range(3)
    ]
    monkeypatch.setattr(
        ordinary_cohorts, "prepare_stored_source_packets", AsyncMock(return_value=packets)
    )
    monkeypatch.setattr(ordinary_cohorts, "writable_source_authority", AsyncMock())
    failures = {1: SourceUnavailableError(), 2: ConnectionError("provider unreachable")}

    async def propose(*_args, packet_binding, **_kwargs):
        index = packet_binding["index"]
        if index in failures:
            raise failures[index]
        return SimpleNamespace(id=f"candidate-{index}"), f"execution-{index}"

    monkeypatch.setattr(ordinary_cohorts, "propose_stored_cohort", propose)

    with capture_logs() as logs:
        mixed = await ordinary_cohorts._reflect_packet_source("org", "owner", "source")

    assert [page.get("refused") for page in mixed["pages"]] == [None, True, False]
    assert mixed["outcome"] == "error"
    assert mixed["refused"] is False
    assert [(event["event"], event["packet_index"]) for event in _source_events(logs)] == [
        ("reflection_dream_source_refused", 1),
        ("reflection_dream_source_failed", 2),
    ]

    failures[2] = SourceUnavailableError()
    refused = await ordinary_cohorts._reflect_packet_source("org", "owner", "source")
    assert refused["refused"] is True

    failures.clear()
    complete = await ordinary_cohorts._reflect_packet_source("org", "owner", "source")
    assert complete["outcome"] == "reflected"
    assert "refused" not in complete


async def test_a_packet_source_that_cannot_be_prepared_logs_its_refusal(monkeypatch):
    monkeypatch.setattr(
        ordinary_cohorts,
        "prepare_stored_source_packets",
        AsyncMock(side_effect=SourceUnavailableError()),
    )

    with capture_logs() as logs:
        result = await ordinary_cohorts._reflect_packet_source("org", "owner", "source")

    assert (result["outcome"], result["refused"]) == ("error", True)
    (event,) = _source_events(logs)
    assert event["event"] == "reflection_dream_source_refused"
    assert event["stage_kind"] == "ordinary_packet_manifest"


async def test_the_cycle_summary_counts_source_refusals_and_budget_refusals(monkeypatch):
    budget = {"kind": "monthly", "subject_type": "user"}
    sources = [
        {"source_ids": ["a"], "outcome": "error", "refused": True, "budget": budget},
        {"source_ids": ["b"], "outcome": "error", "refused": False, "budget": None},
        {"source_ids": ["c"], "outcome": "reflected"},
    ]
    candidates = [
        {"candidate_id": "d", "outcome": "error", "refused": True, "budget": None},
    ]
    monkeypatch.setattr(reflection, "_reflect_dream_sources", AsyncMock(return_value=sources))
    monkeypatch.setattr(reflection, "_drain_dream_candidates", AsyncMock(return_value=candidates))

    with capture_logs() as logs:
        receipt = await reflection.run_reflection_dream_cycle({}, "org")

    assert (receipt["failed"], receipt["refused"], receipt["budget_refused"]) == (3, 2, 1)
    (summary,) = [entry for entry in logs if entry["event"] == "reflection_dream_cycle_completed"]
    assert (summary["failed"], summary["refused"], summary["budget_refused"]) == (3, 2, 1)
