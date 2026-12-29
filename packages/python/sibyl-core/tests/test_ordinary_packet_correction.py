"""Packet ancestry survives the ordinary correction and progress owners."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from sibyl_core.ai.llm.extractor import Extractor
from sibyl_core.backends.surreal.value_digests import recorded_digests
from sibyl_core.services import (
    automatic_reflection,
    ordinary_cohort,
    ordinary_publication,
    procedure_validation,
    reflection_validation,
)
from sibyl_core.services.automatic_reflection import (
    _persist_corrected,
    _reflection_root,
)
from sibyl_core.services.content_raw_persistence import remember_raw_memory, save_raw_memory
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.reflection_validation import (
    prepare_stored_reflection,
    validate_reflection_stage,
)
from sibyl_core.services.source_observations import SourceUnavailableError
from sibyl_core.services.validation_progress import ProgressContext
from sibyl_core.tasks._evidence_json import canonical
from sibyl_core.tasks.consolidation import ConsolidationInputBudgetExceeded
from sibyl_core.tasks.episode_evidence import project_episode
from sibyl_core.tasks.memory_progress import ProgressCriticOutput
from sibyl_core.tasks.memory_validation import CriticOutput
from sibyl_core.tasks.ordinary_packets import QUALIFICATION, prepare_ordinary_packets
from sibyl_core.tasks.procedure_review import ReviewSubmission
from tests.bookkeeping_writes import CAPTURE_BOOKKEEPING_WRITES, recall_capture
from tests.test_episode_evidence import _encoded, _episode
from tests.test_ordinary_cohort import content_store as content_store
from tests.validation_policy import offline_policy


def install(monkeypatch, output, output_type=CriticOutput):
    reader = Extractor(
        output_type, agent=Agent(TestModel(custom_output_args=output), output_type=output_type)
    )
    monkeypatch.setattr(
        procedure_validation,
        "validation_extractor",
        AsyncMock(side_effect=lambda *_: (reader, offline_policy())),
    )
    monkeypatch.setattr(
        procedure_validation,
        "_validation_extractor",
        AsyncMock(side_effect=lambda *_: (reader, offline_policy())),
    )
    return reader


async def create_candidate(
    content_store,
    monkeypatch,
    *,
    statement="Preserve packet scope",
    complete=False,
    recalled=False,
    title="",
):
    monkeypatch.setattr(
        "sibyl_core.services.content_models.configured_raw_memory_embedding_provider", lambda: None
    )
    artifact = canonical(_episode()).encode()
    source = await remember_raw_memory(
        organization_id="org",
        principal_id="owner",
        source_id="controller",
        title=title,
        raw_content=artifact.decode(),
        embedding_provider=None,
    )
    citation = project_episode(source.id, artifact, prefix="s0").citations["s0.goal"]
    start, end = citation.ranges[0]
    output = {
        "procedure": {
            "kind": "pattern",
            "goal": {
                "statement": statement,
                "label": "inferred",
                "support": [{"episode_id": source.id, "start_byte": start, "end_byte": end}],
            },
        },
        "abstention_reason": None,
    }
    install(monkeypatch, output)
    resolver = AsyncMock(return_value=SourceReadAuthority("owner"))
    ids = [source.id]
    packet_binding = None
    if complete:
        other = await remember_raw_memory(
            organization_id="org",
            principal_id="owner",
            source_id="second-controller",
            raw_content=canonical({**_episode(), "goal": "second observation"}),
            embedding_provider=None,
        )
        ids.append(other.id)
    else:
        packets = await ordinary_cohort.prepare_stored_source_packets(
            "org", "owner", source.id, resolver
        )
        packet_binding = packets[0].binding
    if recalled:
        for identifier in ids:
            await recall_capture(content_store, "org", identifier)
    candidate, origin = await ordinary_cohort.propose_stored_cohort(
        "org",
        "owner",
        ids,
        resolver,
        authorize=AsyncMock(),
        packet_binding=packet_binding,
    )
    assert candidate is not None
    parent = await prepare_stored_reflection("org", "owner", candidate.id, resolver)
    return parent, resolver, origin


async def correct_candidate(parent, resolver, monkeypatch, *, without=""):
    payload = json.loads(parent.prepared.payload_json)
    finding = {
        "claim_path": "/content",
        "claim_sha256": payload["assertion_hashes"]["/content"],
        "evidence_refs": [{"evidence_id": "s0.goal"}],
        "basis": "factual_contradiction",
        "disposition": "reconsider",
        "critique": "Keep the observation explicitly local to this packet.",
    }
    install(monkeypatch, {"findings": [finding]})
    critique = await validate_reflection_stage(parent, resolver)
    review = ReviewSubmission.model_validate(critique["submission"])
    content = parent.candidate.content + "\nThis observation is local to the cited packet."
    output = {
        "content": content.replace(without, "") if without else content,
        "abstention_reason": None,
        "assessments": [
            {
                "finding_id": review.finding_ids()[0],
                "disposition": "accepted",
                "explanation": "Retain the source-local qualification.",
                "evidence_refs": [{"evidence_id": "s0.goal"}],
            }
        ],
    }
    install(monkeypatch, output)
    correction = await validate_reflection_stage(
        parent, resolver, review, review_execution_id=str(critique["execution_id"])
    )
    return critique, review, correction


async def critique_correction(parent, child, resolver, monkeypatch, critique, review, correction):
    prepared = await prepare_stored_reflection("org", "owner", child.id, resolver)
    install(
        monkeypatch,
        {
            "findings": [],
            "prior_assessments": [
                {
                    "finding_id": review.finding_ids()[0],
                    "disposition": "resolved",
                    "supported_reduction": "The observation remains local to the packet.",
                    "remaining_concern": None,
                    "evidence_refs": [{"evidence_id": "s0.goal"}],
                }
            ],
        },
        ProgressCriticOutput,
    )
    context = ProgressContext(
        parent.prepared, str(critique["execution_id"]), str(correction["execution_id"])
    )
    return await validate_reflection_stage(prepared, resolver, progress_context=context)


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("remove_qualification", [False, True])
async def test_ordinary_correction_progress_and_removed_marker_keep_protected_root(
    content_store, monkeypatch, complete, remove_qualification
):
    from sibyl_core.tasks.ordinary_proposals import QUALIFICATION as COMPLETE_QUALIFICATION

    parent, resolver, origin = await create_candidate(content_store, monkeypatch, complete=complete)
    qualification = COMPLETE_QUALIFICATION if complete else QUALIFICATION
    critique, review, correction = await correct_candidate(
        parent, resolver, monkeypatch, without=qualification if remove_qualification else ""
    )
    if remove_qualification:
        assert correction["status"] == "abstain" and correction["content"] is None
        assert correction["usage"]["requests"] == 1
        assert correction["reason"] == (
            "correction_removed_source_qualification"
            if complete
            else "correction_removed_packet_qualification"
        )
        return
    assert correction["status"] == "corrected"
    child = await _persist_corrected(
        parent, resolver, correction, review_execution_id=str(critique["execution_id"])
    )
    prepared = await prepare_stored_reflection("org", "owner", child.id, resolver)
    assert prepared.evidence == parent.evidence and qualification in prepared.candidate.content
    assert {ref["execution_id"] for ref in prepared.origin_dependencies} == {
        origin,
        correction["execution_id"],
    }
    progress = await critique_correction(
        parent, child, resolver, monkeypatch, critique, review, correction
    )
    assert progress["status"] == "no_findings" and progress["progress"] == "accepted"
    stages = await content_store.execute_query("SELECT * FROM memory_validation_executions;")
    assert len(stages) == 4
    progress_row = next(row for row in stages if row["uuid"] == progress["execution_id"])
    assert origin in progress_row["dependency_ids"]
    assert correction["execution_id"] in progress_row["dependency_ids"]
    await save_raw_memory(
        replace(
            child,
            metadata={
                key: value for key, value in child.metadata.items() if key != "automatic_correction"
            },
        ),
        expected_revision=child.revision,
    )
    assert await _reflection_root("org", "owner", child.id, resolver) == parent.memory.id
    assert (
        len(await content_store.execute_query("SELECT * FROM memory_validation_executions;")) == 4
    )


# What 1.7.0 and 1.7.1 hashed, as 1.7.0 shipped it but for the name `$parent`, which
# SurrealDB 4 reserves.
COHORT_SNAPSHOT_1_7 = """
LET $captures=(SELECT * OMIT embedding, retrieval_count, citation_count, misled_count, last_recalled_at, last_used_at, metadata.embedding_metadata FROM raw_captures WHERE organization_id=$org AND uuid IN $source_ids ORDER BY uuid);
LET $states=(SELECT * OMIT validation_write_witness FROM source_states WHERE organization_id=$org
    AND source_kind='raw_capture' AND source_id IN $source_ids ORDER BY source_id);
