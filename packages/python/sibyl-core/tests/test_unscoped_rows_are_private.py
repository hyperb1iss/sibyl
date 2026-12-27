"""A row with neither a scope nor a project is its writer's own on every read surface.

An entity is read by whoever its `created_by` column names, and by nobody when
it names no one. A relationship records no writer, so it is read by whoever can
read both its ends. Two people ask each surface the same question here, because
a rule that one surface skips is a leak and a rule that hides the writer's own
row is an outage.
"""

import json
from collections.abc import Awaitable, Callable
from functools import partial
from unittest.mock import AsyncMock

import pytest

from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.retrieval import _search_database
from sibyl_core.retrieval._search_plan import build_context_retrieval_plan
from sibyl_core.retrieval.search import context_search
from sibyl_core.services import graph_community_snapshot
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.tools.conflicts import find_similar_entities
from sibyl_core.tools.explore import explore
from sibyl_core.tools.temporal import temporal_query
from tests.test_synthesis_source_observations import content_store as content_store
from tests.test_synthesis_source_observations import (
    disable_embeddings_and_bind_runtime as disable_embeddings_and_bind_runtime,
)
from tests.test_synthesis_source_observations import runtime as runtime

WRITER = "user_a"
OTHER = "user_b"
PROJECT = "project_a"
QUERY = "acquisition closing"
LOOSE = {"alice-loose", "alice-second", "writerless"}

Read = Callable[[GraphRuntime, str], Awaitable[set[str]]]


@pytest.fixture
async def loose_rows(runtime, content_store, monkeypatch):
    # Every test's organization has the same id and its own store.
    graph_community_snapshot.GRAPH_PROOF_CACHE.clear()
    graph_community_snapshot.GRAPH_VISIBLE_SNAPSHOT_CACHE.clear()
    for path in ("tools.explore", "tools.temporal", "tools.conflicts"):
        monkeypatch.setattr(f"sibyl_core.{path}.get_graph_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr(
        _search_database, "_get_read_only_graph_runtime", AsyncMock(return_value=runtime)
    )
    # The project's row is the oldest, so the hidden ones come first in a window.
    for identifier, fields in {
        "in-project": {"metadata": {"project_id": PROJECT}},
        "alice-loose": {"created_by": WRITER},
        "alice-second": {"created_by": WRITER},
        # A program's name in the bag is not a writer, and neither is a reader's.
        "writerless": {"metadata": {"created_by": "raw_promotion"}},
    }.items():
        await runtime.entity_manager.create_direct(
            Entity(
                id=identifier,
                name=f"{QUERY} {identifier}",
                content=f"{QUERY} {identifier}",
                entity_type=EntityType.NOTE,
                **fields,
            )
        )
    await _link(runtime, "alice-loose", "alice-second")
    await _link(runtime, "in-project", "alice-loose")
    return runtime


async def _link(runtime: GraphRuntime, source: str, target: str) -> None:
    await runtime.relationship_manager.create(
        Relationship(
            id=f"{source}-to-{target}",
            relationship_type=RelationshipType.RELATED_TO,
            source_id=source,
            target_id=target,
            metadata={"fact": f"{QUERY} links {source} and {target}"},
        )
    )


async def _searched(runtime: GraphRuntime, reader: str, types: list[str]) -> set[str]:
    response = await context_search(
        plan=build_context_retrieval_plan(
            query=QUERY,
            organization_id=runtime.client.group_id,
            facets=[],
            facet_types={},
            principal_id=reader,
            project=None,
            accessible_projects={PROJECT},
        ),
        types=types,
        limit=50,
        embedding_provider=None,
    )
    return {row.id for row in response.results}


async def _explored(runtime: GraphRuntime, reader: str, **kwargs) -> set[str]:
    response = await explore(
        organization_id=runtime.client.group_id,
        principal_id=reader,
        accessible_projects={PROJECT},
        limit=50,
        **kwargs,
    )
    return {row.id for row in response.entities}


async def _temporal(runtime: GraphRuntime, reader: str) -> set[str]:
    response = await temporal_query(
        mode="timeline",
        entity_id="alice-loose",
        organization_id=runtime.client.group_id,
        principal_id=reader,
        accessible_projects={PROJECT},
    )
    return {end for edge in response.edges for end in (edge.source_id, edge.target_id)}


async def _pictured(runtime: GraphRuntime, reader: str) -> set[str]:
    snapshot = await graph_community_snapshot._get_visible_graph_snapshot(
        runtime.client,
        runtime.client.group_id,
        principal_id=reader,
        accessible_projects={PROJECT},
    )
    ends = {end for edge in snapshot.relationships for end in (edge.source_id, edge.target_id)}
    assert ends <= set(snapshot.entity_by_id)
    return set(snapshot.entity_by_id)


