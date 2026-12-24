"""A cold graph build leaves the event loop free to answer other requests.

The build's queries stay on the loop with the async SDK; its decoding,
proving and comparing run on compute threads. The store here answers from
memory without decoding anything, so what the loop's thread computes between
two ticks of a ticker beside the build is the build's own work. The rows are
genuine stored shapes read back from a real embedded store and cloned, so
every proof step decodes what it decodes in production.
"""

from __future__ import annotations

import asyncio
import copy
import gc
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from surrealdb import RecordID

from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import graph_community_snapshot as snapshots
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_community_models import GraphSnapshot
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_proof import _ENTITY_ROWS, _GRAPH_LISTINGS, _RELATIONSHIP_ROWS
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.operational_relationships import _snapshot
from tests.test_reflection_identity import content_store as content_store

ORG = "org-loop-lag"
READER = {
    "principal_id": "user_a",
    "accessible_projects": {f"project_{index}" for index in range(4)},
}
ENTITIES = 1200
# Facets per row, each a list of this many strings: enough metadata that
# the build's per-row work is measurable at a size CI runs in seconds.
WIDTH = 10
TICK = 0.005
# The most the loop's thread computes between two ticks, as a share of all the
# CPU the build takes. Counting CPU rather than waiting leaves out how long the
# loop queues for the GIL, which on a graph this small is as long as the build
# itself would hold it. Handing out batches takes about 0.1 of the build,
# drawing the view on the loop 0.3, and running every step there 0.6.
LOOP_SHARE = 0.2


class _MemoryGraphClient(SurrealGraphClient):
    """A pooled graph client whose store is a dict of stored rows.

    It answers the statements a cold graph build sends, and fails on any
    other so a new statement cannot slip past the measurement.
    """

    def __init__(self, entity_rows: dict[str, dict], edge_rows: dict[str, dict]) -> None:
        super().__init__(group_id=ORG, url="ws://memory-graph.invalid:1/rpc", pool_size=4)
        for stored in (entity_rows, edge_rows):
            for key, row in stored.items():
                row["row_digest"] = f"digest-{key}"
        self.entity_rows = entity_rows
        self.edge_rows = edge_rows
        self.listings = {
            _GRAPH_LISTINGS["entities"]: [
                [key, f"digest-{key}", number, number, 0] for number, key in enumerate(entity_rows)
            ],
            _GRAPH_LISTINGS["relationships"]: [
                [key, f"digest-{key}", number] for number, key in enumerate(edge_rows)
            ],
            _GRAPH_LISTINGS["entity_states"]: [],
            _GRAPH_LISTINGS["entity_associations"]: [],
        }

    async def execute_query(self, query: str, **params: Any) -> Any:
        # Rows are handed out by reference: no proof step mutates a row it
        # reads, and copying them here would put the store's work on the loop.
        await asyncio.sleep(0)
        for listing, rows in self.listings.items():
            if query == f"RETURN {{ rows: ({listing}) }};":
                return [{"rows": rows}]
        for template, stored in (
            (_ENTITY_ROWS, self.entity_rows),
            (_RELATIONSHIP_ROWS, self.edge_rows),
        ):
            if template.replace("$uuids", "$uuids_0") in query:
                return [stored[key] for clump in params.values() for key in clump]
        raise AssertionError(f"unexpected graph statement: {query[:120]}")


async def _stored_shapes() -> tuple[dict, dict]:
    """One stored entity row and one stored edge row, as the proof reads them."""
    client = SurrealGraphClient(group_id=ORG, url="memory://")
    try:
        await prepare_graph_schema(client)
        await EntityManager(client, group_id=ORG).create_direct_bulk(
            [
                Entity(id=key, name=key, entity_type=EntityType.TOPIC, organization_id=ORG)
                for key in ("shape-a", "shape-b")
            ]
        )
        await RelationshipManager(client, group_id=ORG).create_direct_bulk(
            [
                Relationship(
                    id="shape-edge",
                    source_id="shape-a",
                    target_id="shape-b",
                    relationship_type=RelationshipType.RELATED_TO,
                )
            ]
        )
        snapshot = await _snapshot(
            client,
            organization_id=ORG,
            ids=["shape-a"],
            relationship_ids=["shape-edge"],
            include_embeddings=False,
        )
        (entity_row,) = snapshot["targets"]
        (edge_row,) = snapshot["relationships"]
        return entity_row, edge_row
    finally:
        await client.close()


