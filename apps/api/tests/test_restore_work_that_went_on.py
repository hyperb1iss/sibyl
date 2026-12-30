"""Work goes on between a backup and its restore, on this server or on another.

A backup carries records of what the server did. Whichever side a record went
further on counts, whatever the server has is never taken back, and one record
can't keep the rest of the backup out.
"""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.ai.transport import TransportAttempt
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind, evidence_hash
from sibyl_core.services import source_archive_store
from sibyl_core.services.content_client import normalize_records
from sibyl_core.services.continuity import add_reason, settle_reason, track_subject
from sibyl_core.services.dream_checkpoints import canonical
from sibyl_core.services.source_archive_store import apply_source_restore
from tests.test_archive_source_revocation import (
    open_store as open_store,  # noqa: PLC0414
    url as url,  # noqa: PLC0414
)
from tests.test_restore_past_deleted_memories import (
    memory,
    records,
    store as store,  # noqa: PLC0414
    validated,
)

ONE = "{a: {stored: 'x', request: 'y'}}"
TWO = "{a: {stored: 'x', request: 'y'}, b: {stored: 'x', request: 'y'}}"
NO_ANSWER = "result_json = NONE, usage_json = NONE, error_type = NONE"
ANSWERED = "result_json = $answer, usage_json = $usage, error_type = NONE"

# How a record goes on: each state can only become a later one.
WAYS = {
    "a stage of the dream job": (
        "dream_source_checkpoints",
        [
            "prepared_json = NONE, candidate_fingerprints = {}, completion_json = NONE",
            "prepared_json = '[]', candidate_fingerprints = {}, completion_json = NONE",
            f"prepared_json = '[]', candidate_fingerprints = {ONE}, completion_json = NONE",
            f"prepared_json = '[]', candidate_fingerprints = {TWO}, completion_json = NONE",
            f"prepared_json = '[]', candidate_fingerprints = {TWO}, completion_json = '{{}}'",
        ],
    ),
    "how far the dream job got": (
        "dream_source_cursors",
        [f"source_id = '{at}', revision = {it}" for at, it in (("b", 1), ("a", 2), ("c", 10))],
    ),
    "a call to the model": (
        "memory_validation_attempts",
        ["outcome_json = NONE", "outcome_json = $outcome"],
    ),
    "a validation that worked": (
        "memory_validation_executions",
        [
            f"state = 'running', claim_id = 'one', recovery_key = NONE, {NO_ANSWER}",
            f"state = 'running', claim_id = 'one', recovery_key = NONE, {NO_ANSWER}",
            f"state = 'recorded', claim_id = 'one', recovery_key = NONE, {ANSWERED}",
            f"state = 'returned', claim_id = 'one', recovery_key = NONE, {ANSWERED}",
        ],
    ),
    "a validation that failed and was tried on another server": (
        "memory_validation_executions",
        [
            f"state = 'running', claim_id = 'one', error_detail = NONE, {NO_ANSWER}",
            "state = 'failed', claim_id = 'one', error_detail = 'busy', "
            "result_json = NONE, usage_json = $usage, error_type = 'TimeoutError'",
            f"state = 'recorded', claim_id = 'two', error_detail = NONE, {ANSWERED}",
            f"state = 'returned', claim_id = 'two', error_detail = NONE, {ANSWERED}",
        ],
    ),
    "an answer that came too late": (
        "memory_validation_executions",
        [
            f"state = 'recorded', claim_id = 'one', recovery_key = NONE, {ANSWERED}",
            f"state = 'fenced', claim_id = 'one', recovery_key = NONE, {ANSWERED}",
        ],
    ),
}


