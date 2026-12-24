"""Crawl sources over HTTP against a real store.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sibyl.api.routes import crawler as crawler_routes
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(crawler_routes.router, prefix="/api")
    return org


async def test_an_id_that_cannot_exist_is_not_found(world: SimpleNamespace) -> None:
    requests = [
        ("GET", "/api/sources/not-a-uuid", None),
        ("PATCH", "/api/sources/not-a-uuid", {"name": "Docs"}),
        ("DELETE", "/api/sources/not-a-uuid", None),
        ("GET", "/api/sources/not-a-uuid/status", None),
        ("GET", "/api/sources/not-a-uuid/documents", None),
        ("POST", "/api/sources/not-a-uuid/ingest", {}),
        ("POST", "/api/sources/not-a-uuid/cancel", None),
        ("POST", "/api/sources/not-a-uuid/sync", None),
        ("POST", "/api/sources/not-a-uuid/link-graph", {}),
        ("GET", "/api/sources/documents/not-a-uuid", None),
        ("DELETE", "/api/sources/documents/not-a-uuid", None),
    ]
    async with client_for(world, world.ada) as client:
        answers = {
            f"{method} {path}": (await client.request(method, path, json=body)).status_code
            for method, path, body in requests
        }

    assert answers == dict.fromkeys(answers, 404)


async def test_an_unknown_status_names_the_known_ones(world: SimpleNamespace) -> None:
    async with client_for(world, world.ada) as client:
        refused = await client.get("/api/sources", params={"status": "bogus"})
        answered = await client.get("/api/sources", params={"status": "pending"})

    assert refused.status_code == 400
    assert "in_progress" in refused.text
    assert answered.status_code == 200
