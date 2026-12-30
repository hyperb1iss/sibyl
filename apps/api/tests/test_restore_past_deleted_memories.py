"""A backup can be restored after one of its memories was deleted.

The dream job records what it did with a memory, and a backup carries those
records. Once the memory is gone they come back without what they say, and must
not keep the rest of the backup from coming back.
"""

import base64
import hashlib
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from sibyl.persistence import content_archive
from sibyl.persistence.surreal import content as content_store
from sibyl_core.config import settings
from sibyl_core.services import source_archive_store, validation_receipts
from sibyl_core.services.content_client import normalize_records
from sibyl_core.services.surreal_content import remember_raw_memory
from sibyl_core.services.validation_execution import ValidationExecution
from sibyl_core.tasks.procedure_review import review_digest
from tests.test_archive_source_revocation import (
    open_store as open_store,  # noqa: PLC0414
    url as url,  # noqa: PLC0414
)
from tests.test_validation_receipt_archive import completed_result


@pytest.fixture
async def store(open_store, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "validation_receipt_dir", str(tmp_path / "receipts"))
    monkeypatch.setattr(content_store, "surreal_content_client", content_session)
    return await open_store()


def content_session():
    from sibyl_core.services import content_client

    return content_client.surreal_content_client()


async def memory(org: str, owner: str, words: str) -> str:
    saved = await remember_raw_memory(
        organization_id=org,
        principal_id=owner,
        source_id=words,
        raw_content=words,
        embedding_provider=None,
    )
    return saved.id


async def validated(store, org: str, sources: list[str], *, after: str | None = None) -> str:
    """An execution that read these memories and got its answer, maybe going on from another."""
    states = normalize_records(
        await store.execute_query(
            "SELECT source_id, incarnation, generation FROM source_states "
            "WHERE organization_id = $org AND source_id IN $sources ORDER BY source_id;",
            org=org,
            sources=sources,
        )
    )
    request = {
        "org": org,
        "principal": "owner",
        "parent": sources[0],
        "source_bindings": states,
        "policy": "{}",
    }
    if after:
        answer = (await records(store, "memory_validation_executions"))[after]["result_json"]
        request["execution_dependencies"] = [
            {"execution_id": after, "result_sha256": hashlib.sha256(answer.encode()).hexdigest()}
        ]
    execution = ValidationExecution(review_digest(request), org, "owner")
    await execution.begin(
        parent_id=sources[0], source_ids=sorted(sources), policy="{}", request=request
    )
    await execution.before_dispatch()
    await execution.record_result(completed_result())
    await store.execute_query(
        "UPDATE memory_validation_executions SET state = 'returned' WHERE uuid = $it;",
        it=execution.id,
    )
    return execution.id


async def records(store, table: str) -> dict[str, dict]:
    rows = await store.execute_query(f"SELECT * FROM {table};")  # noqa: S608
    return {row["uuid"]: row for row in normalize_records(rows)}


async def purged(store) -> dict[str, bool]:
    """Every execution on the server, and whether it's purged. Then it has no answer."""
    here = await records(store, "memory_validation_executions")
    for row in here.values():
        assert (row.get("result_json") is None) == row["purged"]
        assert not (row["purged"] and row.get("recovery_key"))
    return {it: row["purged"] for it, row in here.items()}


async def the_account_goes(owner: str) -> None:
    """What happens to a private memory once its account is deleted, and then its 30 days."""
    now = datetime.now(UTC)
    assert await content_store.soft_delete_private_raw_captures_for_user(
        user_id=owner, purge_after=now
    )
    assert await content_store.purge_due_deleted_raw_captures()


@pytest.mark.parametrize("clean", [False, True])
async def test_a_backup_comes_back_without_what_it_says_about_a_deleted_memory(store, clean):
    org = str(uuid4())
    leaves = await memory(org, "leaver", "Ship on Fridays.")
    stays = await memory(org, "owner", "Deploys need two approvals.")
    both = await validated(store, org, [stays, leaves])
    follows = await validated(store, org, [stays], after=both)
    alone = await validated(store, org, [stays])
    archive = await content_archive.export_content_archive_payload(org)
    await the_account_goes("leaver")
    await store.execute_query("UPDATE raw_captures SET title = 'edited';")

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    assert set(await records(store, "raw_captures")) == {stays}
    assert await purged(store) == {both: True, follows: True, alone: False}