async def work(store, org: str) -> dict[str, str]:
    """One record of each kind, and what a state above refers to."""
    source = await memory(org, "owner", "Deploys need two approvals.")
    await validated(store, org, [source])
    row = next(iter((await records(store, "memory_validation_executions")).values()))
    state = normalize_records(await store.execute_query("SELECT * FROM source_states;"))[0]
    request = {
        "source": SourceIdentity(org, SourceKind.RAW_CAPTURE, source).key,
        "incarnation": state["incarnation"],
        "generation": state["generation"],
    }
    await store.execute_query(
        "CREATE dream_source_checkpoints CONTENT $record;",
        record={
            "uuid": evidence_hash(request),
            "organization_id": org,
            "source_id": source,
            "request_json": canonical(request),
            "extraction_json": "[]",
        },
    )
    await store.execute_query(
        "CREATE dream_source_cursors CONTENT $record;",
        record={"organization_id": org, "source_id": "a", "revision": 1},
    )
    return {
        "answer": row["result_json"],
        "usage": row["usage_json"],
        "outcome": TransportAttempt(status_code=200).model_dump_json(),
    }


@pytest.mark.parametrize("way", WAYS)
async def test_the_record_that_is_further_along_counts(store, way):
    table, states = WAYS[way]
    org = str(uuid4())
    told = await work(store, org)
    read = f"SELECT * OMIT id, promotion_write_witness FROM {table};"  # noqa: S608
    for archived, there in enumerate(states):
        await store.execute_query(f"UPDATE {table} SET {there};", **told)  # noqa: S608
        archive = await content_archive.export_content_archive_payload(org)
        in_the_backup = await store.execute_query(read)
        for stored, here in enumerate(states):
            await store.execute_query(f"UPDATE {table} SET {here};", **told)  # noqa: S608
            on_the_server = await store.execute_query(read)

            result = await content_archive.restore_content_archive_payload(archive)

            assert result.success, (archived, stored, result.errors)
            expected = in_the_backup if archived > stored else on_the_server
            assert await store.execute_query(read) == expected, (archived, stored)


async def test_a_validation_that_was_purged_on_one_side_stays_as_it_is_here(store):
    """Even if the other side is further along with it."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    await validated(store, org, [source])
    read = "SELECT * OMIT id, promotion_write_witness FROM memory_validation_executions;"
    row = next(iter((await records(store, "memory_validation_executions")).values()))
    answered = f"result_json = $answer, recovery_key = '{row['recovery_key']}', purged = false"
    purged = "result_json = NONE, recovery_key = NONE, purged = true"

    for elsewhere, here in ((answered, purged), (purged, answered)):
        sides = []
        for state, fields in (("recorded", here), ("returned", elsewhere)):
            await store.execute_query("DELETE memory_validation_executions;")
            await store.execute_query(
                "CREATE memory_validation_executions CONTENT $row;",
                row={name: value for name, value in row.items() if name != "id"},
            )
            await store.execute_query(
                f"UPDATE memory_validation_executions SET state = '{state}', {fields};",  # noqa: S608
                answer=row["result_json"],
            )
            sides.append(
                (
                    await store.execute_query(read),
                    await content_archive.export_content_archive_payload(org),
                )
            )
        (mine, own), (_, theirs) = sides
        await store.execute_query("DELETE memory_validation_executions;")
        for archive in (own, theirs):
            result = await content_archive.restore_content_archive_payload(archive)
            assert result.success, result.errors
            assert await store.execute_query(read) == mine


ANSWER = '{"suggestion":"Read the logs first"}'
SHA = hashlib.sha256(ANSWER.encode()).hexdigest()


@pytest.mark.parametrize(
    ("state", "here", "counts"),
    [
        ("returned", None, True),
        ("recorded", None, False),
        ("returned", {"state": "returned", "purged": False, "answer": SHA}, True),
        ("returned", {"state": "returned", "purged": False, "answer": "0" * 64}, False),
        ("returned", {"state": "returned", "purged": True, "answer": None}, False),
        ("returned", {"state": "recorded", "purged": False, "answer": SHA}, True),
    ],
    ids=["new", "new, not returned", "the same", "another", "purged here", "unfinished here"],
)
def test_a_suggestion_comes_with_the_answers_that_it_was_made_from(state, here, counts):
    """It can be made from the answer to a second question that builds on a first one."""

    def archived(identity: str, state: str, after: list[str]) -> dict[str, object]:
        request = {
            "execution_dependencies": [{"execution_id": it, "result_sha256": SHA} for it in after]
        }
        return {
            "uuid": identity,
            "organization_id": "org",
            "source_ids": ["memory"],
            "request_json": json.dumps(request),
            "state": state,
            "purged": False,
            "result_json": ANSWER,
        }

    first, second = "1" * 64, "2" * 64
    validations = {
        first: content_archive._validation(archived(first, state, []), here),
        second: content_archive._validation(archived(second, "returned", [first]), None),
    }
    suggestions = {"of the first": first, "of the second": second}

    counting, left_out = content_archive._what_counts(validations, suggestions, set())

    assert counting == (set(validations) if counts else set())
    assert left_out == (set() if counts else set(suggestions))


async def test_a_validation_of_a_memory_that_was_saved_again_has_no_answer(store, open_store):
    """The server has another text under the ID, and never had an answer about the old one."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    before = await content_archive.export_content_archive_payload(org)
    execution = await validated(store, org, [source])
    after = await content_archive.export_content_archive_payload(org)
    server = await open_store()
    result = await content_archive.restore_content_archive_payload(before)
    assert result.success, result.errors
    row = (await records(server, "raw_captures"))[source]
    row = {name: value for name, value in row.items() if name != "id"}
    await server.execute_query("DELETE raw_captures;")
    await server.execute_query(
        "CREATE raw_captures CONTENT $row;",
        row=row | {"raw_content": "Deploys need one.", "created_at": datetime.now(UTC)},
    )

    result = await content_archive.restore_content_archive_payload(after)

    assert result.success, result.errors
    assert (await records(server, "raw_captures"))[source]["raw_content"] == "Deploys need one."
    here = (await records(server, "memory_validation_executions"))[execution]
    assert here["purged"] is True
    assert here.get("result_json") is None


