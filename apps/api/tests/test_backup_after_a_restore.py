"""A server that was restored from a backup makes backups that can be restored.

The dream job's suggestions name the validation that they were made from. A
restore can't bring every validation back with its answer, so what it writes
instead has to hold up in the server's next backup.
"""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from sibyl.jobs import reflection
from sibyl.persistence import content_archive
from sibyl.persistence.surreal import content as content_store
from sibyl_core.ai.llm.extractor import Extractor
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.config import settings
from sibyl_core.services import procedure_validation
from sibyl_core.services.content_raw_persistence import get_raw_memory, save_raw_memory
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.tasks.memory_validation import CriticOutput
from tests import test_ordinary_cohort_learning as cohorts
from tests.test_ordinary_cohort_learning import (
    capture,
    cohort_runtime as cohort_runtime,  # noqa: PLC0414
    install_model,
)


@pytest.fixture
async def servers(monkeypatch, tmp_path):
    """Start content stores, each on its own server, and say which one is meant."""
    started = []

    def use(client) -> None:
        @asynccontextmanager
        async def session():
            yield client

        monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: client)
        monkeypatch.setattr("sibyl_core.services.content_client.surreal_content_client", session)
        monkeypatch.setattr(content_store, "surreal_content_client", session)

    async def start(client=None):
        if client is None:
            client = SurrealContentClient(url="memory://")
            await bootstrap_content_schema(client)
        started.append((client, client.close))
        monkeypatch.setattr(client, "close", AsyncMock())
        receipts = tmp_path / f"receipts-{len(started)}"
        monkeypatch.setattr(settings, "validation_receipt_dir", str(receipts))
        use(client)
        return client

    yield start
    for client, close in started[1:]:
        await close()
    client, close = started[0]
    client.close = close


async def restored(archive: dict, *, clean: bool) -> None:
    result = await content_archive.restore_content_archive_payload(archive, clean=clean)
    assert result.success, result.errors


async def suggestions(client) -> dict[str, str | None]:
    """The suggestions that are stored, each with the validation that it was made from."""
    made_from = {
        row["target_id"]: row.get("origin_execution_id")
        for row in await client.execute_query("SELECT * FROM memory_derivations;")
    }
    rows = await client.execute_query(
        "SELECT uuid FROM raw_captures WHERE capture_surface = 'reflection_candidate';"
    )
    return {row["uuid"]: made_from.get(row["uuid"]) for row in rows}


async def the_account_goes(user_id: str, *, for_good: bool) -> None:
    """Its private memories are deleted at once, and go for good 30 days later."""
    assert await content_store.soft_delete_private_raw_captures_for_user(
        user_id=user_id, purge_after=datetime.now(UTC)
    )
    if for_good:
        assert await content_store.purge_due_deleted_raw_captures()


def ask(monkeypatch, answer: dict) -> None:
    """Have the model answer the dream job's question about a pattern like this."""

    async def model(output_type=CriticOutput):
        agent = Agent(TestModel(custom_output_args=answer), output_type=output_type)
        return Extractor(output_type, agent=agent), '{"max_input_chars":40000,"model":"offline"}'

    monkeypatch.setattr(procedure_validation, "validation_extractor", model)
    monkeypatch.setattr(procedure_validation, "_validation_extractor", model)


NOTHING_FOUND = {"procedure": None, "abstention_reason": "not enough evidence"}


async def the_next_backup_can_be_restored(org: str, servers, *, clean: bool) -> None:
    backup = await content_archive.export_content_archive_payload(org)
    await restored(backup, clean=clean)
    await servers()
    await restored(backup, clean=clean)


