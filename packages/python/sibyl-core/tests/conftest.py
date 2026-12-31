"""Shared pytest fixtures and factories for sibyl-core tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
from sibyl_core.backends.surreal.sdk import adapt_sdk
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.pytest_stores import content_client_with_tables, graph_stores_with_tables

# Raw SDK connections opened by tests speak the wire format Sibyl's own do.
adapt_sdk()


def reading(*entity_ids: str) -> Any:
    """Decides, for a guarded write, that these IDs are the writer's whatever is stored there."""

    async def own_ids(read: Any) -> list[str]:
        for entity_id in entity_ids:
            await read(entity_id)
        return list(entity_ids)

    return own_ids


@contextmanager
def sent_queries() -> Iterator[list[tuple[str, Mapping[str, object] | None]]]:
    """Lists every query that any client sends while the block runs, with its parameters."""
    sent: list[tuple[str, Mapping[str, object] | None]] = []
    send = DedicatedSurrealClient._send_query

    async def listed(self: Any, client: Any, query: str, *, params: Any, raw: bool) -> object:
        sent.append((query, params))
        return await send(self, client, query, params=params, raw=raw)

    with patch.object(DedicatedSurrealClient, "_send_query", listed):
        yield sent


@pytest.fixture(autouse=True)
def disable_raw_memory_auto_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sibyl_core.services.content_models.configured_raw_memory_embedding_provider",
        lambda: None,
    )


@pytest.fixture(autouse=True)
def reset_vector_lane_readiness() -> None:
    # Lane verdicts and schema facts are cached per process; one test's plane
    # state or schema must not decide another test's lanes.
    from sibyl_core.services.content_documents import reset_document_chunk_count_cache
    from sibyl_core.services.embedding_lane_readiness import reset_lane_readiness_cache
    from sibyl_core.services.graph_client import reset_graph_schema_facts

    reset_lane_readiness_cache()
    reset_document_chunk_count_cache()
    reset_graph_schema_facts()


@pytest.fixture(autouse=True)
def forget_shared_content_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # The process keeps one content client, whose sockets belong to the event
    # loop of the test that opened it. The next test opens its own.
    from sibyl_core.services import content_client

    monkeypatch.setattr(content_client._shared_content_client_state, "client", None)
    content_client_with_tables(monkeypatch, content_client)
    graph_stores_with_tables(monkeypatch)


@dataclass(frozen=True)
class StoreConnection:
    """Client arguments that say where a store fixture keeps its data."""

    graph: dict[str, str]
    content: dict[str, str]


def _live_server() -> dict[str, str]:
    if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1":
        pytest.skip("live SurrealDB tests are disabled")
    url = os.environ.get("SIBYL_SURREAL_URL", "")
    if not url or is_embedded_surreal_url(url):
        pytest.skip("live SurrealDB tests require SIBYL_SURREAL_URL to point at a server")
    return {
        "url": url,
        "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
        "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
    }


@pytest.fixture
async def live_namespace() -> AsyncIterator[str]:
    """A namespace prefix on a live server, removed with everything under it.

    A test that asks for it gets its stores there instead of in memory. Ask
    when two transactions have to overlap: the embedded engine has one
    connection and runs them one after the other.
    """
    server = _live_server()
    prefix = f"verify_{uuid.uuid4().hex}"
    yield prefix
    client = SurrealContentClient(namespace=prefix, **server)
    try:
        info = await client.execute_query("INFO FOR ROOT;")
        assert isinstance(info, dict)
        for namespace in info["namespaces"]:
            if namespace.startswith(prefix):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {namespace};")
    finally:
        await client.close()


@pytest.fixture
def store_connection(request: pytest.FixtureRequest) -> StoreConnection:
    if "live_namespace" not in request.fixturenames:
        return StoreConnection(graph={"url": "memory://"}, content={"url": "memory://"})
    prefix = request.getfixturevalue("live_namespace")
    server = _live_server()
    return StoreConnection(
        graph={**server, "namespace_prefix": f"{prefix}_"},
        content={**server, "namespace": prefix},
    )


def make_entity(
    entity_id: str | None = None,
    name: str = "Test entity",
    entity_type: EntityType = EntityType.TOPIC,
    description: str = "",
    content: str = "",
    metadata: dict[str, Any] | None = None,
    organization_id: str = "test-org-id",
    **kwargs: Any,
) -> Entity:
    """Factory for creating test Entity instances.

    Args:
        entity_id: Unique ID (auto-generated if not provided).
        name: Entity name.
        entity_type: Type of entity.
        description: Entity description.
        content: Entity content.
        metadata: Additional metadata.
        organization_id: Organization scope.
        **kwargs: Additional Entity fields.

    Returns:
        Configured Entity instance.
    """
    return Entity(
        id=entity_id or f"entity_{uuid.uuid4().hex[:8]}",
        name=name,
        entity_type=entity_type,
        description=description,
        content=content,
        metadata=metadata or {},
        organization_id=organization_id,
        **kwargs,
    )