@pytest.mark.parametrize("clean", [False, True])
async def test_a_backup_made_while_a_deleted_memory_waits_comes_back(store, open_store, clean):
    """The account is deleted, its memories go in 30 days, and the backup is from between."""
    org = str(uuid4())
    leaves = await memory(org, "leaver", "Ship on Fridays.")
    stays = await memory(org, "owner", "Deploys need two approvals.")
    both = await validated(store, org, [stays, leaves])
    follows = await validated(store, org, [stays], after=both)
    alone = await validated(store, org, [stays])
    kept = (await records(store, "memory_validation_executions"))[both]
    validation_receipts.retain(
        kept["request_json"], kept["recovery_key"], json.loads(kept["result_json"])
    )
    assert await content_store.soft_delete_private_raw_captures_for_user(
        user_id="leaver", purge_after=datetime.now(UTC)
    )
    archive = await content_archive.export_content_archive_payload(org)
    assert {both, follows, alone} == {
        row["uuid"] for row in archive["tables"]["memory_validation_executions"]
    }
    validation_receipts.discard(kept["request_json"])
    server = await open_store()

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    assert validation_receipts.capture(kept["request_json"]) is None
    found = await records(server, "raw_captures")
    assert set(found) == {stays, leaves}
    assert found[leaves]["deleted_at"] is not None
    assert await purged(server) == {both: True, follows: True, alone: False}
    assert len(await records(server, "memory_validation_attempts")) == 3


async def test_an_execution_that_goes_on_from_another_answer_has_none(store, open_store):
    """Two servers can go on from one backup, and each asks the model by itself."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    first = await validated(store, org, [source])
    follows = await validated(store, org, [source], after=first)
    archive = await content_archive.export_content_archive_payload(org)
    await store.execute_query("DELETE memory_validation_executions WHERE uuid = $it;", it=follows)
    other = await records(store, "memory_validation_executions")
    await store.execute_query(
        "UPDATE memory_validation_executions SET result_json = string::replace("
        "result_json, 'no_findings', 'no_findings '), usage_json = usage_json;"
    )
    here = await records(store, "memory_validation_executions")
    assert here[first]["result_json"] != other[first]["result_json"]
    assert follows not in here

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    assert await purged(store) == {first: False, follows: True}
    assert (await records(store, "memory_validation_executions"))[first] == here[first]


async def test_an_execution_keeps_its_answer_if_it_goes_on_from_one_that_the_backup_finishes(
    store,
):
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    first = await validated(store, org, [source])
    follows = await validated(store, org, [source], after=first)
    archive = await content_archive.export_content_archive_payload(org)
    await store.execute_query("DELETE memory_validation_executions WHERE uuid = $it;", it=follows)
    await store.execute_query(
        "UPDATE memory_validation_executions "
        "SET state = 'running', result_json = NONE, usage_json = NONE;"
    )

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    assert await purged(store) == {first: False, follows: False}


async def test_what_was_left_undone_in_a_restored_backup_is_finished_by_a_newer_one(
    store, open_store
):
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    request = {
        "org": org,
        "principal": "owner",
        "parent": source,
        "source_bindings": [
            {key: state[key] for key in ("source_id", "incarnation", "generation")}
            for state in normalize_records(
                await store.execute_query("SELECT * FROM source_states;")
            )
        ],
        "policy": "{}",
    }
    execution = ValidationExecution(review_digest(request), org, "owner")
    await execution.begin(parent_id=source, source_ids=[source], policy="{}", request=request)
    older = await content_archive.export_content_archive_payload(org)
    await execution.before_dispatch()
    await execution.record_failure(TimeoutError())
    newer = await content_archive.export_content_archive_payload(org)
    server = await open_store()

    for archive, state in ((older, "running"), (newer, "failed"), (older, "failed")):
        result = await content_archive.restore_content_archive_payload(archive)
        assert result.success, result.errors
        here = await records(server, "memory_validation_executions")
        assert here[execution.id]["state"] == state


async def test_a_receipt_stays_out_if_the_server_ran_the_same_validation(store, open_store):
    """A backup of an earlier version, which also has receipts of what is in the record."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    before = await content_archive.export_content_archive_payload(org)
    execution = await validated(store, org, [source])
    row = (await records(store, "memory_validation_executions"))[execution]
    # The server stopped between the two places that an answer is kept in.
    validation_receipts.retain(
        row["request_json"], row["recovery_key"], json.loads(row["result_json"])
    )
    receipt = validation_receipts.capture(row["request_json"])
    archive = await content_archive.export_content_archive_payload(org)
    [entry] = archive["validation_receipts"]["executions"]
    assert entry["status"] == "database"
    entry |= {
        "status": "journal",
        "ciphertext": base64.b64encode(receipt).decode(),
        "sha256": hashlib.sha256(receipt).hexdigest(),
    }
    validation_receipts.discard(row["request_json"])

    server = await open_store()
    assert (await content_archive.restore_content_archive_payload(before)).success
    assert await validated(server, org, [source]) == execution
    here = await records(server, "memory_validation_executions")
    assert here[execution]["recovery_key"] != row["recovery_key"]

    result = await content_archive.restore_content_archive_payload(archive)

    assert result.success, result.errors
    assert await records(server, "memory_validation_executions") == here
    assert validation_receipts.capture(row["request_json"]) is None
    later = await content_archive.export_content_archive_payload(org)
    assert (await content_archive.restore_content_archive_payload(later)).success


