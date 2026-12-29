"""Every lane of an entity search leaves out the rows that nobody would get.

A lane reads a limited number of rows. When it reads the best ones of the whole
organization, they can all be of somebody else, and the check that drops them
afterwards has nothing left to show.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.embeddings.providers import EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.retrieval import hybrid
from sibyl_core.retrieval.drawn_names import DRAWN_NAME_CATEGORY
from sibyl_core.retrieval.hybrid import HybridConfig, _vector_search_attempt, hybrid_search
from sibyl_core.services import graph_entity_search
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_entity_search import _EntitySearchManager
from sibyl_core.services.graph_row_filter import RowFilter, rows_open_to, rows_open_to_writer
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.tools import helpers
from sibyl_core.tools.search import search as search_everything
from tests.test_retrieval_projectless_rows import _EMBEDDING
from tests.test_retrieval_projectless_rows import graph as graph

ASKED = "walrus ledger"
# More than any lane reads for the few results that these tests ask for.
CROWD = 240
MINE = {f"mine-{number}" for number in range(5)}
HERS = rows_open_to(ReaderScope("alice", {"proj-p"}, None))


class _SameVector:
    """Whatever is asked for lies right beside the crowd."""

    metadata: EmbeddingMetadata = _EMBEDDING

    async def embed_texts(self, texts: Sequence[str], **_: Any) -> list[list[float]]:
        return [_vector(1.0) for _ in texts]


def _vector(near: float) -> list[float]:
    return [near, 1.0 - near, *([0.0] * (EMBEDDING_DIM - 2))]


def _row(uuid: str, project: str, near: float, **fields: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "uuid": uuid,
        "entity_type": "pattern",
        "name": f"Page {uuid}",
        "content": "Billing copies the walrus ledger beside the harbour crane.",
        "project_id": project,
        "name_embedding": _vector(near),
        "created_at": now,
        "updated_at": now,
        **fields,
        "attributes": {
            "project_id": project,
            "embedding_metadata": _EMBEDDING.to_dict(),
            **fields.get("attributes", {}),
        },
    }


async def _put(graph: SurrealGraphClient, rows: list[dict[str, Any]]) -> None:
    await graph.execute_query(
        "INSERT INTO entity $rows RETURN NONE;",
        rows=[{**row, "group_id": graph.group_id} for row in rows],
    )


@pytest.fixture
async def lanes(graph: SurrealGraphClient) -> AsyncIterator[_EntitySearchManager]:
    """Five rows of the reader's project, further from what is asked than anything else."""
    await graph.execute_query("DELETE entity RETURN NONE;")
    await _put(graph, [_row(uuid, "proj-p", 0.6) for uuid in MINE])
    yield _EntitySearchManager(graph, group_id=graph.group_id, embedding_provider=_SameVector())


async def _crowd(graph: SurrealGraphClient, size: int = CROWD, **fields: Any) -> None:
    await _put(graph, [_row(f"theirs-{number}", "proj-q", 1.0, **fields) for number in range(size)])


def _ids(found: list[tuple[Any, float]]) -> set[str]:
    return {entity.id for entity, _score in found}


@pytest.mark.parametrize("overfetch", [0, 20])
@pytest.mark.parametrize("kinds", [None, [EntityType.PATTERN]], ids=["any type", "one type"])
async def test_the_nearest_rows_are_looked_for_among_those_that_count(
    graph: SurrealGraphClient,
    lanes: _EntitySearchManager,
    kinds: list[EntityType] | None,
    overfetch: int,
) -> None:
    await _crowd(graph)

    found = await lanes._vector_search(
        query=ASKED, entity_types=kinds, limit=5, knn_type_overfetch=overfetch, rows=HERS
    )

    assert _ids(found) == MINE


