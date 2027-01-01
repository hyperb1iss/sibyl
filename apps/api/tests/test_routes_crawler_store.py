"""Crawl sources over HTTP against a real store.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from itertools import count
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from sibyl.api.event_types import WSEvent
from sibyl.api.routes import admin, crawler as crawler_routes
from sibyl.coordination.broker import JobInfo, JobStatus
from sibyl.crawler import local, pipeline as crawler_pipeline
from sibyl.crawler.chunker import Chunk
from sibyl.crawler.graph_integration import GraphIntegrationService, IntegrationStats
from sibyl.crawler.pipeline import IngestionPipeline, IngestionStats
from sibyl.jobs import crawl as crawl_jobs
from sibyl.persistence.content_common import (
    READ_AGAIN,
    CrawledDocumentRecord,
    CrawlSourceRecord,
    DocumentChunkRecord,
)
from sibyl.persistence.surreal import content as surreal_content
from sibyl_core.models import CrawlStatus, SourceType
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.projection import project_entity_passages
from sibyl_core.services.graph import EntityManager, get_surreal_graph_runtime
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


async def add_folder(world: SimpleNamespace, url: str | None = None) -> CrawlSourceRecord:
    return await surreal_content.create_crawl_source_record(
        None,
        name="Handbook",
        url=url or f"file:///handbook-{uuid4().hex}",
        organization_id=UUID(world.id),
        source_type=SourceType.LOCAL,
        description=None,
    )


def long_file(source: CrawlSourceRecord, name: str = "release-steps.md") -> CrawledDocumentRecord:
    return CrawledDocumentRecord(
        source_id=source.id,
        organization_id=source.organization_id,
        url=f"{source.url}/{name}",
        title="Release steps",
        content="\n\n".join(
            f"## Step {step}\n\n" + f"Quasarwombat checks gate {step} before the tag. " * 12
            for step in range(12)
        ),
        raw_content="",
        content_hash=uuid4().hex,
    )


async def add_topic(world: SimpleNamespace) -> str:
    graph = await get_surreal_graph_runtime(world.id)
    topic = f"topic_{uuid4().hex[:12]}"
    await graph.entity_manager.create_direct(
        Entity(id=topic, entity_type=EntityType.TOPIC, name="Release tag"),
        generate_embedding=False,
    )
    return topic


async def crawl_folder(world: SimpleNamespace) -> SimpleNamespace:
    """A local source with one long file, its guide with passages, and linked knowledge."""
    source = await add_folder(world)
    document = await surreal_content.save_crawled_document_record(None, document=long_file(source))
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

    topic = await add_topic(world)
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
        pipeline=pipeline,
    )


async def rows_from_the_crawl(world: SimpleNamespace, crawled: SimpleNamespace) -> set[str]:
    """Every entity and edge of the organization, without the knowledge that was found."""
    rows = [
        *await crawled.graph.client.execute_query("SELECT uuid FROM entity;"),
        *await crawled.graph.client.execute_query("SELECT uuid FROM relates_to;"),
    ]
    return {str(row["uuid"]) for row in rows} - {crawled.topic}


async def stored_rows(world: SimpleNamespace, source: CrawlSourceRecord) -> list[str]:
    """The source's rows outside the graph, by table."""
    return [
        table
        for table, column in (
            ("crawl_sources", "uuid"),
            ("crawled_documents", "source_id"),
            ("document_chunks", "source_id"),
        )
        for _ in await world.content.execute_query(
            f"SELECT uuid FROM {table} WHERE {column} = $source_id;",  # noqa: S608
            source_id=str(source.id),
        )
    ]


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


