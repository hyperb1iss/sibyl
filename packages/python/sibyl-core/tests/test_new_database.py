"""A new database gets its whole schema in few transactions, and it is the same schema."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal import (
    SurrealAuthClient,
    SurrealContentClient,
    auth_schema,
    content_schema,
    new_database,
    schema,
)
from sibyl_core.backends.surreal.schema_ownership import SchemaOwnership
from sibyl_core.backends.surreal.schema_version import (
    IndexBuildFailedError,
    SchemaMigration,
    get_schema_version,
)
from sibyl_core.services.graph_client import SurrealGraphClient

ORGANIZATION = "5f0c1f7e-3a55-4c0e-9d43-0a4c1f2f8a11"

type Bootstrap = Callable[[Any], Awaitable[None]]

DATABASES = {
    "auth": (lambda url: SurrealAuthClient(url=url), auth_schema, "bootstrap_auth_schema"),
    "content": (
        lambda url: SurrealContentClient(url=url),
        content_schema,
        "bootstrap_content_schema",
    ),
    "graph": (
        lambda url: SurrealGraphClient(group_id=ORGANIZATION, url=url),
        schema,
        "bootstrap_schema",
    ),
}
# What differs between two databases of one version.
_OWN = {"created_at", "updated_at", "index_engine", "instance_id", "taken_at"}


async def _everything(client: Any) -> dict[str, object]:
    """The definitions of a database, the states of its indexes, and its rows."""
    info = await client.execute_query("INFO FOR DB;")
    info["tables"].pop("schema_lease", None)
    out: dict[str, object] = {"database": info}
    for table in info["tables"]:
        out[table] = about = await client.execute_query(f"INFO FOR TABLE {table};")
        for index in about["indexes"]:
            state = await client.execute_query(f"INFO FOR INDEX {index} ON {table};")
            out[f"{table} {index}"] = state["building"]["status"]
        rows = await client.execute_query(f"SELECT * FROM {table};")
        out[f"{table} rows"] = [_without_own(row) for row in rows]
    return out


def _without_own(value: object) -> object:
    if isinstance(value, dict):
        return {key: _without_own(item) for key, item in value.items() if key not in _OWN}
    return value


async def _one_after_the_other(module: Any, bootstrap: Bootstrap, client: Any) -> dict[str, object]:
    with pytest.MonkeyPatch.context() as patch:
        # The answer for a server from the 3.x line.
        patch.setattr(module, "settle_database_indexes", AsyncMock(return_value=None))
        await bootstrap(client)
    return await _everything(client)


@pytest.mark.parametrize("database", DATABASES)
async def test_the_schema_is_the_one_that_the_migrations_make(database: str) -> None:
    connect, module, name = DATABASES[database]
    bootstrap: Bootstrap = getattr(module, name)
    new, other = connect("memory://"), connect("memory://")
    try:
        expected = await _one_after_the_other(module, bootstrap, other)
        await bootstrap(new)
        made = await _everything(new)
        assert made == expected
        # The next start finds nothing to do.
        await bootstrap(new)
        assert await _everything(new) == made
    finally:
        await asyncio.gather(new.close(), other.close())


class Stopped(Exception):
    """Somebody ended the process."""


@pytest.mark.parametrize("after", [1, 2, 5])
async def test_a_setup_that_was_interrupted_ends_in_the_same_schema(after: int) -> None:
    connect, module, _name = DATABASES["graph"]
    client, other = connect("memory://"), connect("memory://")
    mutate, left = SchemaOwnership.mutate, after

    async def stops(self: SchemaOwnership, body: str, /, **params: object) -> None:
        nonlocal left
        await mutate(self, body, **params)
        # The first one is about the level of the database.
        left -= "DEFINE" in body
        if not left:
            raise Stopped

    try:
        with pytest.MonkeyPatch.context() as patch, pytest.raises(Stopped):
            patch.setattr(SchemaOwnership, "mutate", stops)
            await module.bootstrap_schema(client)

        await module.bootstrap_schema(client)

        expected = await _one_after_the_other(module, module.bootstrap_schema, other)
        assert await _everything(client) == expected
    finally:
        await asyncio.gather(client.close(), other.close())


@pytest.mark.parametrize("database", ["auth", "content"])
async def test_only_one_of_two_processes_sets_the_database_up(tmp_path, database: str) -> None:
    connect, module, name = DATABASES[database]
    clients = [connect(f"surrealkv://{tmp_path}/store") for _ in range(2)]
    set_up = AsyncMock(wraps=new_database.set_up_new_database)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(module, "set_up_new_database", set_up)
            await asyncio.gather(*(getattr(module, name)(client) for client in clients))
        set_up.assert_awaited_once()
        assert await get_schema_version(clients[0].execute_query, name=database) > 0
    finally:
        await asyncio.gather(*(client.close() for client in clients))


async def test_an_index_is_built_once_in_the_form_that_stays() -> None:
    """The migrations of a year define some indexes several times."""
    client = SurrealGraphClient(group_id=ORGANIZATION, url="memory://")
    sent: list[str] = []
    execute = client.execute_query

    async def listen(statement: str, /, **params: object) -> object:
        sent.append(statement)
        return await execute(statement, **params)

    async def action(read: Callable[[str], Awaitable[Any]]) -> None:
        # It can rely on every index that was defined before it.
        about = await read("INFO FOR TABLE t;")
        assert list(about["indexes"]) == ["anew", "first", "kept"]
        assert "FIELDS b" in about["indexes"]["anew"]
        assert "FIELDS a" in about["indexes"]["first"]
        assert (await read("INFO FOR INDEX kept ON t;"))["building"]["status"] == "ready"

    try:
        async with schema.hold_schema_ownership(client) as ownership:
            ownership.execute = listen
            await new_database.set_up_new_database(
                ownership,
                (
                    SchemaMigration(
                        1,
                        "first",
                        (
                            "DEFINE TABLE t SCHEMAFULL;",
                            "DEFINE FIELD a ON t TYPE int;",
                            "DEFINE FIELD b ON t TYPE int;",
                            "DEFINE INDEX kept ON t FIELDS a, b UNIQUE;",
                            "DEFINE INDEX anew ON t FIELDS a;",
                            "DEFINE INDEX first ON t FIELDS a;",
                            "DEFINE INDEX gone ON t FIELDS a;",
                            "DEFINE TABLE left SCHEMAFULL;",
                            "DEFINE INDEX of_left ON left FIELDS a;",
                        ),
                    ),
                    SchemaMigration(
                        2,
                        "second",
                        (
                            "REBUILD INDEX IF EXISTS kept ON TABLE t;",
                            "DEFINE INDEX OVERWRITE anew ON t FIELDS b;",
                            "DEFINE INDEX IF NOT EXISTS first ON t FIELDS b;",
                            "REMOVE INDEX IF EXISTS gone ON TABLE t;",
                            "REMOVE TABLE left;",
                        ),
                        action,
                    ),
                    SchemaMigration(3, "third", ("DEFINE INDEX later ON t FIELDS b;",)),
                ),
                name="test",
            )
        assert await get_schema_version(execute, name="test") == 3
    finally:
        await client.close()

    defines = [statement for statement in sent if "DEFINE INDEX" in statement]
    assert len(defines) == 2
    assert [text.count("DEFINE INDEX") for text in defines] == [4, 1]
    assert all(text.count("CONCURRENTLY") == text.count("DEFINE INDEX") for text in defines)
    assert "REBUILD" not in "".join(sent)


async def test_migrations_run_in_the_order_of_their_versions() -> None:
    client = SurrealGraphClient(group_id=ORGANIZATION, url="memory://")
    later = SchemaMigration(2, "later", ("DEFINE FIELD OVERWRITE a ON t TYPE string;",))
    sooner = SchemaMigration(1, "sooner", ("DEFINE TABLE t;", "DEFINE FIELD a ON t TYPE int;"))
    try:
        async with schema.hold_schema_ownership(client) as ownership:
            await new_database.set_up_new_database(ownership, (later, sooner), name="test")

        about = await client.execute_query("INFO FOR TABLE t;")
        assert "TYPE string" in about["fields"]["a"]
        assert await get_schema_version(client.execute_query, name="test") == 2
    finally:
        await client.close()


@pytest.mark.parametrize(("state", "seconds"), [("error", 300), ("indexing", 0)])
async def test_a_setup_ends_when_an_index_is_not_built(
    monkeypatch: pytest.MonkeyPatch, state: str, seconds: int
) -> None:
    """Otherwise it would write down the version, and nobody would build that index again."""
    monkeypatch.setattr(new_database, "_SECONDS_FOR_INDEXES", seconds)
    read = AsyncMock(return_value=["ready", state])

    async with asyncio.timeout(10):
        with pytest.raises(IndexBuildFailedError, match=f"'two'.*{state}"):
            await new_database._wait_until_built(read, [("t", "one"), ("t", "two")])