async def test_the_walk_through_the_vector_index_finds_them_by_itself(
    graph: SurrealGraphClient, lanes: _EntitySearchManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exact read after it is slow, so it isn't what a search should depend on."""
    monkeypatch.setattr(lanes, "_vector_walk_exhausted", AsyncMock(return_value=True))
    # The embedded engine can't narrow during the walk, so there only a few others fit in.
    await _crowd(graph, 3 if graph.is_embedded else CROWD)

    found = await lanes._vector_search(query=ASKED, entity_types=None, limit=5, rows=HERS)

    assert _ids(found) == MINE


@pytest.mark.parametrize(
    ("query", "vectors"),
    [
        (ASKED, True),
        (ASKED, False),
        ('"walrus ledger" and "harbour crane"', False),
        # No index has these words. What is left is to look into the latest entries.
        ("alrus ledge", False),
    ],
    ids=["words and vectors", "words", "phrases", "parts of words"],
)
async def test_a_search_returns_nothing_else(
    graph: SurrealGraphClient, lanes: _EntitySearchManager, query: str, vectors: bool
) -> None:
    if not vectors:
        lanes._embedding_provider = None
    await _crowd(graph)

    # Too few places for all five, so that a lane that adds one more is seen as well.
    found = _ids(await lanes.search(query=query, limit=2, rows=HERS))

    assert found
    assert found <= MINE


async def test_an_exact_name_is_looked_for_among_those_that_count(
    graph: SurrealGraphClient, lanes: _EntitySearchManager
) -> None:
    await _crowd(graph, name="Walrus Ledger")
    await _put(graph, [_row("the-one", "proj-p", 0.6, name="Walrus Ledger")])

    found = await lanes.search_exact_name("Walrus Ledger", limit=5, rows=HERS)

    assert _ids(found) == {"the-one"}


async def test_automatic_links_skip_what_only_others_can_open(
    graph: SurrealGraphClient, lanes: _EntitySearchManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new entry is linked across projects, but not to somebody's private notes."""
    monkeypatch.setattr(graph_entity_search, "_bounded_similarity_score", lambda *_: 0.9)
    entry = _row("new", "proj-r", 0.0, entity_type="decision", created_by="alice")
    entry["attributes"] |= {"principal_id": "alice", "scope_key": "proj-r"}
    await _put(graph, [entry])
    await _crowd(graph, attributes={"memory_scope": "private", "principal_id": "bob"})
    manager = EntityManager(
        graph, group_id=graph.group_id, embedding_provider=lanes._embedding_provider
    )

    links = await helpers._auto_discover_links(
        entity_manager=manager,
        title=ASKED,
        content="",
        technologies=[],
        category=None,
        exclude_id="new",
        threshold=0.0,
    )

    assert {linked for linked, _score in links} == MINE


async def test_a_team_entry_is_linked_to_what_its_team_has(
    graph: SurrealGraphClient, lanes: _EntitySearchManager
) -> None:
    ours, theirs = (
        {"memory_scope": "team", "scope_key": team, "principal_id": "bob"}
        for team in ("team-a", "team-b")
    )
    entry = _row("new", "proj-r", 0.0, created_by="alice")
    entry["attributes"] |= {**ours, "principal_id": "alice"}
    await _put(
        graph,
        [
            entry,
            _row("ours", "proj-q", 1.0, attributes=ours),
            _row("theirs", "proj-q", 1.0, attributes=theirs),
        ],
    )

    rows = rows_open_to_writer(await lanes.get("new"))

    assert _ids(await lanes._vector_search(query=ASKED, entity_types=None, limit=9, rows=rows)) == {
        "new",
        "ours",
        *MINE,
    }


def _named(number: int, name: str) -> tuple[Entity, float]:
    copy = {"category": DRAWN_NAME_CATEGORY} if name == ASKED else {}
    entity = Entity(id=f"{name}-{number}", name=name, entity_type=EntityType.TOPIC, metadata=copy)
    return entity, 0.9


async def test_when_copies_of_a_name_make_way_the_rows_stay_the_same_ones() -> None:
    """Copies of a name can fill a search. It then reads again without them."""
    asked: list[RowFilter] = []

    async def search(*, limit: int, rows: RowFilter, **_: Any) -> list[tuple[Entity, float]]:
        asked.append(rows)
        names = [ASKED] * limit if len(asked) == 1 else [f"Note {n}" for n in range(limit)]
        return [_named(number, name) for number, name in enumerate(names)]

    attempt = await _vector_search_attempt(
        ASKED, SimpleNamespace(search=search), limit=4, rows=HERS
    )

    assert [rows.params for rows in asked] == [HERS.params] * 2
    assert HERS.where in asked[1].where
    names = [entity.name for entity, _score in attempt.results]
    assert names == [ASKED, "Note 0", "Note 1", "Note 2", ASKED, ASKED, ASKED]


async def test_copies_make_way_whatever_the_words_in_them_are_worth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """They hold the very words that were asked for, so they gain most from those."""
    found = [_named(1, ASKED), _named(2, ASKED), _named(3, "Harbour crane")]

    async def pass_all(results: list[tuple[Entity, float]], **_: Any) -> tuple[Any, Any]:
        return results, {"lifecycle_gate": {}}

    monkeypatch.setattr(hybrid, "_apply_current_entity_gate", pass_all)

    result = await hybrid_search(
        ASKED,
        client=None,
        entity_manager=SimpleNamespace(search=AsyncMock(return_value=found)),
        limit=2,
        config=HybridConfig(graph_weight=0),
        group_id="org",
    )

    assert [entity.name for entity, _score in result.results] == [ASKED, "Harbour crane"]


@pytest.mark.parametrize("enhanced", [True, False])
async def test_a_search_says_in_every_read_who_it_is_for(
    monkeypatch: pytest.MonkeyPatch, enhanced: bool
) -> None:
    asked: list[tuple[str, RowFilter]] = []

    async def search(*, entity_types: Any, rows: RowFilter, **_: Any) -> list[Any]:
        asked.append(("typed" if entity_types else "any type", rows))
        return []

    async def search_exact_name(*, rows: RowFilter, **_: Any) -> list[Any]:
        asked.append(("exact name", rows))
        return []

    manager = SimpleNamespace(search=search, search_exact_name=search_exact_name)
    runtime = SimpleNamespace(client=None, entity_manager=manager, relationship_manager=None)
    monkeypatch.setattr(
        "sibyl_core.tools.search.get_graph_runtime", AsyncMock(return_value=runtime)
    )

    await search_everything(
        ASKED,
        types=["pattern"],
        organization_id="org",
        principal_id="alice",
        accessible_projects={"proj-p"},
        include_documents=False,
        include_raw_memory=False,
        use_enhanced=enhanced,
    )

    # Hybrid search looks for entries to link to as well, and those are of any type.
    links = ["any type"] if enhanced else []
    assert [read for read, _rows in asked] == ["typed", *links, "exact name", "any type"]
    assert {(rows.where, str(rows.params)) for _read, rows in asked} == {
        (HERS.where, str(HERS.params))
    }
