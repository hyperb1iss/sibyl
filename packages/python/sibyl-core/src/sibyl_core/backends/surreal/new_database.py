"""Set up a database that has nothing in it yet, in few transactions.

The engine writes every commit through to the disk, and an index that is defined on its own
takes several commits. A new organization has hundreds of definitions, so one after the
other they take seconds. Here they go in together, and the indexes are built side by side.

Only for an engine from 4.0 on. A server from the 3.x line, and a database that has something
in it, get their migrations one after the other.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Iterable, Sequence
from contextlib import asynccontextmanager
from time import monotonic

from sibyl_core.backends.surreal.index_engine import (
    INDEX_ENGINE,
    LeaseableClient,
    index_readiness_step,
    settle_database_indexes,
)
from sibyl_core.backends.surreal.schema_helpers import split_statements
from sibyl_core.backends.surreal.schema_invariants import _DEFINE_INDEX_RE, _REMOVE_INDEX_RE
from sibyl_core.backends.surreal.schema_ownership import SchemaOwnership
from sibyl_core.backends.surreal.schema_version import (
    SCHEMA_VERSION_DEFINITIONS,
    IndexBuildFailedError,
    SchemaMigration,
    SurrealExecute,
    _with_concurrently,
    record_schema_version,
)

_REMOVE_TABLE = re.compile(r"\s*REMOVE\s+TABLE\s+(?:IF\s+EXISTS\s+)?(\w+)", re.IGNORECASE)
_REBUILD_INDEX = re.compile(
    r"\s*REBUILD\s+INDEX\s+(?:IF\s+EXISTS\s+)?(\w+)\s+ON\s+(?:TABLE\s+)?(\w+)", re.IGNORECASE
)
_SECONDS_FOR_INDEXES = 300


@asynccontextmanager
async def lease_on_new_database(
    client: LeaseableClient, *, name: str, index_engine: int | None, reset: bool
) -> AsyncGenerator[SchemaOwnership | None]:
    """The lease under which to set the database up, or None when it isn't new.

    `index_engine` is what `settle_database_indexes` said. Another process can have set the
    database up since, so this asks again under the lease.
    """
    if index_engine is None:
        yield None
        return
    from sibyl_core.backends.surreal.schema import hold_schema_ownership

    async with hold_schema_ownership(client) as ownership:
        if not reset:
            async with index_readiness_step(name):
                info = await ownership.read("INFO FOR DB;")
                index_engine = await settle_database_indexes(
                    client, name=name, info=info, ownership=ownership
                )
        yield None if index_engine is None else ownership


async def set_up_new_database(
    ownership: SchemaOwnership,
    migrations: Sequence[SchemaMigration],
    *,
    name: str,
) -> None:
    """Bring a new database to the last of the migrations.

    What comes before a migration's action goes in at once, because the action can read it.
    The version is written down after that. So a setup that somebody interrupts leaves no
    version, and the next one doesn't trust what is there.
    """
    statements = split_statements(SCHEMA_VERSION_DEFINITIONS)
    in_order = sorted(migrations, key=lambda migration: migration.version)
    for number, migration in enumerate(in_order, start=1):
        statements.extend(migration.statements)
        if migration.action is None and number < len(in_order):
            continue
        await _define(ownership, statements)
        statements = []
        if migration.action is not None:
            await migration.action(ownership.read)
        await record_schema_version(
            ownership.mutate,
            version=migration.version,
            migrations=in_order[:number],
            name=name,
            index_engine=INDEX_ENGINE,
        )


async def _define(ownership: SchemaOwnership, statements: Iterable[str]) -> None:
    others, indexes = _apart(statements)
    if others:
        await ownership.mutate(_joined(others))
    if indexes:
        await ownership.mutate(_joined(map(_with_concurrently, indexes.values())))
        await _wait_until_built(ownership.read, list(indexes))


def _apart(statements: Iterable[str]) -> tuple[list[str], dict[tuple[str, str], str]]:
    """The statements without those that define an index, and the definitions that stay.

    Later statements can define an index anew, or remove it or its table. Every index that is
    in the end there gets built once.
    """
    others: list[str] = []
    indexes: dict[tuple[str, str], str] = {}
    for statement in statements:
        if defined := _DEFINE_INDEX_RE.match(statement):
            index = (defined["table"], defined["name"])
            if index not in indexes or "IF NOT EXISTS" not in statement.upper():
                indexes[index] = statement
            continue
        if rebuilt := _REBUILD_INDEX.match(statement):
            if (rebuilt[2], rebuilt[1]) in indexes:
                continue
        elif removed := _REMOVE_INDEX_RE.match(statement):
            indexes.pop((removed["table"], removed["name"]), None)
        elif table := _REMOVE_TABLE.match(statement):
            indexes = {index: text for index, text in indexes.items() if index[0] != table[1]}
        others.append(statement)
    return others, indexes


def _joined(statements: Iterable[str]) -> str:
    return "\n".join(statement.rstrip().rstrip(";") + ";" for statement in statements)


async def _wait_until_built(read: SurrealExecute, indexes: Sequence[tuple[str, str]]) -> None:
    ask = ", ".join(
        f"(INFO FOR INDEX {name} ON {table}).building.status" for table, name in indexes
    )
    deadline = monotonic() + _SECONDS_FOR_INDEXES
    pause = 0.005
    while True:
        states = await read(f"RETURN [{ask}];")
        if not isinstance(states, list):
            raise TypeError("the states of new indexes are not a list")
        left = {
            index: state for index, state in zip(indexes, states, strict=True) if state != "ready"
        }
        if not left:
            return
        if "error" in left.values() or monotonic() > deadline:
            raise IndexBuildFailedError(f"indexes of a new database were not built: {left}")
        await asyncio.sleep(pause)
        pause = min(pause * 2, 0.5)


__all__ = ["lease_on_new_database", "set_up_new_database"]