LET $snapshot={captures:$captures,states:$states};
LET $snapshot_digest=crypto::sha256(type::string($snapshot));
"""
ORDINARY_SNAPSHOT_1_7 = """
LET $snapshot = {
    captures: (SELECT * FROM raw_captures WHERE organization_id=$org AND uuid IN $source_ids ORDER BY uuid),
    states: (SELECT * OMIT validation_write_witness FROM source_states WHERE organization_id=$org AND source_kind='raw_capture' AND source_id IN $source_ids ORDER BY source_id),
    checkpoint: (SELECT uuid, organization_id, source_id, request_json, candidate_fingerprints[$validated_parent] AS fingerprint FROM dream_source_checkpoints WHERE organization_id=$org AND candidate_fingerprints[$validated_parent] != NONE),
    derivations: (SELECT * FROM memory_derivations WHERE organization_id=$org AND target_kind='raw_capture' AND target_id IN $source_ids ORDER BY target_id)
};
LET $snapshot_digest = crypto::sha256(type::string($snapshot));
"""


def as_release_1_7(patch):
    guard = ordinary_cohort.COHORT_GUARD
    assert ordinary_cohort.COHORT_SNAPSHOT in guard
    patch.setattr(
        ordinary_cohort,
        "COHORT_GUARD",
        guard.replace(ordinary_cohort.COHORT_SNAPSHOT, COHORT_SNAPSHOT_1_7),
    )
    patch.setattr(ordinary_cohort, "COHORT_SNAPSHOT", COHORT_SNAPSHOT_1_7)
    for module in (automatic_reflection, ordinary_publication, reflection_validation):
        patch.setattr(module, "ORDINARY_SNAPSHOT", ORDINARY_SNAPSHOT_1_7)


async def waiting_draft(content_store, monkeypatch, result, **options):
    """A finished proposal, or the finished correction of one, that nobody published yet."""
    parent, resolver, _ = await create_candidate(content_store, monkeypatch, **options)
    if result == "proposal":
        return parent, parent.memory.id, resolver
    critique, _, correction = await correct_candidate(parent, resolver, monkeypatch)
    child = await _persist_corrected(
        parent, resolver, correction, review_execution_id=str(critique["execution_id"])
    )
    return parent, child.id, resolver


async def assert_reviewable_until_edited(content_store, parent, draft_id, resolver):
    # The automatic review starts here, and refuses a draft whose sources changed.
    assert await _reflection_root("org", "owner", draft_id, resolver) == parent.memory.id
    await content_store.execute_query(
        "UPDATE raw_captures SET tags=['edited'] WHERE uuid=$uuid;", uuid=parent.sources[0].id
    )
    with pytest.raises(SourceUnavailableError):
        await _reflection_root("org", "owner", draft_id, resolver)


@pytest.mark.parametrize("result", ["proposal", "correction"])
@pytest.mark.parametrize("complete", [False, True])
async def test_a_draft_made_by_1_7_is_still_reviewed(content_store, monkeypatch, result, complete):
    with monkeypatch.context() as patch:
        as_release_1_7(patch)
        draft = await waiting_draft(
            content_store, monkeypatch, result, complete=complete, recalled=True
        )
    await assert_reviewable_until_edited(content_store, *draft)


def as_the_engine_of_1_10(patch):
    """Give each snapshot the digest that the embedded engine of 1.10.0 gave it."""
    today = "crypto::sha256(type::string($snapshot))"
    earlier = recorded_digests("$snapshot") + "[1]"
    cohort = ordinary_cohort.COHORT_SNAPSHOT
    assert today in cohort and cohort in ordinary_cohort.COHORT_GUARD
    for name in ("COHORT_SNAPSHOT", "COHORT_GUARD"):
        patch.setattr(ordinary_cohort, name, getattr(ordinary_cohort, name).replace(today, earlier))
    for module in (automatic_reflection, ordinary_publication, reflection_validation):
        assert today in module.ORDINARY_SNAPSHOT
        patch.setattr(module, "ORDINARY_SNAPSHOT", module.ORDINARY_SNAPSHOT.replace(today, earlier))


@pytest.mark.parametrize("result", ["proposal", "correction"])
@pytest.mark.parametrize("release", ["1.7", "1.10"])
async def test_a_draft_from_before_the_engine_changed_is_still_reviewed(
    content_store, monkeypatch, result, release
):
    with monkeypatch.context() as patch:
        if release == "1.7":
            as_release_1_7(patch)
        as_the_engine_of_1_10(patch)
        draft = await waiting_draft(content_store, monkeypatch, result, title="two\nlines")
    await assert_reviewable_until_edited(content_store, *draft)


@pytest.mark.parametrize("result", ["proposal", "correction"])
@pytest.mark.parametrize("write", CAPTURE_BOOKKEEPING_WRITES)
async def test_a_draft_is_reviewed_after_a_write_that_edits_nothing(
    content_store, monkeypatch, result, write
):
    draft = await waiting_draft(content_store, monkeypatch, result)
    for identifier in draft[0].source_ids:
        await write(content_store, "org", identifier)
    await assert_reviewable_until_edited(content_store, *draft)


async def test_packet_oversized_candidate_keeps_returned_usage_and_sends_no_critic(
    content_store, monkeypatch
):
    parent, resolver, _ = await create_candidate(
        content_store, monkeypatch, statement="Observed boundary " * 4000
    )
    reader = install(monkeypatch, {"findings": []})
    reader.extract_with_usage = AsyncMock(wraps=reader.extract_with_usage)
    with pytest.raises(ConsolidationInputBudgetExceeded):
        await validate_reflection_stage(parent, resolver)
    reader.extract_with_usage.assert_not_awaited()
    stages = await content_store.execute_query("SELECT * FROM memory_validation_executions;")
    assert len(stages) == 1 and stages[0]["state"] == "returned"
    assert json.loads(stages[0]["usage_json"])["requests"] == 1
    assert stages[0]["result_json"]


async def test_packet_candidate_write_failure_keeps_execution_and_replays_returned_output(
    content_store, monkeypatch
):
    from sibyl_core.services import validation_candidate

    insert = validation_candidate.insert_validation_candidate
    extract = Extractor.extract_with_usage
    sends = []

    async def tracked_extract(self, prompt):
        sends.append(prompt)
        return await extract(self, prompt)

    async def interrupted(*args):
        raise ValueError("candidate insert interrupted")

    monkeypatch.setattr(Extractor, "extract_with_usage", tracked_extract)
    monkeypatch.setattr(validation_candidate, "insert_validation_candidate", interrupted)
    with pytest.raises(ValueError, match="candidate insert interrupted") as failure:
        await create_candidate(content_store, monkeypatch)
    stages = await content_store.execute_query("SELECT * FROM memory_validation_executions;")
    assert len(stages) == 1 and stages[0]["state"] == "returned"
    assert failure.value.execution_id == stages[0]["uuid"]
    assert failure.value.execution_state == "returned"
    assert len(sends) == 1
    request = json.loads(stages[0]["request_json"])
    monkeypatch.setattr(validation_candidate, "insert_validation_candidate", insert)
    candidate, execution = await ordinary_cohort.propose_stored_cohort(
        "org",
        "owner",
        stages[0]["source_ids"],
        AsyncMock(return_value=SourceReadAuthority("owner")),
        authorize=AsyncMock(),
        packet_binding=request["evidence_packet"],
    )
    assert candidate is not None and execution == stages[0]["uuid"]
    assert len(sends) == 1


def test_packet_indivisible_exchange_is_explicit_preparation_failure():
    episode = _episode()
    response = episode["trace"][2]["payload"]
    response["raw"]["choices"][0]["message"]["content"] = "λ" * 80_000
    response["body_base64"], response["body_sha256"] = _encoded(response["raw"])
    with pytest.raises(ConsolidationInputBudgetExceeded):
        prepare_ordinary_packets(
            "source",
            canonical(episode).encode(),
            input_chars=lambda packet: len(packet.payload_json),
            max_input_chars=40_000,
        )
