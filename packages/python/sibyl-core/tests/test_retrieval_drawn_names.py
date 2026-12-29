"""A node lane over many projects reads past the copies of one name.

Every project has a row of its own for a name that its notes mention. Those rows
are short and match well, so they took every place in a lane, and the memories
that matched as well were never read.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.retrieval import _search_sources as source_module
from sibyl_core.retrieval._search_plan import _search_filter_for_plan
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_entities import EntityManager
from tests.test_retrieval_projectless_rows import (
    _EMBEDDING,
    PROJECT_P,
    PROJECT_Q,
    _mark_embedded_vector_gap,
    _plan,
)
from tests.test_retrieval_projectless_rows import graph as graph

LANES = ["fulltext", "vector"]
# At a right angle to the rows that the borrowed fixture writes.
_NEAR = [0.0, 1.0, *([0.0] * (EMBEDDING_DIM - 2))]
_FURTHER = [0.0, 0.8, 0.6, *([0.0] * (EMBEDDING_DIM - 3))]


async def _write(
    graph: SurrealGraphClient, uuid: str, name: str, *, drawn: bool, **metadata: Any
) -> None:
    said = "The walrus ledger stays where it is, for a reason that takes a few more words."
    row = Entity(
        id=uuid,
        entity_type=EntityType.TOPIC if drawn else EntityType.DECISION,
        name=name,
        content=name if drawn else said,
        embedding=_NEAR if drawn else _FURTHER,
        metadata={
            "project_id": PROJECT_P,
            "embedding_metadata": _EMBEDDING.to_dict(),
            **({"category": "memory_projection"} if drawn else {}),
            **metadata,
        },
    )
    await EntityManager(graph, group_id=graph.group_id).create_direct(row)


async def _lane(graph: SurrealGraphClient, lane: str, limit: int) -> list[str]:
    plan = replace(_plan(graph), query="walrus")
    options = {"client": graph, "plan": plan, "search_filter": _search_filter_for_plan(plan)}
    if lane == "fulltext":
        rows = await source_module._node_fulltext_candidates(**options, limit=limit)
    else:
        rows = await source_module._node_vector_candidates(
            **options, query_embedding=_NEAR, embedding_metadata=_EMBEDDING, limit=limit
        )
    return [row.id for row in rows]


@pytest.mark.parametrize("lane", LANES)
async def test_copies_of_a_name_take_no_place_from_a_memory(
    request: pytest.FixtureRequest, graph: SurrealGraphClient, lane: str
) -> None:
    _mark_embedded_vector_gap(request, graph, lane)
    copies = [f"copy-{number}" for number in range(6)]
    for number, copy in enumerate(copies):
        project = (PROJECT_P, PROJECT_Q)[number % 2]
        await _write(graph, copy, "Walrus", drawn=True, project_id=project)
    memories = [f"decision-{number}" for number in range(3)]
    for number, memory in enumerate(memories):
        await _write(graph, memory, f"Choice {number}", drawn=False)
    # The second read has the same readers as the first.
    of_bob = {"memory_scope": "private", "principal_id": "bob", "project_id": ""}
    await _write(graph, "bobs", "Choice of Bob", drawn=False, **of_bob)

    found = await _lane(graph, lane, 4)

    assert len(set(found[:4]) & set(copies)) == 4
    assert set(found[4:]) == set(memories)
    # One place for each copy too many, and no more.
    assert len(await _lane(graph, lane, 2)) == 3


@pytest.mark.parametrize("lane", LANES)
async def test_different_names_are_read_once(
    request: pytest.FixtureRequest,
    graph: SurrealGraphClient,
    lane: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mark_embedded_vector_gap(request, graph, lane)
    for name in ("Walrus", "Walrus tusk", "Walrus pup"):
        await _write(graph, name, name, drawn=True)
    await _write(graph, "decision", "Choice", drawn=False)
    execute = graph.execute_query
    asked: list[str] = []

    async def counted(query: str, **params: Any) -> Any:
        asked.append(query)
        return await execute(query, **params)

    monkeypatch.setattr(graph, "execute_query", counted)
    found = await _lane(graph, lane, 3)

    assert set(found) == {"Walrus", "Walrus tusk", "Walrus pup"}
    assert not [query for query in asked if "attributes.category" in query]