@pytest.mark.parametrize("what", ["source", "document"])
async def test_a_delete_that_stops_at_the_graph_can_be_repeated(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """Only the content rows say what is in the graph, so they have to go last."""
    crawled = await crawl_folder(world)
    path = (
        f"/api/sources/{crawled.source.id}"
        if what == "source"
        else f"/api/sources/documents/{crawled.document.id}"
    )
    before = await rows_from_the_crawl(world, crawled)

    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as broken:
            broken.setattr(EntityManager, "delete_many", AsyncMock(side_effect=OSError("gone")))
            broken.setattr(EntityManager, "delete", AsyncMock(side_effect=OSError("gone")))
            with pytest.raises(RuntimeError, match="Passages of"):
                await client.delete(path)
        assert (await client.get(path)).status_code == 200
        assert await rows_from_the_crawl(world, crawled) == before

        assert (await client.delete(path)).status_code == 200
        assert (await client.get(path)).status_code == 404

    assert await rows_from_the_crawl(world, crawled) == set()


async def test_a_source_deleted_while_a_file_is_read_leaves_nothing(
    world: SimpleNamespace,
) -> None:
    source = await add_folder(world)
    topic = await add_topic(world)
    graph = await get_surreal_graph_runtime(world.id)
    graph_links = GraphIntegrationService(graph.client, world.id, extract_entities=False)

    async def embed(chunks: list[Chunk]) -> tuple[list[list[float]], dict[str, str]]:
        async with client_for(world, world.ada) as client:
            assert (await client.delete(f"/api/sources/{source.id}")).status_code == 200
        return [], {}

    async def find_topic(chunks: list[DocumentChunkRecord], **_: object) -> IntegrationStats:
        chunks[0].entity_ids = [topic]
        return IntegrationStats(entities_linked=1)

    pipeline = IngestionPipeline(world.id)
    pipeline._embedder = SimpleNamespace(embed_chunks_with_metadata=embed)
    pipeline._entity_manager = graph.entity_manager
    pipeline._graph_integration = SimpleNamespace(
        process_chunks=find_topic,
        create_doc_relationships=graph_links.create_doc_relationships,
    )
    stats = IngestionStats(source_id=source.id, source_name=source.name)

    await pipeline._process_document(long_file(source), stats)

    assert stats.chunks_created > 1
    assert stats.entities_linked == 1
    assert await rows_from_the_crawl(world, SimpleNamespace(graph=graph, topic=topic)) == set()
    assert await stored_rows(world, source) == []
    assert (await graph.entity_manager.get(topic)).name == "Release tag"


@pytest.mark.parametrize("content", ["Quasarwombat checks the gate.", ""], ids=["text", "empty"])
async def test_a_source_deleted_just_before_a_file_is_saved_leaves_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    """The file's row is saved after the delete, so the row alone looks alive."""
    source = await add_folder(world)
    graph = await get_surreal_graph_runtime(world.id)
    save_row = crawler_pipeline.save_crawled_document_record

    async def after_the_delete(*args: object, **kwargs: object) -> CrawledDocumentRecord:
        async with client_for(world, world.ada) as client:
            assert (await client.delete(f"/api/sources/{source.id}")).status_code == 200
        return await save_row(*args, **kwargs)

    monkeypatch.setattr(crawler_pipeline, "save_crawled_document_record", after_the_delete)
    pipeline = IngestionPipeline(world.id, generate_embeddings=False)
    pipeline._entity_manager = graph.entity_manager
    stats = IngestionStats(source_id=source.id, source_name=source.name)

    await pipeline._process_document(replace(long_file(source), content=content), stats)

    assert stats.chunks_created == (1 if content else 0)
    assert await rows_from_the_crawl(world, SimpleNamespace(graph=graph, topic="")) == set()
    assert await stored_rows(world, source) == []


async def test_a_file_added_during_the_delete_leaves_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is read to its end after the delete listed the documents and before their rows go."""
    crawled = await crawl_folder(world)
    delete_rows = crawler_routes.delete_crawl_source_record
    stats = IngestionStats(source_id=crawled.source.id, source_name=crawled.source.name)

    async def after_another_file(*args: object, **kwargs: object) -> object:
        await crawled.pipeline._process_document(long_file(crawled.source, "rollback.md"), stats)
        assert await rows_from_the_crawl(world, crawled)
        return await delete_rows(*args, **kwargs)

    monkeypatch.setattr(crawler_routes, "delete_crawl_source_record", after_another_file)

    async with client_for(world, world.ada) as client:
        assert (await client.delete(f"/api/sources/{crawled.source.id}")).status_code == 200

    assert await rows_from_the_crawl(world, crawled) == set()
    assert await stored_rows(world, crawled.source) == []


async def test_a_file_saved_while_the_delete_commits_leaves_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transaction can't see the file, and its reader still saw the source."""
    crawled = await crawl_folder(world)
    late_file = long_file(crawled.source, "rollback.md")
    run = surreal_content._select_many_raw
    commits = 0

    async def as_a_file_is_saved(client: object, query: str, **params: object) -> object:
        nonlocal commits
        rows = await run(client, query, **params)
        if "DELETE FROM crawl_sources" in query:
            commits += 1
            if commits == 1:
                await surreal_content.save_crawled_document_record(None, document=late_file)
                assert await crawled.pipeline._create_guidance_entity(late_file)
        return rows

    monkeypatch.setattr(surreal_content, "_select_many_raw", as_a_file_is_saved)

    async with client_for(world, world.ada) as client:
        assert (await client.delete(f"/api/sources/{crawled.source.id}")).status_code == 200

    assert commits
    assert await rows_from_the_crawl(world, crawled) == set()
    assert await stored_rows(world, crawled.source) == []


@pytest.mark.parametrize("what", ["source", "document"])
async def test_a_file_read_to_its_end_during_the_delete_leaves_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """Its row is still there when the reader looks, and its graph rows are already gone."""
    crawled = await crawl_folder(world)
    name, path = (
        ("delete_crawl_source_record", f"/api/sources/{crawled.source.id}")
        if what == "source"
        else ("delete_crawled_document_record", f"/api/sources/documents/{crawled.document.id}")
    )
    delete_rows = getattr(crawler_routes, name)

    async def after_the_reader(*args: object, **kwargs: object) -> object:
        assert await rows_from_the_crawl(world, crawled) == set()
        assert await crawled.pipeline._create_guidance_entity(crawled.document)
        assert not await crawled.pipeline._cleared_after_delete(crawled.document)
        return await delete_rows(*args, **kwargs)

    monkeypatch.setattr(crawler_routes, name, after_the_reader)

    async with client_for(world, world.ada) as client:
        assert (await client.delete(path)).status_code == 200

    assert await rows_from_the_crawl(world, crawled) == set()


@pytest.mark.parametrize(
    ("module", "write", "nth", "files_read"),
    [
        pytest.param(crawl_jobs, "save_crawl_source_record", 1, 0, id="at the start"),
        pytest.param(crawl_jobs, "update_crawl_source_counts", 2, 3, id="at a file"),
        pytest.param(crawler_pipeline, "save_crawl_source_record", 1, 5, id="at the tags"),
        pytest.param(crawl_jobs, "save_crawl_source_record", 2, 5, id="at the end"),
    ],
)
async def test_a_source_deleted_during_its_crawl_stays_deleted(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    module: ModuleType,
    write: str,
    nth: int,
    files_read: int,
) -> None:
    """Each write of the crawl follows a read of the source, which can go in between."""
    for number in range(5):
        (tmp_path / f"step-{number}.md").write_text(f"# Step {number}\n\nQuasarwombat {number}.")
    graph = await get_surreal_graph_runtime(world.id)
    monkeypatch.setattr(local.settings, "source_import_dir", tmp_path)
    monkeypatch.setattr(
        crawler_pipeline,
        "create_graph_integration_service",
        AsyncMock(
            return_value=GraphIntegrationService(graph.client, world.id, extract_entities=False)
        ),
    )
    broadcast = AsyncMock()
    monkeypatch.setattr(crawl_jobs, "_safe_broadcast", broadcast)
    source = await add_folder(world, url=f"file://{tmp_path}")
    save = getattr(module, write)
    calls = 0

    async def after_the_delete(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == nth:
            async with client_for(world, world.ada) as client:
                assert (await client.delete(f"/api/sources/{source.id}")).status_code == 200
        return await save(*args, **kwargs)

    monkeypatch.setattr(module, write, after_the_delete)

    result = await crawl_jobs.crawl_source({}, str(source.id), generate_embeddings=False)

    assert calls >= nth
    assert await stored_rows(world, source) == []
    assert await rows_from_the_crawl(world, SimpleNamespace(graph=graph, topic="")) == set()
    if files_read:
        assert (result["documents_crawled"], result["errors"]) == (files_read, 0)
        assert broadcast.await_args.args[0] == WSEvent.CRAWL_COMPLETE
    else:
        assert result == {"source_id": str(source.id), "skipped": "source_deleted"}
        broadcast.assert_not_awaited()


async def test_a_source_deleted_while_it_is_renamed_is_not_found(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await add_folder(world)
    save = crawler_routes.save_crawl_source_record

    async def after_the_delete(*args: object, **kwargs: object) -> object:
        await surreal_content.delete_crawl_source_record(
            None, source_id=source.id, organization_id=source.organization_id
        )
        return await save(*args, **kwargs)

    monkeypatch.setattr(crawler_routes, "save_crawl_source_record", after_the_delete)

    async with client_for(world, world.ada) as client:
        answer = await client.patch(f"/api/sources/{source.id}", json={"name": "Runbook"})

    assert answer.status_code == 404
    assert await stored_rows(world, source) == []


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


@pytest.fixture
def reads_folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A folder with five files that the server may read, without a graph to link them to."""
    for number in range(5):
        (tmp_path / f"step-{number}.md").write_text(f"# Step {number}\n\nQuasarwombat {number}.")
    monkeypatch.setattr(local.settings, "source_import_dir", tmp_path)
    monkeypatch.setattr(
        crawler_pipeline, "create_graph_integration_service", AsyncMock(side_effect=RuntimeError)
    )
    monkeypatch.setattr(crawl_jobs, "_safe_broadcast", AsyncMock())
    return tmp_path


async def read_folder(world: SimpleNamespace, source_id: object) -> dict[str, object]:
    await crawl_jobs.crawl_source({}, str(source_id), generate_embeddings=False)
    async with client_for(world, world.ada) as client:
        return (await client.get(f"/api/sources/{source_id}")).json()


async def test_a_folder_that_takes_too_long_is_finished_by_reading_it_again(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, reads_folders: Path
) -> None:
    source = await add_folder(world, url=f"file://{reads_folders}")
    clock = count()
    monkeypatch.setattr(crawler_pipeline, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(crawl_jobs, "READ_TIME_LIMIT_SECONDS", 2)

    first = await read_folder(world, source.id)

    assert (first["crawl_status"], first["document_count"]) == (CrawlStatus.PARTIAL, 2)
    assert "Read the folder again" in first["last_error"]

    monkeypatch.setattr(crawl_jobs, "READ_TIME_LIMIT_SECONDS", 60)
    second = await read_folder(world, source.id)

    assert (second["crawl_status"], second["last_error"]) == (CrawlStatus.COMPLETED, None)
    assert (second["document_count"], second["chunk_count"]) == (5, 10)
    # Nothing is new in it now, and it keeps its counts.
    third = await read_folder(world, source.id)
    assert (third["document_count"], third["chunk_count"]) == (5, 10)


@pytest.mark.parametrize(
    ("found_by", "chunks_saved"), [("restart", 0), ("cancel", 1), ("sync", 0), ("sync job", 1)]
)
async def test_a_folder_that_was_cut_off_says_so_and_can_be_finished(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    reads_folders: Path,
    found_by: str,
    chunks_saved: int,
) -> None:
    gone = JobInfo(job_id="crawl:gone", function="crawl_source", status=JobStatus.NOT_FOUND)
    broker = SimpleNamespace(
        get_job_status=AsyncMock(return_value=gone), cancel_job=AsyncMock(return_value=False)
    )
    monkeypatch.setattr("sibyl.coordination.broker.get_broker", lambda: broker)
    source = await add_folder(world, url=f"file://{reads_folders}")
    await surreal_content.save_crawl_source_record(
        None, source=replace(source, current_job_id="crawl:gone")
    )
    save = crawler_pipeline.save_document_chunks
    files = count(1)

    async def dies_in_the_third_file(
        session: object, *, chunks: list[DocumentChunkRecord]
    ) -> list[DocumentChunkRecord]:
        if next(files) < 3:
            return await save(session, chunks=chunks)
        await save(session, chunks=chunks[:chunks_saved])
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(crawler_pipeline, "save_document_chunks", dies_in_the_third_file)
        with pytest.raises(asyncio.CancelledError):
            await crawl_jobs.crawl_source({}, str(source.id), generate_embeddings=False)
    half_read = await surreal_content.list_source_documents(None, source_id=source.id)
    assert len(half_read) == 3

    async with client_for(world, world.ada) as client:
        if found_by == "restart":
            assert (await admin.recover_stuck_sources())["partial"] == 1
        elif found_by == "sync job":
            await crawl_jobs.sync_source({}, str(source.id), organization_id=world.id)
        else:
            answer = await client.post(f"/api/sources/{source.id}/{found_by}")
            assert answer.status_code == 200, answer.text
        found = (await client.get(f"/api/sources/{source.id}")).json()

    assert (found["crawl_status"], found["document_count"]) == (CrawlStatus.PARTIAL, 3)
    assert found["last_error"] == f"Reading did not finish. {READ_AGAIN}"

    finished = await read_folder(world, source.id)
    assert (finished["crawl_status"], finished["last_error"]) == (CrawlStatus.COMPLETED, None)
    documents = await surreal_content.list_source_documents(None, source_id=source.id)
    assert len(documents) == 5
    assert {document.id for document in half_read} < {document.id for document in documents}
    for document in documents:
        chunks = await surreal_content.list_document_chunks(None, document_id=document.id)
        assert [chunk.chunk_index for chunk in chunks] == [0, 1], document.url


@pytest.mark.parametrize(
    ("place", "why"),
    [
        ("{folder}/hanbdook", "The server has no folder with this path."),
        ("{folder}/step-1.md", "This path is a file, not a folder."),
        ("/etc", "This is not in the folder that the server may read"),
        ("docs.example.com", "This is not in the folder that the server may read"),
    ],
)
async def test_a_folder_that_cannot_be_read_says_why(
    world: SimpleNamespace, reads_folders: Path, place: str, why: str
) -> None:
    async with client_for(world, world.ada) as client:
        added = await client.post(
            "/api/sources", json={"name": "Handbook", "url": place.format(folder=reads_folders)}
        )

    source = await read_folder(world, added.json()["id"])

    assert source["crawl_status"] == CrawlStatus.FAILED
    assert source["last_error"].startswith(why)
    assert source["document_count"] == 0


async def test_a_folder_leaves_out_what_its_patterns_exclude(
    world: SimpleNamespace, reads_folders: Path
) -> None:
    async with client_for(world, world.ada) as client:
        added = await client.post(
            "/api/sources",
            json={
                "name": "Handbook",
                "url": f"file://{reads_folders}",
                "exclude_patterns": [r"step-[0-3]\.md$"],
            },
        )
        source_id = added.json()["id"]
        assert (await read_folder(world, source_id))["document_count"] == 1

        changed = await client.patch(
            f"/api/sources/{source_id}", json={"exclude_patterns": [r"step-0\.md$"]}
        )
        assert changed.json()["exclude_patterns"] == [r"step-0\.md$"]

    assert (await read_folder(world, source_id))["document_count"] == 4


async def test_a_folder_without_permission_says_so(
    world: SimpleNamespace, reads_folders: Path
) -> None:
    closed = reads_folders / "closed"
    closed.mkdir(mode=0o000)
    try:
        source = await read_folder(world, (await add_folder(world, url=f"file://{closed}")).id)
    finally:
        closed.chmod(0o700)

    assert source["crawl_status"] == CrawlStatus.FAILED
    assert source["last_error"] == "The server has no permission to read this folder."


@pytest.mark.parametrize("pattern", ["[drafts", "a{99999999999999999999}"])
async def test_a_pattern_that_is_no_regular_expression_is_refused(
    world: SimpleNamespace, pattern: str
) -> None:
    async with client_for(world, world.ada) as client:
        answer = await client.post(
            "/api/sources",
            json={"name": "Handbook", "url": "/srv/handbook", "exclude_patterns": [pattern]},
        )

    assert answer.status_code == 422
    assert f"'{pattern}' is not a regular expression" in answer.text