@pytest.mark.parametrize("clean", [False, True])
async def test_after_a_backup_from_before_the_end_of_a_deleted_account(
    cohort_runtime, servers, monkeypatch, clean
):
    """Its memories go 30 days later, and this backup is from between."""
    org, context, first, _ = cohort_runtime
    await servers(first)
    sources = await capture(cohort_runtime)
    install_model(monkeypatch, sources[0])
    night = await reflection.run_reflection_dream_cycle({}, str(org.id))
    assert night["promoted"] == 1
    assert any((await suggestions(first)).values())
    await the_account_goes(context.user_id, for_good=False)
    archive = await content_archive.export_content_archive_payload(str(org.id))

    await servers()
    await restored(archive, clean=clean)
    between = await content_archive.export_content_archive_payload(str(org.id))
    await restored(between, clean=clean)
    assert await content_store.purge_due_deleted_raw_captures()
    afterwards = await content_archive.export_content_archive_payload(str(org.id))

    for backup in (between, afterwards):
        await servers()
        await restored(backup, clean=clean)


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("own", ["another suggestion", "no suggestion"])
async def test_after_a_merge_of_two_servers_that_got_different_answers(
    cohort_runtime, servers, monkeypatch, clean, own
):
    """Both went on from one backup, and each asked the model about the same memories."""
    org, _, first, _ = cohort_runtime
    await servers(first)
    sources = await capture(cohort_runtime)
    shared = await content_archive.export_content_archive_payload(str(org.id))
    install_model(monkeypatch, sources[0])
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    elsewhere = await suggestions(first)
    assert any(elsewhere.values())
    archive = await content_archive.export_content_archive_payload(str(org.id))

    second = await servers()
    await restored(shared, clean=clean)
    goal = {
        "statement": "Read the logs first",
        "label": "inferred",
        "support": [
            {
                "episode_id": sources[0]["uuid"],
                "start_byte": 0,
                "end_byte": len(sources[0]["raw_content"].encode()),
            }
        ],
    }
    answer = {
        "another suggestion": {
            "procedure": {"kind": "pattern", "goal": goal},
            "abstention_reason": None,
        },
        "no suggestion": NOTHING_FOUND,
    }[own]
    ask(monkeypatch, answer)
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    here = await suggestions(second)
    assert bool(here) == (own == "another suggestion")
    texts = "SELECT uuid, raw_content FROM raw_captures ORDER BY uuid;"
    before = await second.execute_query(texts)

    await restored(archive, clean=clean)

    assert await suggestions(second) == here
    assert await second.execute_query(texts) == before
    await the_next_backup_can_be_restored(str(org.id), servers, clean=clean)


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("promoted", ["here", "there"])
async def test_after_a_suggestion_was_promoted(
    cohort_runtime, servers, monkeypatch, clean, promoted
):
    """The dream job checks it once more before that, and its link names this check."""
    org, _, first, _ = cohort_runtime
    oid = str(org.id)
    await servers(first)
    sources = await capture(cohort_runtime)
    install_model(monkeypatch, sources[0])
    await reflection.run_reflection_dream_cycle({}, oid, candidate_limit=0)
    waiting = await content_archive.export_content_archive_payload(oid)
    assert (await reflection.run_reflection_dream_cycle({}, oid))["promoted"] == 1
    archive, here = waiting, first
    if promoted == "there":
        archive = await content_archive.export_content_archive_payload(oid)
        here = await servers()
        graph = SurrealGraphClient(group_id=oid, url="memory://")
        await prepare_graph_schema(graph)
        runtime = GraphRuntime(
            client=graph,
            entity_manager=EntityManager(graph, group_id=oid),
            relationship_manager=RelationshipManager(graph, group_id=oid),
        )
        for module in ("memory_reflection", "graph_runtime"):
            name = f"sibyl_core.services.{module}.get_surreal_graph_runtime"
            monkeypatch.setattr(name, AsyncMock(return_value=runtime))
        await restored(waiting, clean=False)

    await restored(archive, clean=clean)
    night = await reflection.run_reflection_dream_cycle({}, oid)

    assert night["failed"] == 0, night
    states = await here.execute_query(
        "SELECT VALUE review_state FROM raw_captures "
        "WHERE capture_surface = 'reflection_candidate';"
    )
    assert states == ["promoted"]
    await the_next_backup_can_be_restored(oid, servers, clean=clean)


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("deleted", ["there", "there for good", "here", "here for good"])
@pytest.mark.parametrize("state", ["running", "failed", "recorded", "never ran"])
async def test_after_a_validation_that_only_the_other_server_finished(
    cohort_runtime, servers, monkeypatch, clean, deleted, state
):
    """And its memories were deleted on one of the two."""
    org, context, first, _ = cohort_runtime
    where, _, for_good = deleted.partition(" ")
    gone = {"user_id": context.user_id, "for_good": bool(for_good)}
    await servers(first)
    sources = await capture(cohort_runtime)
    shared = await content_archive.export_content_archive_payload(str(org.id))
    install_model(monkeypatch, sources[0])
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    assert any((await suggestions(first)).values())
    answered = (await first.execute_query("SELECT * FROM memory_validation_executions;"))[0]
    if where == "there":
        await the_account_goes(**gone)
    archive = await content_archive.export_content_archive_payload(str(org.id))

    second = await servers()
    await restored(shared, clean=clean)
    if state != "never ran":
        with monkeypatch.context() as busy:
            busy.setattr(Extractor, "extract_with_usage", AsyncMock(side_effect=TimeoutError()))
            await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
        fields = (
            "result_json = $answer, usage_json = $usage"
            if state == "recorded"
            else "usage_json = NONE"
        )
        await second.execute_query(
            f"UPDATE memory_validation_executions SET state = $state, error_type = NONE, {fields};",  # noqa: S608
            state=state,
            answer=answered["result_json"],
            usage=answered["usage_json"],
        )
    if where == "here":
        await the_account_goes(**gone)

    await restored(archive, clean=clean)

    if where == "here":
        assert await suggestions(second) == {}, "a text made from what was deleted here"
    await the_next_backup_can_be_restored(str(org.id), servers, clean=clean)