@pytest.mark.parametrize("answered", [True, False])
async def test_a_receipt_of_a_run_that_a_restore_overtook_stays_out_of_a_backup(store, answered):
    """The restore brought the answer while the server was still waiting for its own."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    execution = await validated(store, org, [source])
    row = (await records(store, "memory_validation_executions"))[execution]
    validation_receipts.discard(row["request_json"])
    validation_receipts.retain(
        row["request_json"], Fernet.generate_key().decode(), json.loads(row["result_json"])
    )
    if not answered:
        # Then the receipt may be all that is left of the answer.
        await store.execute_query(
            "UPDATE memory_validation_executions "
            "SET state = 'running', result_json = NONE, usage_json = NONE;"
        )
        with pytest.raises(ValueError, match="authentication failed"):
            await content_archive.export_content_archive_payload(org)
        return

    archive = await content_archive.export_content_archive_payload(org)

    entries = archive["validation_receipts"]["executions"]
    assert [entry["status"] for entry in entries] == ["database"]
    assert (await content_archive.restore_content_archive_payload(archive)).success


async def stopped_before_its_record(server, execution: str) -> dict:
    """The server stopped with its answer in the receipt only. The record as it is then."""
    here = (await records(server, "memory_validation_executions"))[execution]
    answer = json.loads(here["result_json"])
    answer["usage"] |= {"input_tokens": 30, "total_tokens": 37}
    validation_receipts.retain(here["request_json"], here["recovery_key"], answer)
    await server.execute_query(
        "UPDATE memory_validation_executions "
        "SET state = 'running', result_json = NONE, usage_json = NONE;"
    )
    return here


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("key", ["another key", "the same key", "the record is gone"])
async def test_a_receipt_goes_with_the_record_that_it_belongs_to(store, open_store, clean, key):
    """The backup has the answer of another run."""
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    before = await content_archive.export_content_archive_payload(org)
    execution = await validated(store, org, [source])
    archive = await content_archive.export_content_archive_payload(org)
    archived = (await records(store, "memory_validation_executions"))[execution]

    server = await open_store()
    assert (await content_archive.restore_content_archive_payload(before)).success
    assert await validated(server, org, [source]) == execution
    if key == "the same key":
        await server.execute_query(
            "UPDATE memory_validation_executions SET recovery_key = $key;",
            key=archived["recovery_key"],
        )
    here = await stopped_before_its_record(server, execution)
    if key == "the record is gone":
        await server.execute_query("DELETE memory_validation_executions;")

    result = await content_archive.restore_content_archive_payload(archive, clean=clean)

    assert result.success, result.errors
    after = (await records(server, "memory_validation_executions"))[execution]
    fields = ("state", "result_json", "recovery_key")
    assert [after[it] for it in fields] == [archived[it] for it in fields]
    assert validation_receipts.capture(here["request_json"]) is None
    later = await content_archive.export_content_archive_payload(org)
    assert (await content_archive.restore_content_archive_payload(later)).success


def stops_after_the_records():
    """The clean-up of receipts, for a server that stops before the second one."""
    first = content_archive._drop_unused_receipts
    steps = iter([first, AsyncMock(side_effect=OSError("the server stopped"))])

    async def clean_up(*args):
        await next(steps)(*args)

    return clean_up


@pytest.mark.parametrize("stopped", ["before the records", "after the records"])
async def test_a_restore_that_stops_keeps_the_answer_until_its_record_is_there(
    store, open_store, monkeypatch, stopped
):
    org = str(uuid4())
    source = await memory(org, "owner", "Deploys need two approvals.")
    before = await content_archive.export_content_archive_payload(org)
    execution = await validated(store, org, [source])
    archive = await content_archive.export_content_archive_payload(org)
    server = await open_store()
    assert (await content_archive.restore_content_archive_payload(before)).success
    assert await validated(server, org, [source]) == execution
    here = await stopped_before_its_record(server, execution)

    with monkeypatch.context() as patched:
        if stopped == "before the records":
            stops = AsyncMock(side_effect=OSError("the server stopped"))
            patched.setattr(source_archive_store, "apply_source_restore", stops)
        else:
            patched.setattr(content_archive, "_drop_unused_receipts", stops_after_the_records())
        result = await content_archive.restore_content_archive_payload(archive)

    assert not result.success
    assert validation_receipts.read(here["request_json"], here["recovery_key"])
    result = await content_archive.restore_content_archive_payload(archive)
    assert result.success, result.errors
    assert validation_receipts.capture(here["request_json"]) is None
    later = await content_archive.export_content_archive_payload(org)
    assert (await content_archive.restore_content_archive_payload(later)).success
