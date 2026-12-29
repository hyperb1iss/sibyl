"""An organization that has saved memories and has no entry yet finds them like any other."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from sibyl.api.routes import (
    context as context_routes,
    memory as memory_routes,
    search as search_routes,
)
from sibyl.server import create_mcp_server
from sibyl_core.services.graph_client import SurrealGraphClient
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import act_over_mcp


def _found(answer: Any) -> list[str]:
    return [result["name"] for result in answer["results"]]


@pytest.fixture
async def said(org: SimpleNamespace) -> SimpleNamespace:
    """A memory saved over REST in an organization whose graph nobody has opened."""
    for routes in (memory_routes, search_routes, context_routes):
        org.app.include_router(routes.router, prefix="/api")
    async with client_for(org, org.ada) as client:
        saved = await client.post(
            "/api/memory/raw",
            json={"title": "Telescope", "raw_content": "The telescope needs a new mirror."},
        )
    assert saved.status_code == 200, saved.text
    return org


async def test_a_search_over_rest_finds_it(said: SimpleNamespace) -> None:
    async with client_for(said, said.ada) as client:
        found = await client.post("/api/search", json={"query": "telescope"})

    assert found.status_code == 200, found.text
    assert _found(found.json()) == ["Telescope"]
    # Nothing went wrong on the way either: no part of the search was left out.
    assert found.json()["filters"]["search_source_degraded"] is False


async def test_a_search_over_mcp_finds_it(
    said: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act_over_mcp(said, monkeypatch, said.ada)

    found = await create_mcp_server().call_tool(
        "search", {"query": "telescope", "all_projects": True}
    )

    assert _found(found.structured_content) == ["Telescope"]


async def test_a_graph_is_set_up_once(
    said: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sibyl_core.services import graph_client

    prepared: list[str] = []
    bootstrap = graph_client.bootstrap_schema

    async def counted(client: SurrealGraphClient) -> None:
        prepared.append(client.group_id)
        await bootstrap(client)

    monkeypatch.setattr(graph_client, "bootstrap_schema", counted)
    async with client_for(said, said.ada) as client:
        for _ in range(2):
            await client.post("/api/search", json={"query": "telescope"})
        # A graph that is there stays as it is, whatever this process knows of it.
        graph_client.mark_graph_schema_dirty(said.id)
        await client.post("/api/search", json={"query": "telescope"})

    assert prepared == [said.id]