@pytest.mark.parametrize("clean", [False, True])
async def test_after_the_other_server_deleted_what_was_edited_here(
    cohort_runtime, servers, monkeypatch, clean
):
    """This one found nothing in the memories, and the other one made a suggestion."""
    org, context, first, _ = cohort_runtime
    await servers(first)
    sources = await capture(cohort_runtime)
    shared = await content_archive.export_content_archive_payload(str(org.id))
    install_model(monkeypatch, sources[0])
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    await the_account_goes(context.user_id, for_good=True)
    purged = await content_archive.export_content_archive_payload(str(org.id))

    second = await servers()
    await restored(shared, clean=clean)
    ask(monkeypatch, NOTHING_FOUND)
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    for source in sources:
        for _ in range(3):
            here = await get_raw_memory(organization_id=str(org.id), memory_id=source["uuid"])
            edited = replace(here, raw_content=here.raw_content + " More.")
            await save_raw_memory(edited, expected_revision=here.revision, embedding_provider=None)

    await restored(purged, clean=clean)

    assert await suggestions(second) == {}
    assert len(await second.execute_query("SELECT uuid FROM raw_captures;")) == (0 if clean else 2)
    await the_next_backup_can_be_restored(str(org.id), servers, clean=clean)


async def test_a_clean_restore_deletes_what_was_edited_here_at_once(
    cohort_runtime, servers, monkeypatch
):
    """The archive's memories wait for their end, and an edit here is as new as that."""
    org, context, first, _ = cohort_runtime
    await servers(first)
    sources = await capture(cohort_runtime)
    shared = await content_archive.export_content_archive_payload(str(org.id))
    install_model(monkeypatch, sources[0])
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)
    await the_account_goes(context.user_id, for_good=False)
    waiting = await content_archive.export_content_archive_payload(str(org.id))

    second = await servers()
    await restored(shared, clean=False)
    for source in sources:
        here = await get_raw_memory(organization_id=str(org.id), memory_id=source["uuid"])
        edited = replace(here, raw_content=here.raw_content + " More.")
        await save_raw_memory(edited, expected_revision=here.revision, embedding_provider=None)

    await restored(waiting, clean=True)

    rows = await second.execute_query("SELECT deleted_at FROM raw_captures;")
    assert rows
    assert all(row["deleted_at"] for row in rows)
    runs = await second.execute_query("SELECT purged FROM memory_validation_executions;")
    assert [run["purged"] for run in runs] == [True]


@pytest.mark.parametrize("clean", [False, True])
async def test_what_was_made_from_a_suggestion_stays_out_with_it(
    cohort_runtime, servers, monkeypatch, clean
):
    """The other server went on from its suggestion. This one found nothing to suggest."""
    org, _, first, _ = cohort_runtime
    backups = []

    async def captured(runtime):
        rows = await capture(runtime)
        await servers(first)
        backups.append(await content_archive.export_content_archive_payload(str(org.id)))
        return rows

    monkeypatch.setattr(cohorts, "capture", captured)
    await cohorts.test_ordinary_cohort_correction_recheck_and_publication(
        cohort_runtime, monkeypatch
    )
    assert len(await suggestions(first)) == 2
    archive = await content_archive.export_content_archive_payload(str(org.id))

    second = await servers()
    await restored(backups[0], clean=clean)
    ask(monkeypatch, NOTHING_FOUND)
    await reflection.run_reflection_dream_cycle({}, str(org.id), candidate_limit=0)

    await restored(archive, clean=clean)

    assert await suggestions(second) == {}
    await the_next_backup_can_be_restored(str(org.id), servers, clean=clean)
