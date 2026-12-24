"""Crawl sources over HTTP against a real store.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from sibyl.api.routes import crawler as crawler_routes
from sibyl.crawler.graph_integration import GraphIntegrationService
from sibyl.crawler.pipeline import IngestionPipeline
from sibyl.persistence.content_common import CrawledDocumentRecord
from sibyl.persistence.surreal import content as surreal_content
from sibyl_core.models import SourceType
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.projection import project_entity_passages
from sibyl_core.services.graph import get_surreal_graph_runtime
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


async def crawl_folder(world: SimpleNamespace) -> SimpleNamespace:
    """A local source with one long file, its guide with passages, and linked knowledge."""
    source = await surreal_content.create_crawl_source_record(
        None,
        name="Handbook",
        url=f"file:///handbook-{uuid4().hex}",
        organization_id=UUID(world.id),
        source_type=SourceType.LOCAL,
        description=None,
        crawl_depth=2,
        include_patterns=[],
        exclude_patterns=[],
    )
    document = await surreal_content.save_crawled_document_record(
        None,
        document=CrawledDocumentRecord(
            source_id=source.id,
            organization_id=source.organization_id,
            url=f"{source.url}/release-steps.md",
            title="Release steps",
            content="\n\n".join(
                f"## Step {step}\n\n" + f"Quasarwombat checks gate {step} before the tag. " * 12
                for step in range(12)
            ),
            raw_content="",
            content_hash=uuid4().hex,
        ),
    )
    graph = await get_surreal_graph_runtime(world.id)
    pipeline = IngestionPipeline(world.id, generate_embeddings=False)
    pipeline._entity_manager = graph.entity_manager
    guide_id = await pipeline._create_guidance_entity(document)
    assert guide_id is not None
    projected = await project_entity_passages(
        entity_manager=graph.entity_manager,
        relationship_manager=graph.relationship_manager,
        source=await graph.entity_manager.get(guide_id),
        group_id=world.id,
        generate_embeddings=False,
    )
    assert projected.passages > 1

    topic = f"topic_{uuid4().hex[:12]}"
    await graph.entity_manager.create_direct(
        Entity(id=topic, entity_type=EntityType.TOPIC, name="Release tag"),
        generate_embedding=False,
    )
    linked = await GraphIntegrationService(
        graph.client, world.id, extract_entities=False
    ).create_doc_relationships(document.id, [topic], document_title=document.title)
    assert linked == 1
    return SimpleNamespace(
        source=source,
        document=document,
        guide_id=guide_id,
        topic=topic,
        graph=graph,
    )


async def rows_from_the_crawl(world: SimpleNamespace, crawled: SimpleNamespace) -> set[str]:
    """Every entity and edge of the organization, without the knowledge that was found."""
    rows = [
        *await crawled.graph.client.execute_query("SELECT uuid FROM entity;"),
        *await crawled.graph.client.execute_query("SELECT uuid FROM relates_to;"),
    ]
    return {str(row["uuid"]) for row in rows} - {crawled.topic}


@pytest.mark.parametrize("what", ["source", "document"])
async def test_a_deleted_crawl_leaves_nothing_in_the_graph(
    world: SimpleNamespace, what: str
) -> None:
    crawled = await crawl_folder(world)
    assert len(await rows_from_the_crawl(world, crawled)) > 4
    assert await crawled.graph.entity_manager.search(query="quasarwombat")
    path = (
        f"/api/sources/{crawled.source.id}"
        if what == "source"
        else f"/api/sources/documents/{crawled.document.id}"
    )

    async with client_for(world, world.ozzy, world.other_org) as client:
        assert (await client.delete(path)).status_code == 404
    assert await rows_from_the_crawl(world, crawled)

    async with client_for(world, world.ada) as client:
        assert (await client.delete(path)).status_code == 200
        assert (await client.get(path)).status_code == 404

    assert await rows_from_the_crawl(world, crawled) == set()
    assert await crawled.graph.entity_manager.search(query="quasarwombat") == []
    assert (await crawled.graph.entity_manager.get(crawled.topic)).name == "Release tag"


async def test_a_document_id_deletes_no_other_entity(world: SimpleNamespace) -> None:
    """Entities with a plain UUID as their ID share the document route's ID space."""
    graph = await get_surreal_graph_runtime(world.id)
    decision = str(uuid4())
    await graph.entity_manager.create_direct(
        Entity(id=decision, entity_type=EntityType.DECISION, name="Tag on Mondays"),
        generate_embedding=False,
    )

    async with client_for(world, world.ada) as client:
        answer = await client.delete(f"/api/sources/documents/{decision}")

    assert answer.status_code == 404
    assert (await graph.entity_manager.get(decision)).name == "Tag on Mondays"