def _graph_rows(entity_shape: dict, edge_shape: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    entity_rows: dict[str, dict] = {}
    for index in range(ENTITIES):
        key = f"node-{index:05d}"
        row = copy.deepcopy(entity_shape)
        row.update(
            uuid=key,
            id=RecordID("entity", f"row{index}"),
            name=f"node {index}",
            summary=f"node {index}",
            entity_type=("topic", "task", "note", "pattern")[index % 4],
            project_id=f"project_{index % 4}",
        )
        row["attributes"].update(
            {
                "entity_type": row["entity_type"],
                "project_id": row["project_id"],
                **{
                    f"facet_{facet}": [f"value {index} {facet} {item}" for item in range(WIDTH)]
                    for facet in range(WIDTH)
                },
            }
        )
        entity_rows[key] = row
    edge_rows: dict[str, dict] = {}
    pairs = [(index, max(0, index - 1 - index % 7)) for index in range(1, ENTITIES)]
    pairs += [(index, (index * 31 + 17) % index) for index in range(2, ENTITIES, 2)]
    for number, (source, target) in enumerate(pairs):
        key = f"edge-{number:05d}"
        row = copy.deepcopy(edge_shape)
        source_key, target_key = f"node-{source:05d}", f"node-{target:05d}"
        row.update(
            uuid=key,
            id=RecordID("relates_to", f"row{number}"),
            source_id=source_key,
            target_id=target_key,
            source_uuid=source_key,
            target_uuid=target_key,
            fact=f"{source_key} related_to {target_key}",
            attributes={f"facet_{facet}": [f"edge {number} {facet}"] for facet in range(WIDTH)},
            **{"in": entity_rows[source_key]["id"], "out": entity_rows[target_key]["id"]},
        )
        edge_rows[key] = row
    return entity_rows, edge_rows


@pytest.fixture
async def memory_graph(content_store) -> AsyncIterator[_MemoryGraphClient]:
    entity_rows, edge_rows = _graph_rows(*await _stored_shapes())
    client = _MemoryGraphClient(entity_rows, edge_rows)

    _clear_graph_caches()
    yield client
    _clear_graph_caches()


def _clear_graph_caches() -> None:
    for cache in (
        snapshots.GRAPH_PROOF_CACHE,
        snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE,
    ):
        cache.clear()


async def _measured_build(client: _MemoryGraphClient) -> tuple[GraphSnapshot, float, float]:
    """Build cold beside a ticker; the graph, its CPU time and the most between two ticks."""
    done = asyncio.Event()
    worst = 0.0

    async def ticker() -> None:
        nonlocal worst
        while not done.is_set():
            started = time.thread_time()
            await asyncio.sleep(TICK)
            worst = max(worst, time.thread_time() - started)

    # A full collection runs on whichever thread happens to trigger it; it is
    # held off here so the ticker measures where the build's own work runs.
    gc.collect()
    gc.disable()
    ticking = asyncio.create_task(ticker())
    await asyncio.sleep(TICK)
    started = time.process_time()
    try:
        view = await snapshots._get_visible_graph_snapshot(client, ORG, **READER)
    finally:
        spent = time.process_time() - started
        done.set()
        await ticking
        gc.enable()
    return view, spent, worst


async def test_cold_build_keeps_the_event_loop_answering(memory_graph) -> None:
    view, spent, worst = await _measured_build(memory_graph)

    # The whole graph was proven: every node and edge survives the proof.
    assert len(view.entities) == ENTITIES
    assert len(view.relationships) == len(memory_graph.edge_rows)
    assert worst < LOOP_SHARE * spent, (
        f"the event loop computed for {worst * 1000:.0f} ms without a break"
        f" in a build that took {spent * 1000:.0f} ms of CPU"
    )


async def test_off_loop_build_draws_exactly_what_an_inline_build_does(
    memory_graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sibyl_core.services import graph_compute

    builds: list[GraphSnapshot] = []
    for inline_limit in (0, ENTITIES * 10):
        monkeypatch.setattr(graph_compute, "INLINE_ROW_LIMIT", inline_limit)
        _clear_graph_caches()
        builds.append(await snapshots._get_visible_graph_snapshot(memory_graph, ORG, **READER))

    off_loop, inline = builds
    assert off_loop is not inline
    assert off_loop == inline
    assert len(off_loop.entities) == ENTITIES
    assert len(off_loop.relationships) == len(memory_graph.edge_rows)
