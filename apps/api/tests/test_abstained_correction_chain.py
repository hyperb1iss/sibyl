"""A correction chain that ends in an abstention is retired whole."""

import json
from dataclasses import replace
from itertools import cycle
from unittest.mock import AsyncMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from sibyl.jobs import reflection
from sibyl.persistence.surreal import content
from sibyl_core.ai.llm.extractor import Extractor
from sibyl_core.services import content_client, procedure_validation
from sibyl_core.services.automatic_reflection import (
    _persist_corrected,
    automatically_review_reflection,
)
from sibyl_core.services.content_raw_persistence import save_raw_memory
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.reflection_validation import (
    prepare_stored_reflection,
    validate_reflection_stage,
)
from sibyl_core.services.surreal_content import get_raw_memory, remember_raw_memory
from sibyl_core.tasks.memory_progress import ProgressCriticOutput
from sibyl_core.tasks.memory_validation import CriticOutput
from sibyl_core.tasks.procedure_review import ReviewSubmission, review_digest
from tests.test_automatic_dream_validation import ordinary_graph as ordinary_graph  # noqa: PLC0414
from tests.test_dream_source_checkpoints import dream_store as dream_store  # noqa: PLC0414


@pytest.fixture
async def corrected_chain(dream_store, monkeypatch):
    await remember_raw_memory(
        organization_id="dream-org",
        principal_id="owner",
        source_id="session",
        raw_content="Decision: validate inputs before parsing.",
        embedding_provider=None,
    )
    await reflection.run_reflection_dream_cycle({}, "dream-org", candidate_limit=0)
    rows = await dream_store.execute_query(
        "SELECT * FROM raw_captures WHERE capture_surface='reflection_candidate';"
    )
    resolver = AsyncMock(return_value=SourceReadAuthority("owner"))
    parent = await prepare_stored_reflection("dream-org", "owner", rows[0]["uuid"], resolver)
    assertion = json.loads(parent.prepared.payload_json)["assertions"]["/content"]
    review = ReviewSubmission(
        parent_operation_id=json.loads(parent.prepared.payload_json)["parent_operation_id"],
        parent_candidate_sha256=json.loads(parent.prepared.payload_json)["parent_candidate_sha256"],
        findings=[
            {
                "claim_path": "/content",
                "claim_sha256": review_digest(assertion),
                "evidence_refs": [{"evidence_id": "s0"}],
                "basis": "factual_contradiction",
                "disposition": "reconsider",
                "critique": "Preserve the observed ordering.",
            }
        ],
    )
    output = {
        "content": "Validate inputs before parsing.",
        "abstention_reason": None,
        "assessments": [
            {
                "finding_id": review.finding_ids()[0],
                "disposition": "accepted",
                "explanation": "The original decision specifies ordering.",
                "evidence_refs": [{"evidence_id": "s0"}],
            }
        ],
    }
    extractor = Extractor(
        CriticOutput, agent=Agent(TestModel(custom_output_args=output), output_type=CriticOutput)
    )
    monkeypatch.setattr(
        procedure_validation,
        "validation_extractor",
        AsyncMock(return_value=(extractor, '{"max_input_chars":40000,"model":"offline"}')),
    )
    outcome = await validate_reflection_stage(parent, resolver, review)
    assert outcome["status"] == "corrected"

    first = await _persist_corrected(parent, resolver, outcome)
    replay = await _persist_corrected(parent, resolver, outcome)
    assert first.id == replay.id
    assert first.revision == replay.revision
    child = await prepare_stored_reflection("dream-org", "owner", first.id, resolver)
    assert child.candidate.content == output["content"]
    critic = Extractor(
        CriticOutput,
        agent=Agent(
            TestModel(
                custom_output_args={"findings": [review.findings[0].model_dump(mode="json")]}
            ),
            output_type=CriticOutput,
        ),
    )
    recheck = Extractor(
        ProgressCriticOutput,
        agent=Agent(
            TestModel(
                custom_output_args={
                    "findings": [],
                    "abstention_reason": "Evidence supports no further useful correction.",
                    "prior_assessments": [
                        {
                            "finding_id": review.finding_ids()[0],
                            "disposition": "resolved",
                            "supported_reduction": "The corrected ordering agrees with the original decision.",
                            "remaining_concern": None,
                            "evidence_refs": [{"evidence_id": "s0"}],
                        }
                    ],
                }
            ),
            output_type=ProgressCriticOutput,
        ),
    )
    monkeypatch.setattr(
        procedure_validation,
        "_validation_extractor",
        AsyncMock(return_value=(recheck, '{"max_input_chars":40000,"model":"offline"}')),
    )
    monkeypatch.setattr(
        procedure_validation,
        "validation_extractor",
        AsyncMock(
            side_effect=cycle(
                [
                    (critic, '{"max_input_chars":40000,"model":"offline"}'),
                    (extractor, '{"max_input_chars":40000,"model":"offline"}'),
                ]
            )
        ),
    )
    return parent, resolver, first


async def _states(*memories) -> list[tuple[str, object]]:
    rows = [
        await get_raw_memory(organization_id="dream-org", memory_id=memory.id)
        for memory in memories
    ]
    return [(row.review_state, row.metadata.get("autonomy_outcome")) for row in rows]