async def _windowed(runtime: GraphRuntime, reader: str) -> set[str]:
    rows = await runtime.entity_manager.list_all(
        limit=50, exact_window=True, private_memory_owner=reader
    )
    return {row.id for row in rows}


async def _similar(runtime: GraphRuntime, reader: str) -> set[str]:
    rows = await find_similar_entities(
        title=QUERY,
        content=QUERY,
        organization_id=runtime.client.group_id,
        principal_id=reader,
        accessible_projects={PROJECT},
        min_score=0.0,
        allowed_memory_scope_keys=None,
    )
    return {row[0] for row in rows}


SURFACES: dict[str, Read] = {
    "search": partial(_searched, types=["note"]),
    "explore-list": partial(_explored, mode="list", types=["note"]),
    "explore-related": partial(_explored, mode="related", entity_id="in-project"),
    "temporal": _temporal,
    "graph-picture": _pictured,
    "list-window": _windowed,
    "similar": _similar,
}


@pytest.mark.parametrize("surface", SURFACES)
async def test_only_the_writer_reads_an_unscoped_row(loose_rows, surface):
    read = SURFACES[surface]

    assert "alice-loose" in await read(loose_rows, WRITER)
    assert "writerless" not in await read(loose_rows, WRITER)
    assert not LOOSE & await read(loose_rows, OTHER)


@pytest.mark.parametrize("surface", [name for name in SURFACES if name != "temporal"])
async def test_every_member_reads_a_crawled_row_and_nobody_a_public_one(loose_rows, surface):
    for scope in ("organization", "public"):
        await loose_rows.entity_manager.create_direct(
            Entity(
                id=scope,
                name=f"{QUERY} {scope}",
                content=f"{QUERY} {scope}",
                entity_type=EntityType.NOTE,
                metadata={"memory_scope": scope},
            )
        )
        await _link(loose_rows, "in-project", scope)

    for reader in (WRITER, OTHER):
        found = await SURFACES[surface](loose_rows, reader)
        assert "organization" in found
        # The window leaves a scope it does not know to the row rule.
        assert surface == "list-window" or "public" not in found


@pytest.mark.parametrize("surface", [name for name in SURFACES if name != "temporal"])
async def test_everybody_in_a_project_reads_its_own_record(loose_rows, surface):
    """A project's record names no scope and no project, and is read through its id."""
    await loose_rows.entity_manager.create_direct(
        Entity(
            id=PROJECT,
            name=f"{QUERY} {PROJECT}",
            content=f"{QUERY} {PROJECT}",
            entity_type=EntityType.PROJECT,
            created_by=WRITER,
        )
    )
    await _link(loose_rows, "in-project", PROJECT)
    read = SURFACES[surface]
    typed = {"types": ["project"]} if surface in {"search", "explore-list"} else {}

    for reader in (WRITER, OTHER):
        assert PROJECT in await read(loose_rows, reader, **typed)


@pytest.mark.parametrize("as_text", [True, False], ids=["text", "object"])
@pytest.mark.parametrize("surface", [name for name in SURFACES if name != "temporal"])
async def test_a_project_named_only_in_an_old_copy_opens_the_row(loose_rows, surface, as_text):
    """Rows from before Sibyl 1.3 can hold their metadata inside it and nowhere else."""
    copy = {"project_id": PROJECT}
    await loose_rows.client.execute_query(
        "UPDATE entity SET attributes.metadata = $copy WHERE uuid = 'alice-loose';",
        copy=json.dumps(copy) if as_text else copy,
    )

    assert "alice-loose" in await SURFACES[surface](loose_rows, OTHER)


async def test_an_unscoped_edge_never_leads_to_its_hidden_end(loose_rows):
    edge = "in-project-to-alice-loose"

    assert edge in await _searched(loose_rows, WRITER, ["relationship"])
    assert await _searched(loose_rows, OTHER, ["relationship"]) == set()


async def test_the_list_window_is_not_short_for_rows_it_cannot_show(loose_rows):
    """The exclusion runs in the database, so a page fills with readable rows."""
    rows = await loose_rows.entity_manager.list_by_type(
        EntityType.NOTE, limit=1, exact_window=True, private_memory_owner=OTHER
    )
    keyed = await loose_rows.entity_manager.list_by_type(
        EntityType.NOTE, limit=1, exact_window=True, exclude_private_memory=True
    )

    assert [row.id for row in rows] == ["in-project"]
    assert [row.id for row in keyed] == ["in-project"]
