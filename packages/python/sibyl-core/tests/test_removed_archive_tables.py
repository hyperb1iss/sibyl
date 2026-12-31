"""What an upgrade does with the tables of the removed archive check."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.content_schema import (
    CONTENT_SCHEMA_CURRENT_VERSION,
    CONTENT_SCHEMA_NAME,
)
from sibyl_core.backends.surreal.schema import bootstrap_schema
from sibyl_core.backends.surreal.schema_version import (
    get_schema_version,
    schema_version_record_id,
)
from sibyl_core.services.graph_client import SurrealGraphClient

# The tables as 1.11.0 left them, with some of their fields, indexes and events. Nothing
# ever wrote to the last two.
STORED_BY_1_11 = """
DEFINE TABLE archive_import_runs SCHEMAFULL PERMISSIONS NONE;
DEFINE FIELD uuid ON archive_import_runs TYPE string;
DEFINE FIELD organization_id ON archive_import_runs TYPE string;
DEFINE FIELD checked_plan_json ON archive_import_runs TYPE string;
DEFINE INDEX archive_import_runs_uuid ON archive_import_runs FIELDS uuid UNIQUE;
DEFINE EVENT archive_import_run_bindings_immutable ON archive_import_runs
    WHEN $event = 'UPDATE' THEN { THROW 'Checked archive bindings are immutable'; };
DEFINE TABLE archive_import_artifacts SCHEMAFULL PERMISSIONS NONE;
DEFINE FIELD uuid ON archive_import_artifacts TYPE string;
DEFINE FIELD organization_id ON archive_import_artifacts TYPE string;
DEFINE FIELD staged_payload_json ON archive_import_artifacts TYPE string;
DEFINE INDEX archive_import_artifacts_uuid ON archive_import_artifacts FIELDS uuid UNIQUE;
DEFINE TABLE archive_phase_controls SCHEMAFULL PERMISSIONS NONE;
DEFINE FIELD run_id ON archive_phase_controls TYPE string;
DEFINE EVENT archive_phase_control_fence ON archive_phase_controls
    WHEN $event = 'DELETE' THEN { THROW 'Archive phase history cannot be deleted'; };
DEFINE TABLE archive_phase_receipts SCHEMAFULL PERMISSIONS NONE;
DEFINE FIELD run_id ON archive_phase_receipts TYPE string;
DEFINE EVENT archive_phase_receipt_immutable ON archive_phase_receipts
    WHEN $event IN ['UPDATE', 'DELETE'] THEN { THROW 'Archive phase receipt is immutable'; };
"""


@pytest.fixture
async def store() -> AsyncIterator[SurrealContentClient]:
    """A content store as 1.11.0 left it, with one memory in it."""
    client = SurrealContentClient(url="memory://")
    try:
        await bootstrap_content_schema(client)
        await client.execute_query(STORED_BY_1_11)
        await client.execute_query(
            "UPDATE type::record($record) SET version = 65;",
            record=schema_version_record_id(CONTENT_SCHEMA_NAME),
        )
        await client.execute_query(
            "CREATE raw_captures SET uuid = 'kept', organization_id = 'org',"
            " title = 'Kept', raw_content = 'Still here';"
        )
        yield client
    finally:
        await client.close()


async def _tables(client: SurrealContentClient) -> dict[str, str]:
    return (await client.execute_query("INFO FOR DB;"))["tables"]


async def _memories(client: SurrealContentClient) -> object:
    return await client.execute_query("SELECT * FROM raw_captures;")


@pytest.mark.parametrize("checked", [0, 3])
async def test_an_upgrade_drops_the_tables_with_every_row(
    store: SurrealContentClient, checked: int
) -> None:
    for number in range(checked):
        await store.execute_query(
            "BEGIN TRANSACTION;"
            "CREATE archive_import_artifacts SET uuid = $id, organization_id = 'org',"
            " staged_payload_json = $payload;"
            "CREATE archive_import_runs SET uuid = $id, organization_id = 'org',"
            " checked_plan_json = '{}';"
            "COMMIT TRANSACTION;",
            id=f"check-{number}",
            payload="a copy of an archive " * 1000,
        )
    before, memories = await _tables(store), await _memories(store)
    dropped = {table for table in before if table.startswith("archive_")}
    assert len(dropped) == 4

    for _start in range(2):
        await bootstrap_content_schema(store)
        after = await _tables(store)
        assert after == {table: text for table, text in before.items() if table not in dropped}
        assert await _memories(store) == memories
        assert (
            await get_schema_version(store.execute_query, name=CONTENT_SCHEMA_NAME)
            == CONTENT_SCHEMA_CURRENT_VERSION
        )


async def test_a_reset_leaves_none_of_the_tables(store: SurrealContentClient) -> None:
    """A reset removes the tables that Sibyl knows, and it no longer knows these."""
    await bootstrap_content_schema(store, reset=True)

    assert not [table for table in await _tables(store) if table.startswith("archive_")]


async def test_a_new_store_never_has_them() -> None:
    client = SurrealContentClient(url="memory://")
    try:
        await bootstrap_content_schema(client)
        assert not [table for table in await _tables(client) if table.startswith("archive_")]
    finally:
        await client.close()


async def test_sibyl_1_11_can_still_clear_a_new_graph() -> None:
    """After going back, 1.11.0 deletes an organization by naming both graph tables."""
    group = "8f0c5d5e-5f0b-4f53-9d3c-3c1a0d7f6b11"
    client = SurrealGraphClient(group_id=group, url="memory://")
    try:
        await bootstrap_schema(client)
        await client.execute_query(
            "CREATE entity SET uuid = 'one', name = 'One', entity_type = 'topic', group_id = $id;",
            id=group,
        )
        await client.execute_query(
            "BEGIN TRANSACTION;"
            "DELETE FROM entity WHERE group_id = $id;"
            "DELETE FROM archive_phase_controls WHERE group_id = $id;"
            "DELETE FROM archive_phase_receipts WHERE group_id = $id;"
            "COMMIT TRANSACTION;",
            id=group,
        )
        assert not await client.execute_query("SELECT * FROM entity;")
    finally:
        await client.close()