async def test_a_validation_of_another_memory_with_the_same_id_has_no_answer(store, open_store):
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    execution = await validated(store, org, [source])
    archive = await content_archive.export_content_archive_payload(org)
    row = (await records(store, "raw_captures"))[source]
    server = await open_store()
    row = {name: value for name, value in row.items() if name != "id"}
    await server.execute_query("CREATE raw_captures CONTENT $row;", row=row)

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    here = (await records(server, "memory_validation_executions"))[execution]
    assert here["purged"] is True


@pytest.mark.parametrize("table", ["memory_validation_executions", "dream_source_checkpoints"])
async def test_an_answer_about_a_memory_that_goes_during_the_restore_is_refused(
    store, open_store, monkeypatch, table
):
    org = str(uuid4())
    await work(store, org)
    archive = await content_archive.export_content_archive_payload(org)
    # Without the records of the other kind, which would be refused as well.
    if table == "dream_source_checkpoints":
        archive["tables"]["memory_validation_executions"] = []
        archive["tables"]["memory_validation_attempts"] = []
        archive["validation_receipts"]["executions"] = []
    else:
        archive["tables"]["dream_source_checkpoints"] = []
    server = await open_store()

    async def and_then_it_goes(execute_query, plan):
        await apply_source_restore(execute_query, plan)
        await execute_query("DELETE raw_captures;")

    monkeypatch.setattr(source_archive_store, "apply_source_restore", and_then_it_goes)

    result = await content_archive.restore_content_archive_payload(archive)

    assert not result.success
    assert "revoked" in json.dumps(result.errors)
    assert await records(server, table) == {}


async def subject_of(store) -> dict:
    rows = await store.execute_query("SELECT * OMIT id FROM continuity_subjects;")
    return normalize_records(rows)[0]


async def merged(archive: dict) -> None:
    result = await content_archive.restore_content_archive_payload(archive)
    assert result.success, result.errors