async def test_an_abstention_archives_every_draft_of_the_chain(corrected_chain):
    parent, resolver, child = corrected_chain

    result = await automatically_review_reflection("dream-org", "owner", parent.memory.id, resolver)

    assert result.status == "abstained"
    assert await _states(parent.memory, child) == [("archived", "abstained")] * 2


async def _archive(memory, **metadata) -> None:
    stored = await get_raw_memory(organization_id="dream-org", memory_id=memory.id)
    await save_raw_memory(
        replace(
            stored,
            review_state="archived",
            metadata={**stored.metadata, "review_state": "archived", **metadata},
        ),
        expected_revision=stored.revision,
    )


async def _drain() -> dict[str, object]:
    return await reflection.run_reflection_dream_cycle(
        {}, "dream-org", source_limit=0, candidate_limit=50
    )


async def test_the_drain_archives_a_correction_left_under_an_abstained_parent(corrected_chain):
    parent, _, child = corrected_chain
    await _archive(
        parent.memory,
        autonomy_outcome="abstained",
        archive_reason="evidence_abstention",
        automatic_validation_executions=["execution-1"],
    )
    procedure_validation.validation_extractor.reset_mock()

    drained = await _drain()

    assert (drained["failed"], drained["archived"]) == (0, 1)
    assert await _states(child) == [("archived", "abstained")]
    stored = await get_raw_memory(organization_id="dream-org", memory_id=child.id)
    assert stored.metadata["archive_reason"] == "evidence_abstention"
    procedure_validation.validation_extractor.assert_not_called()
    assert (await _drain())["candidates_scanned"] == 0


async def test_the_drain_archives_a_draft_whose_correction_came_to_nothing(corrected_chain):
    parent, _, child = corrected_chain
    await _archive(child, autonomy_outcome="exception", archive_reason="duplicate_candidate")

    drained = await _drain()

    assert (drained["failed"], drained["archived"]) == (0, 1)
    assert await _states(parent.memory) == [("archived", "abstained")]
    assert (await _drain())["candidates_scanned"] == 0


async def _set_back(memory, how: str) -> None:
    if how == "review":
        await content.update_raw_capture_review_state(
            None,
            organization_id="dream-org",
            capture_id=memory.id,
            review_state="pending",
        )
        return
    stored = await get_raw_memory(organization_id="dream-org", memory_id=memory.id)
    restored = await apply_memory_correction(
        organization_id="dream-org",
        source_id=memory.id,
        principal_id="owner",
        action="restore",
        reason="still right",
        expected_revision=stored.observed_revision,
    )
    assert restored.applied


@pytest.mark.parametrize("how", ["review", "restore"])
@pytest.mark.parametrize("draft", ["parent", "child", "both"])
async def test_the_drain_does_not_archive_a_draft_that_a_person_set_back(
    corrected_chain, dream_store, monkeypatch, draft, how
):
    parent, _, child = corrected_chain
    monkeypatch.setattr(content, "surreal_content_client", content_client.surreal_content_client)
    # The route's answer wants real ids, and the people here are only named.
    monkeypatch.setattr(
        content,
        "_raw_captures_from_rows",
        AsyncMock(side_effect=lambda _organization_id, rows: rows),
    )
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(side_effect=RuntimeError("no graph in this test")),
    )
    assert (await _drain())["archived"] == 1
    assert await _states(parent.memory, child) == [("archived", "abstained")] * 2
    kept = {"parent": [parent.memory], "child": [child], "both": [parent.memory, child]}[draft]
    for memory in kept:
        await _set_back(memory, how)

    for _night in range(2):
        assert (await _drain())["archived"] == 0

    assert [state for state, _ in await _states(*kept)] == ["pending"] * len(kept)


@pytest.mark.parametrize("other", ["archived", "pending"])
@pytest.mark.parametrize("draft", ["parent", "child"])
async def test_the_drain_does_not_archive_a_draft_that_a_person_rewrote(
    corrected_chain, monkeypatch, draft, other
):
    """The other half of the chain may have been archived before the rewrite."""
    parent, _, child = corrected_chain
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(side_effect=RuntimeError("no graph in this test")),
    )
    rewritten, rest = (parent.memory, child) if draft == "parent" else (child, parent.memory)
    if other == "archived":
        await _archive(rest, autonomy_outcome="abstained", archive_reason="evidence_abstention")
    stored = await get_raw_memory(organization_id="dream-org", memory_id=rewritten.id)
    revised = await apply_memory_correction(
        organization_id="dream-org",
        source_id=rewritten.id,
        principal_id="owner",
        action="revise",
        reason="my words",
        revised_content="Check the inputs first, then parse them.",
        expected_revision=stored.observed_revision,
    )
    assert revised.applied

    for _night in range(2):
        await _drain()

    kept = await get_raw_memory(organization_id="dream-org", memory_id=rewritten.id)
    assert (kept.review_state, kept.raw_content) == (
        "pending",
        "Check the inputs first, then parse them.",
    )


@pytest.mark.parametrize("archived_first", ["parent", "child"])
async def test_the_drain_leaves_a_chain_that_a_person_archived_part_of(
    corrected_chain, archived_first
):
    parent, _, child = corrected_chain
    archived, left = (
        (parent.memory, child) if archived_first == "parent" else (child, parent.memory)
    )
    await _archive(archived)

    await _drain()

    assert await _states(left) == [("pending", None)]
