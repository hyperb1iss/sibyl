"""A content restore finds each auxiliary row by a client parameter.

SurrealDB 4.0 plans a statement before it runs. A DELETE whose filter operand
is bound inside the batch, by a block LET or a FOR variable, scans the whole
table once per restored row, so each restore batch costs more than the one
before it: on 4.0.1, 200 deletes over 4,000 rows took 72.8 s that way and
0.65 s with the identity as a client parameter.
"""

import re
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.persistence import content_archive
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.in_clumps import IN_CLUMP
from tests.test_content_restore_unique_keys import _capture, _source_rows

_DELETE_FILTER = re.compile(r"\bDELETE\s+(?:FROM\s+)?([a-z_]+)\s+WHERE\b([^;]*)")
_IDENTITY_READ = re.compile(r"\$existing\s*=\s*SELECT\b[^;]*?\bFROM\s+([a-z_]+)\s+WHERE\b([^;]*)")
_OWNER_READ = re.compile(
    r"SELECT VALUE organization_id\s+FROM\s+([a-z_]+)\s+WHERE\s+[a-z_]+\s+(?:IN|=)\s+([^;()]*)"
)
_VARIABLE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
# Rows restored by deleting and recreating them, and rows kept as retained
# operation history, which are only read.
_REPLACED = {"crawl_sources", "crawled_documents", "document_chunks", "backups"}
_RETAINED = {"eval_attempts", "api_idempotency_records"}


@pytest.fixture
async def stores(monkeypatch):
    clients = [SurrealContentClient(url="memory://") for _ in range(2)]
    closes = [client.close for client in clients]
    try:
        for client in clients:
            await bootstrap_content_schema(client)
            monkeypatch.setattr(client, "close", AsyncMock())
        yield clients
    finally:
        for close in closes:
            await close()


def _record_row_batches(monkeypatch, client) -> list[tuple[str, dict]]:
    """Every request that carries archived auxiliary rows, with its parameters."""
    sent: list[tuple[str, dict]] = []
    execute = client.execute_query

    async def recording(query, **params):
        if any(name.startswith("archive_record_") for name in params):
            sent.append((query, params))
        return await execute(query, **params)

    monkeypatch.setattr(client, "execute_query", recording)
    return sent


async def test_restore_deletes_and_reads_rows_by_client_parameter(stores, monkeypatch):
    source, destination = stores
    org = str(uuid4())
    factories = _source_rows(org)
    await _capture(source, org, "capture-1")
    for table in sorted(_REPLACED | _RETAINED):
        await source.execute_query(f"CREATE {table} CONTENT $record;", record=factories[table]())
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: source)
    payload = await content_archive.export_content_archive_payload(org)
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: destination)
    sent = _record_row_batches(monkeypatch, destination)

    # Into an empty destination, then over the rows the first pass wrote, so
    # every delete finds a row to remove and every history read finds one.
    for _ in range(2):
        result = await content_archive.restore_content_archive_payload(payload)
        assert result.success, result.errors

    deletes = [
        (match.group(1), " ".join(match.group(2).split()), params)
        for query, params in sent
        for match in _DELETE_FILTER.finditer(query)
    ]
    reads = [
        (match.group(1), " ".join(match.group(2).split()), params)
        for query, params in sent
        for match in _IDENTITY_READ.finditer(query)
    ]
    assert {table for table, _, _ in deletes} == _REPLACED
    assert {table for table, _, _ in reads} == _REPLACED | _RETAINED
    for table, clause, params in deletes + reads:
        unknown = [name for name in _VARIABLE.findall(clause) if name not in params]
        assert not unknown, (
            f"{table} is filtered on ${unknown[0]}, not a client parameter: {clause}"
        )
    restored = await destination.execute_query("SELECT VALUE uuid FROM document_chunks;")
    assert len(restored) == 1


async def _archive_with_chunks(stores, monkeypatch, org: str, count: int) -> dict:
    """Point the archive code at the destination, with ``count`` chunks to restore there."""
    source, destination = stores
    factory = _source_rows(org)["document_chunks"]
    chunks = [{**factory(), "uuid": str(uuid4()), "chunk_index": n} for n in range(count)]
    for chunk in chunks:
        await source.execute_query("CREATE document_chunks CONTENT $record;", record=chunk)
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: source)
    payload = await content_archive.export_content_archive_payload(org)
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: destination)
    return payload


async def test_restore_reads_who_owns_a_row_by_client_parameter(stores, monkeypatch):
    org = str(uuid4())
    payload = await _archive_with_chunks(stores, monkeypatch, org, IN_CLUMP + 3)
    destination = stores[1]
    sent: list[tuple[str, dict]] = []
    execute = destination.execute_query

    async def recording(query, **params):
        sent.append((query, params))
        return await execute(query, **params)

    monkeypatch.setattr(destination, "execute_query", recording)

    result = await content_archive.restore_content_archive_payload(payload)

    assert result.success, result.errors
    reads = [
        (match.group(1), match.group(2).strip(), params)
        for query, params in sent
        for match in _OWNER_READ.finditer(query)
    ]
    for table, operand, params in reads:
        assert operand.removeprefix("$") in params, f"{table} is filtered on {operand}"
        assert len(params[operand.removeprefix("$")]) <= IN_CLUMP
    assert [table for table, _, _ in reads] == ["document_chunks"] * 2


async def test_restore_refuses_a_row_another_organization_holds(stores, monkeypatch):
    org = str(uuid4())
    payload = await _archive_with_chunks(stores, monkeypatch, org, IN_CLUMP + 3)
    destination = stores[1]
    # The last row of the archive, so its owner is read with the last clump.
    held = payload["tables"]["document_chunks"][-1]
    foreign = {**_source_rows(str(uuid4()))["document_chunks"](), "uuid": held["uuid"]}
    await destination.execute_query("CREATE document_chunks CONTENT $record;", record=foreign)

    result = await content_archive.restore_content_archive_payload(payload)

    assert not result.success
    assert any("belongs to another organization" in error for error in result.errors)
    assert await destination.execute_query("SELECT VALUE uuid FROM document_chunks;") == [
        held["uuid"]
    ]