async def test_a_subject_with_its_own_changes_here_stays(store, open_store):
    """Its version is lower than the archive's, which says nothing about the changes."""
    org = str(uuid4())

    async def track(revision: str, expected: str | None = None, source: str = "1") -> None:
        url = f"https://ci.example.test/{source}"
        await track_subject(org, "project-1", "release", revision, url, expected)

    async def attend(reason: str, why: str = "why", by: str = "owner") -> None:
        await add_reason(org, "project-1", "release", "first", reason, why, "done", "ops", by)

    async def another_way_to_the_same_revision() -> None:
        await track("hotfix", "first", "2")
        await track("third", "hotfix", "3")

    await track("first")
    await attend("checks")
    shared = await content_archive.export_content_archive_payload(org)
    at_first = await subject_of(store)
    await attend("budget")
    await track("second", "first", "2")
    await track("third", "second", "3")
    elsewhere = await content_archive.export_content_archive_payload(org)
    later = await subject_of(store)

    server = await open_store()
    changes = {
        "another revision": lambda: track("hotfix", "first", "2"),
        "a revision before the same one": another_way_to_the_same_revision,
        "another source": lambda: track("first", None, "9"),
        "another reason": lambda: attend("security"),
        "a reason in other words": lambda: attend("budget", "too expensive", "somebody"),
        "a settled reason": lambda: settle_reason(
            org, "project-1", "release", "first", "checks", "https://ci.example.test/9", "owner"
        ),
    }
    for change in changes.values():
        await server.execute_query("DELETE continuity_subjects;")
        await merged(shared)
        assert await subject_of(server) == at_first
        await change()
        here = await subject_of(server)
        await merged(elsewhere)
        assert await subject_of(server) == here

    await server.execute_query("DELETE continuity_subjects;")
    for archive in (shared, elsewhere, shared):
        await merged(archive)
    assert await subject_of(server) == later


async def test_a_key_that_was_used_again_keeps_its_answer_here(store):
    """A request that is refused gives its key back, and the next one gets a new record."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    scope = {
        "organization_id": org,
        "principal_id": "owner",
        "idempotency_key": "key",
        "method": "POST",
        "path": "/fixture",
    }

    async def ask(uuid: str, body: str) -> None:
        await store.execute_query(
            "CREATE api_idempotency_records CONTENT $record;",
            record=scope
            | {
                "uuid": uuid,
                "request_hash": body,
                "response_status_code": 200,
                "response_body": {"said": body},
            },
        )

    await ask("first", "one")
    archive = await content_archive.export_content_archive_payload(org)
    await store.execute_query("DELETE api_idempotency_records; DELETE raw_captures;")
    await store.execute_query("DELETE source_states;")
    await ask("second", "two")

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    here = await records(store, "api_idempotency_records")
    assert {it: row["response_body"] for it, row in here.items()} == {"second": {"said": "two"}}
    assert source in await records(store, "raw_captures")


@pytest.mark.parametrize("found", ["before the first write", "during the restore"])
async def test_other_work_under_the_same_id_is_refused(store, monkeypatch, found):
    org = str(uuid4())
    await work(store, org)
    archive = await content_archive.export_content_archive_payload(org)
    await store.execute_query("UPDATE dream_source_checkpoints SET extraction_json = '[1]';")
    here = await records(store, "dream_source_checkpoints")
    if found == "during the restore":

        async def not_there_yet(*_args, **_kwargs):
            return None

        monkeypatch.setattr(content_archive, "_check_auxiliary_history", not_there_yet)

    result = await content_archive.restore_content_archive_payload(archive)

    assert not result.success
    assert "archive conflicts with retained operation history" in json.dumps(result.errors)
    assert await records(store, "dream_source_checkpoints") == here


async def test_a_call_to_the_model_belongs_to_the_owner_of_its_validation(store):
    org = str(uuid4())
    await work(store, org)
    archive = await content_archive.export_content_archive_payload(org)
    archive["tables"]["memory_validation_attempts"][0]["principal_id"] = "somebody"
    await store.execute_query("DELETE memory_validation_attempts;")

    result = await content_archive.restore_content_archive_payload(archive)

    assert not result.success
    assert "Validation attempt execution is absent" in json.dumps(result.errors)
    assert await records(store, "memory_validation_attempts") == {}
