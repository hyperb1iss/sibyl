"""What tests need from their stores to hold with every SurrealDB engine Sibyl runs on.

Reading a table that nobody defined is an error on a server and in the newer
embedded engine, and nothing in the older one. A running server has every table,
because it defines them when it starts. So the clients that the process keeps
for itself, which a test only reaches through the code it tests, find their
tables here too. The tables take any row and have no indexes: a test about the
schema makes its own client and prepares it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from types import ModuleType
from typing import TYPE_CHECKING, Any

from sibyl_core.backends.surreal.auth_schema import AUTH_TABLES
from sibyl_core.backends.surreal.content_schema import CONTENT_TABLES
from sibyl_core.backends.surreal.schema import GRAPH_EDGES, GRAPH_TABLES

if TYPE_CHECKING:
    import pytest

    from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
    from sibyl_core.services.graph_client import SurrealGraphClient

_SOURCE_TABLES = ("memory_derivations", "source_states")


async def ask(connection: Any, query: str, params: dict[str, Any] | None = None) -> Any:
    """What the first statement of `query` answers on a connection of the SDK.

    The SDK's own `query` gives that answer or a list of all of them, by version.
    """
    reply = await connection.query_raw(query, params or {})
    if "error" in reply:
        raise RuntimeError(reply["error"])
    for answer in reply["result"]:
        if answer["status"] == "ERR":
            raise RuntimeError(answer["result"])
    return reply["result"][0]["result"]


def index_reads(plan: Any) -> list[str | None]:
    """The index behind every read of a table that EXPLAIN names, None for a read of all its rows.

    A plan is a list of steps or one tree of operators, by engine version.
    """
    reads: list[str | None] = []
    pending = [plan] if isinstance(plan, dict) else list(plan)
    while pending:
        node = pending.pop(0)
        pending.extend(node.get("children", []))
        if node.get("operation") == "Iterate Index":
            reads.append(node["detail"]["plan"]["index"])
        elif "index" in node.get("attributes", {}):
            reads.append(node["attributes"]["index"])
        elif node.get("operation") == "Iterate Table" or node.get("operator") == "TableScan":
            reads.append(None)
    return reads


def content_client_with_tables(monkeypatch: pytest.MonkeyPatch, module: ModuleType) -> None:
    """Have the content client that `module` builds find its tables in memory."""
    _with_tables(
        monkeypatch, module, "build_surreal_content_client", (*CONTENT_TABLES, *_SOURCE_TABLES)
    )


def auth_client_with_tables(monkeypatch: pytest.MonkeyPatch, module: ModuleType) -> None:
    """Have the auth client that `module` builds find its tables in memory."""
    _with_tables(monkeypatch, module, "build_surreal_auth_client", AUTH_TABLES)


def graph_stores_with_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have a graph store in memory find its tables when its organization counts as prepared.

    The process prepares an organization once, but each client in memory has a
    store of its own, so only the first one would get them.
    """
    from sibyl_core.services import graph_client

    init = graph_client.SurrealGraphClient.__init__

    def init_with_tables(client: SurrealGraphClient, **settings: Any) -> None:
        init(client, **settings)
        _open_with_tables(
            client,
            (*GRAPH_TABLES, *GRAPH_EDGES, *_SOURCE_TABLES),
            wanted=lambda: client.group_id in graph_client._prepared_groups,
        )

    monkeypatch.setattr(graph_client.SurrealGraphClient, "__init__", init_with_tables)


def _with_tables(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str, tables: Iterable[str]
) -> None:
    build: Callable[[], DedicatedSurrealClient] = getattr(module, name)

    def build_with_tables() -> DedicatedSurrealClient:
        client = build()
        # A test may put a stand-in for the client here, which has no store.
        if hasattr(client, "_execute"):
            _open_with_tables(client, tables)
        return client

    monkeypatch.setattr(module, name, build_with_tables)


def _open_with_tables(
    client: Any, tables: Iterable[str], wanted: Callable[[], bool] = lambda: True
) -> None:
    if client._url != "memory://":
        return
    define = " ".join(f"DEFINE TABLE {table} TYPE ANY SCHEMALESS;" for table in tables)
    execute = client._execute

    async def execute_with_tables(query: str, **options: Any) -> object:
        # Whoever prepares the schema asks for its version, then takes the lease on
        # it or looks at the database, and defines the real tables.
        if "schema_version" not in query:
            client._execute = execute
            prepares = "schema_lease" in query or query.lstrip().startswith(
                ("INFO FOR DB", "DEFINE", "REMOVE")
            )
            if not prepares and wanted():
                await client.execute_query(define)
        return await execute(query, **options)

    client._execute = execute_with_tables


__all__ = [
    "ask",
    "auth_client_with_tables",
    "content_client_with_tables",
    "graph_stores_with_tables",
    "index_reads",
]
