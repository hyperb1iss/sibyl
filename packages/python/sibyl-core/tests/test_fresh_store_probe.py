"""A store with no recorded schema version is told apart by its tables, then its rows.

SurrealDB fails a read of a table nobody defined, so asking a fresh store
about each plane table logged one failed query per table.
"""

from __future__ import annotations

import re

import pytest

from sibyl_core.backends.surreal import SurrealAuthClient, SurrealContentClient
from sibyl_core.backends.surreal.auth_schema import AUTH_TABLES, _assert_auth_migrations_safe
from sibyl_core.backends.surreal.content_schema import (
    CONTENT_TABLES,
    _assert_content_migrations_safe,
)
from sibyl_core.backends.surreal.query_guard import guard_native_query_requests

PLANES = [
    pytest.param(SurrealAuthClient, _assert_auth_migrations_safe, AUTH_TABLES, id="auth"),
    pytest.param(
        SurrealContentClient, _assert_content_migrations_safe, CONTENT_TABLES, id="content"
    ),
]


@pytest.mark.parametrize(("client_type", "check", "tables"), PLANES)
async def test_a_fresh_store_lists_its_tables_once_and_reads_none(
    client_type, check, tables
) -> None:
    statements: list[str] = []

    async def record(query: str, _params: object) -> None:
        statements.append(query)

    client = client_type(url="memory://")
    try:
        with guard_native_query_requests(record):
            await check(client)
    finally:
        await client.close()

    undefined = re.compile(rf"\bFROM ({'|'.join(tables)})\b")
    assert [query for query in statements if undefined.search(query)] == []
    assert sum("INFO FOR DB" in query for query in statements) == 1


@pytest.mark.parametrize(
    ("client_type", "check", "seed", "refusal"),
    [
        pytest.param(
            SurrealAuthClient,
            _assert_auth_migrations_safe,
            "CREATE team_members SET role = 'emperor';",
            "emperor",
            id="auth",
        ),
        pytest.param(
            SurrealContentClient,
            _assert_content_migrations_safe,
            "INSERT INTO crawl_sources [{organization_id: 'o', url: 'u'},"
            " {organization_id: 'o', url: 'u'}];",
            "duplicate",
            id="content",
        ),
    ],
)
async def test_rows_without_a_recorded_version_are_still_checked(
    client_type, check, seed, refusal
) -> None:
    client = client_type(url="memory://")
    try:
        await client.execute_query(seed)
        with pytest.raises(RuntimeError, match=refusal):
            await check(client)
    finally:
        await client.close()
