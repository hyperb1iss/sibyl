"""A held graph proof answers for exactly what the store holds now.

Every retirement below is written straight to the store: no revision bump, no
event, no invalidation the proof could lean on. After each one a refresh of
the held proof must draw what a proof built from nothing draws.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import content_client, graph_proof
from sibyl_core.services import graph_cache_invalidation as invalidation
from sibyl_core.services import graph_community_snapshot as snapshots
from sibyl_core.services.graph_community_models import GraphSnapshot
from sibyl_core.services.graph_proof import (
    DIGEST_COLUMNS,
    UNDIGESTED_COLUMNS,
    GraphDigests,
    ProvenGraph,
    refresh_proven_graph,
)
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.surreal_content import remember_raw_memory
from tests.test_graph_derivation_publication import publish, share_plan
from tests.test_synthesis_source_observations import content_store as content_store
from tests.test_synthesis_source_observations import (
    disable_embeddings_and_bind_runtime as disable_embeddings_and_bind_runtime,
)
from tests.test_synthesis_source_observations import runtime as runtime

READER = {"principal_id": "user_a", "accessible_projects": {"project_a"}}
AUTHOR = SourceReadAuthority("user_a", projects=frozenset({"project_a"}))


@pytest.fixture(autouse=True)
def author_access(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What the author of every publication below may read, changeable mid-test."""
    access: dict[str, Any] = {"user_a": AUTHOR}

    async def resolve(_organization_id: str, principal_id: str) -> SourceReadAuthority | None:
        granted = access.get(principal_id)
        if isinstance(granted, Exception):
            raise granted
        return granted

    for module in ("graph_derivations", "graph_proof", "operational_relationships"):
        monkeypatch.setattr(
            f"sibyl_core.services.{module}.get_source_authority_resolver", lambda: resolve
        )
    snapshots.GRAPH_PROOF_CACHE.clear()
    snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.clear()
    return access


def view(graph: ProvenGraph, **reader: Any) -> GraphSnapshot:
    who = {**READER, **reader}
    return graph.reader_view(
        ReaderScope(
            user_id=who["principal_id"],
            accessible_projects=who["accessible_projects"],
            memory_grants=None,
        )
    )


def drawn(snapshot: GraphSnapshot) -> tuple[set[str], set[str]]:
    return {row.id for row in snapshot.entities}, {edge.id for edge in snapshot.relationships}


async def store_graph(runtime) -> SimpleNamespace:
    """A capture, the note on it, a passage of that note, and a published memory."""
    organization_id = runtime.client.group_id

    async def remember(source_id: str) -> Any:
        return await remember_raw_memory(
            organization_id=organization_id,
            principal_id="user_a",
            source_id=source_id,
            raw_content=f"Deployment rule {source_id} needs approval from the blue team.",
            embedding_provider=None,
        )

    capture, source = await remember("note-capture"), await remember("shared-source")
    rewrite = await remember("note-rewrite")
    published = await publish(runtime, await share_plan(runtime, source.id))
    assert published.success
    owned = {"memory_scope": "private", "principal_id": "user_a"}
    for entity in (
        Entity(
            id="note",
            name="Note on a capture",
            entity_type=EntityType.NOTE,
            metadata={
                "raw_memory_id": capture.id,
                "source_bindings": {capture.id: 1},
                **owned,
            },
        ),
        Entity(
            id="passage",
            name="Passage of the note",
            entity_type=EntityType.PASSAGE,
            metadata={
                "parent_entity_id": "note",
                "projection_kind": "passage",
                "source_bindings": {capture.id: 1},
                **owned,
            },
        ),
        Entity(
            id="topic",
            name="Plain topic",
            entity_type=EntityType.TOPIC,
            metadata={"project_id": "project_a"},
        ),
        Entity(
            id="task",
            name="Work in project a",
            entity_type=EntityType.TASK,
            metadata={"project_id": "project_a"},
        ),
    ):
        await runtime.entity_manager.create_direct(entity, generate_embedding=False)
    for source_id, target_id in (
        ("note", "topic"),
        ("passage", "note"),
        ("task", "topic"),
        (published.promoted_id, "topic"),
    ):
        await runtime.relationship_manager.create(
            Relationship(
                id=f"{source_id}-to-{target_id}",
                source_id=source_id,
                target_id=target_id,
                relationship_type=RelationshipType.RELATED_TO,
            )
        )

    async def graph_write(statement: str, **params: Any) -> None:
        await runtime.client.execute_query(statement, **params)

    async def content_write(statement: str, **params: Any) -> None:
        async with content_client.surreal_content_client() as content:
            await content.execute_query(statement, **params)

    return SimpleNamespace(
        client=runtime.client,
        organization_id=organization_id,
        capture=capture,
        rewrite=rewrite,
        source=source,
        published=published.promoted_id,
        published_edges={
            f"{published.promoted_id}-to-topic",
            f"rel_{published.promoted_id}_belongs_to_project_a",
        },
        graph_write=graph_write,
        content_write=content_write,
    )


type Retirement = tuple[
    Callable[[SimpleNamespace], Awaitable[None]],
    Callable[[SimpleNamespace], tuple[set[str], set[str]]],
]

RETIREMENTS: dict[str, Retirement] = {
    "a node is deleted": (
        lambda graph: graph.graph_write("DELETE entity WHERE uuid = 'task';"),
        lambda graph: ({"task"}, {"task-to-topic"}),
    ),
    "a node is hidden": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET attributes.excluded_from_recall = true WHERE uuid = 'topic';"
        ),
        lambda graph: (
            {"topic"},
            {"note-to-topic", "task-to-topic", f"{graph.published}-to-topic"},
        ),
    ),
    "a node becomes private to someone else": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET attributes.memory_scope = 'private',"
            " attributes.principal_id = 'user_b' WHERE uuid = 'topic';"
        ),
        lambda graph: (
            {"topic"},
            {"note-to-topic", "task-to-topic", f"{graph.published}-to-topic"},
        ),
    ),
    "a node moves to a project the reader is not in": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET project_id = 'project_b',"
            " attributes.project_id = 'project_b' WHERE uuid = 'task';"
        ),
        lambda graph: ({"task"}, {"task-to-topic"}),
    ),
    "a parent is hidden": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET attributes.review_state = 'archived' WHERE uuid = 'note';"
        ),
        lambda graph: ({"note", "passage"}, {"note-to-topic", "passage-to-note"}),
    ),
    "a parent is saved with another text": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET attributes.raw_memory_id = $id,"
            " attributes.source_bindings = $bindings WHERE uuid = 'note';",
            id=graph.rewrite.id,
            bindings={graph.rewrite.id: 1},
        ),
        lambda graph: ({"passage"}, {"passage-to-note"}),
    ),
    "a parent is deleted": (
        lambda graph: graph.graph_write("DELETE entity WHERE uuid = 'note';"),
        lambda graph: ({"note", "passage"}, {"note-to-topic", "passage-to-note"}),
    ),
    "a capture is hidden": (
        lambda graph: graph.content_write(
            "UPDATE raw_captures SET metadata.excluded_from_recall = true WHERE uuid = $id;",
            id=graph.capture.id,
        ),
        lambda graph: ({"note", "passage"}, {"note-to-topic", "passage-to-note"}),
    ),
    "a capture becomes private to someone else": (
        lambda graph: graph.content_write(
            "UPDATE raw_captures SET principal_id = 'user_b' WHERE uuid = $id;",
            id=graph.capture.id,
        ),
        lambda graph: ({"note", "passage"}, {"note-to-topic", "passage-to-note"}),
    ),
    "a capture is deleted": (
        lambda graph: graph.content_write(
            "DELETE raw_captures WHERE uuid = $id;", id=graph.capture.id
        ),
        lambda graph: ({"note", "passage"}, {"note-to-topic", "passage-to-note"}),
    ),
    "a publication is withdrawn": (
        lambda graph: graph.graph_write(
            "UPDATE memory_derivations SET active = false WHERE target_id = $id;",
            id=graph.published,
        ),
        lambda graph: ({graph.published}, graph.published_edges),
    ),
    "a publication's body changes under its proof": (
        lambda graph: graph.graph_write(
            "UPDATE entity SET content = 'Skip the approval.' WHERE uuid = $id;",
            id=graph.published,
        ),
        lambda graph: ({graph.published}, graph.published_edges),
    ),
    "the source of a publication is hidden": (
        lambda graph: graph.content_write(
            "UPDATE raw_captures SET metadata.excluded_from_recall = true WHERE uuid = $id;",
            id=graph.source.id,
        ),
        lambda graph: ({graph.published}, graph.published_edges),
    ),
    "the source of a publication is rewritten": (
        lambda graph: graph.content_write(
            "UPDATE raw_captures SET raw_content = 'Ship without approval.' WHERE uuid = $id;",
            id=graph.source.id,
        ),
        lambda graph: ({graph.published}, graph.published_edges),
    ),
    "the source of a publication loses its ledger state": (
        lambda graph: graph.content_write(
            "DELETE source_states WHERE source_id = $id;", id=graph.source.id
        ),
        lambda graph: ({graph.published}, graph.published_edges),
    ),
    "an edge is deleted": (
        lambda graph: graph.graph_write("DELETE relates_to WHERE uuid = 'task-to-topic';"),
        lambda graph: (set(), {"task-to-topic"}),
    ),
    "an edge becomes private to someone else": (
        lambda graph: graph.graph_write(
            "UPDATE relates_to SET attributes.memory_scope = 'private',"
            " attributes.principal_id = 'user_b' WHERE uuid = 'task-to-topic';"
        ),
        lambda graph: (set(), {"task-to-topic"}),
    ),
    "an edge needs a source binding it does not have": (
        lambda graph: graph.graph_write(
            "UPDATE relates_to SET operational_derivation_required = true"
            " WHERE uuid = 'task-to-topic';"
        ),
        lambda graph: (set(), {"task-to-topic"}),
    ),
}


@pytest.mark.parametrize("case", RETIREMENTS)
async def test_refresh_drops_what_a_reader_may_no_longer_see(
    runtime, content_store, case: str
) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    nodes, edges = drawn(view(held))
    write, retired = RETIREMENTS[case]
    gone_nodes, gone_edges = retired(graph)
    assert gone_nodes <= nodes, "the reader saw the row before it was retired"
    assert gone_edges <= edges

    await write(graph)
    refreshed = view(await refresh_proven_graph(graph.client, held))

    assert drawn(refreshed) == (nodes - gone_nodes, edges - gone_edges)
    rebuilt = view(await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id)))
    assert drawn(refreshed) == drawn(rebuilt)
    assert refreshed.fingerprint == rebuilt.fingerprint
    # A view drawn before the write still answers for its own moment only.
    assert drawn(view(held)) == (nodes, edges)


async def test_refresh_shows_a_row_again_once_it_is_restored(runtime, content_store) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    whole = drawn(view(held))
    hide = "UPDATE raw_captures SET metadata.excluded_from_recall = $hidden WHERE uuid = $id;"
    await graph.content_write(hide, hidden=True, id=graph.capture.id)
    held = await refresh_proven_graph(graph.client, held)
    assert "note" not in drawn(view(held))[0]
    await graph.content_write(hide, hidden=False, id=graph.capture.id)
    held = await refresh_proven_graph(graph.client, held)
    assert drawn(view(held)) == whole


async def test_refresh_drops_what_an_earlier_text_led_to_when_the_later_one_is_deleted(
    runtime, content_store
) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    nodes, edges = whole = drawn(view(held))
    await graph.content_write(
        "UPDATE raw_captures SET metadata.text_replaced_by = $later WHERE uuid = $id;",
        later=graph.rewrite.id,
        id=graph.capture.id,
    )
    held = await refresh_proven_graph(graph.client, held)
    assert drawn(view(held)) == whole
    delete = "UPDATE raw_captures SET deleted_at = $at WHERE uuid = $id;"

    await graph.content_write(delete, at=datetime.now(UTC), id=graph.rewrite.id)
    held = await refresh_proven_graph(graph.client, held)

    assert drawn(view(held)) == (
        nodes - {"note", "passage"},
        edges - {"note-to-topic", "passage-to-note"},
    )
    rebuilt = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    assert drawn(view(held)) == drawn(view(rebuilt))
    await graph.content_write(delete, at=None, id=graph.rewrite.id)
    assert drawn(view(await refresh_proven_graph(graph.client, held))) == whole


async def test_refresh_reads_only_the_rows_that_moved(
    runtime, content_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    read: list[str] = []
    execute = graph.client.execute_query

    async def counted(query: str, **params: Any) -> Any:
        read.extend(
            identifier
            for name, value in params.items()
            if name != "org" and isinstance(value, list)
            for identifier in value
        )
        return await execute(query, **params)

    monkeypatch.setattr(graph.client, "execute_query", counted)
    assert await refresh_proven_graph(graph.client, held) is held
    assert read == []

    await runtime.entity_manager.create_direct(
        Entity(
            id="fresh",
            name="Fresh",
            entity_type=EntityType.TOPIC,
            metadata={"project_id": "project_a"},
        ),
        generate_embedding=False,
    )
    read.clear()
    refreshed = await refresh_proven_graph(graph.client, held)

    assert read == ["fresh"]
    assert drawn(view(refreshed))[0] == drawn(view(held))[0] | {"fresh"}


async def test_a_row_is_held_under_the_digest_it_was_read_with(
    runtime, content_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listed while hidden, read while shown, then hidden again byte for byte."""
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    hide = "UPDATE entity SET attributes.excluded_from_recall = true WHERE uuid = 'task';"
    show = "UPDATE entity UNSET attributes.excluded_from_recall WHERE uuid = 'task';"
    await graph.graph_write(hide)
    execute = graph.client.execute_query
    shown = False

    async def shown_before_the_read(query: str, **params: Any) -> Any:
        nonlocal shown
        if "AS row_digest" in query and not shown:
            shown = True
            await execute(show)
        return await execute(query, **params)

    monkeypatch.setattr(graph.client, "execute_query", shown_before_the_read)
    held = await refresh_proven_graph(graph.client, held)
    assert shown and "task" in drawn(view(held))[0]

    await graph.graph_write(hide)
    held = await refresh_proven_graph(graph.client, held)
    assert "task" not in drawn(view(held))[0]


async def test_a_row_saved_again_before_its_read_moves_to_its_new_place(
    runtime, content_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first refresh lists it as the oldest row and reads it as the newest."""
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    stamp = "UPDATE entity SET updated_at = $at WHERE uuid = 'task';"
    await graph.graph_write(stamp, at=datetime(2001, 1, 1, tzinfo=UTC))
    execute = graph.client.execute_query
    saved = False

    async def saved_before_the_read(query: str, **params: Any) -> Any:
        nonlocal saved
        if "AS row_digest" in query and not saved:
            saved = True
            await execute(stamp, at=datetime(2040, 1, 1, tzinfo=UTC))
        return await execute(query, **params)

    monkeypatch.setattr(graph.client, "execute_query", saved_before_the_read)
    for _ in range(2):
        held = await refresh_proven_graph(graph.client, held)

    assert saved
    assert next(iter(held.digests.entities)) == "task"
    assert await refresh_proven_graph(graph.client, held) is held


async def test_a_row_gone_before_it_was_read_counts_as_new_later(runtime, content_store) -> None:
    rows, digests = await graph_proof._current_rows(
        runtime.client,
        graph_proof._ENTITY_ROWS,
        graph_proof._readable_entity,
        {},
        {},
        {"gone": "listed"},
    )
    assert (rows, digests) == ({}, {})


async def test_recall_counters_do_not_move_a_proof(runtime, content_store) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    counters = "citation_count = 3, retrieval_count = 9, last_recalled_at = $now"
    await graph.graph_write(f"UPDATE entity SET {counters};", now=datetime.now(UTC))
    await graph.content_write(f"UPDATE raw_captures SET {counters};", now=datetime.now(UTC))
    assert await refresh_proven_graph(graph.client, held) is held

    # The next change brings the counts along, for the rows a reader sees.
    await graph.graph_write("DELETE entity WHERE uuid = 'task';")
    moved = view(await refresh_proven_graph(graph.client, held))
    assert moved.recalled == dict.fromkeys(moved.entity_by_id, 9)
    outsider = view(await refresh_proven_graph(graph.client, held), principal_id="user_b")
    assert outsider.recalled.keys() == outsider.entity_by_id.keys() < moved.recalled.keys()


@pytest.mark.parametrize(
    "access", [None, SourceReadAuthority("user_a"), RuntimeError("auth store down")]
)
async def test_an_author_who_lost_access_no_longer_vouches(
    runtime, content_store, author_access, access
) -> None:
    graph = await store_graph(runtime)
    # The source is shared with the author through a project, not owned.
    await graph.content_write(
        "UPDATE raw_captures SET memory_scope = 'project', scope_key = 'project_a',"
        " project_id = 'project_a' WHERE uuid = $id;",
        id=graph.capture.id,
    )
    plan = await share_plan(runtime, graph.capture.id)
    assert (await publish(runtime, plan)).success
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    vouched = held.backed_entities
    assert graph.published in vouched and len(vouched) == 2

    # Nothing in the graph or the content store moves here.
    author_access["user_a"] = access
    withheld = await refresh_proven_graph(graph.client, held)
    assert withheld.backed_entities < vouched
    assert not (vouched - withheld.backed_entities) & drawn(view(withheld))[0]

    author_access["user_a"] = AUTHOR
    restored = await refresh_proven_graph(graph.client, withheld)
    assert restored.backed_entities == vouched


async def test_a_proof_that_failed_once_is_asked_again(
    runtime, content_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await store_graph(runtime)
    prove = graph_proof._publication_verdicts
    monkeypatch.setattr(
        graph_proof,
        "_publication_verdicts",
        AsyncMock(side_effect=lambda _org, rows, **_: dict.fromkeys(rows, False)),
    )
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    assert graph.published not in drawn(view(held))[0]
    monkeypatch.setattr(graph_proof, "_publication_verdicts", prove)
    held = await refresh_proven_graph(graph.client, held)
    assert graph.published in drawn(view(held))[0]


async def test_each_reader_draws_only_their_own_rows(runtime, content_store) -> None:
    graph = await store_graph(runtime)
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    owner, edges = drawn(view(held))
    assert {"note", "passage", "task", graph.published} <= owner
    outsider, outsider_edges = drawn(
        view(held, principal_id="user_b", accessible_projects={"project_b"})
    )
    assert outsider == {"project_b"}
    assert edges and not outsider_edges


async def test_a_view_lists_the_rows_most_recently_changed_first(runtime, content_store) -> None:
    graph = await store_graph(runtime)
    for number, name in enumerate(("oldest", "older", "newer", "newest")):
        await runtime.entity_manager.create_direct(
            Entity(
                id=name,
                name=name,
                entity_type=EntityType.TOPIC,
                metadata={"project_id": "project_a"},
            ),
            generate_embedding=False,
        )
        await graph.graph_write(
            "UPDATE entity SET updated_at = $at WHERE uuid = $id;",
            at=datetime(2031, 1, 1 + number, tzinfo=UTC),
            id=name,
        )
    await graph.graph_write(
        "UPDATE entity SET attributes.memory_scope = 'private',"
        " attributes.principal_id = 'user_b' WHERE uuid = 'newest';"
    )
    held = await refresh_proven_graph(graph.client, ProvenGraph(graph.organization_id))
    shown = view(held)
    assert [row.id for row in shown.entities][:3] == ["newer", "older", "oldest"]
    assert "newest" not in shown.entity_by_id


async def test_first_load_leaves_out_what_was_hidden_while_it_ran(
    runtime, content_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await store_graph(runtime)
    prove = graph_proof._publication_verdicts
    corrected = False

    async def hide_during_the_proof(*args: Any, **kwargs: Any) -> Any:
        nonlocal corrected
        if not corrected:
            corrected = True
            correction = await apply_memory_correction(
                organization_id=graph.organization_id,
                source_id=graph.capture.id,
                principal_id="user_a",
                action="delete",
            )
            assert correction.applied and correction.propagation_complete
        return await prove(*args, **kwargs)

    monkeypatch.setattr(graph_proof, "_publication_verdicts", hide_during_the_proof)
    first = await snapshots._get_visible_graph_snapshot(
        graph.client, graph.organization_id, **READER
    )
    assert corrected
    assert not {"note", "passage"} & set(first.entity_by_id)
    assert "topic" in first.entity_by_id


@pytest.mark.parametrize("late_readers", [1, 2, 5])
async def test_a_reader_never_joins_a_refresh_older_than_their_question(
    monkeypatch: pytest.MonkeyPatch, late_readers: int
) -> None:
    """The write lands while a refresh runs; whoever asks after it must see it."""
    organization_id = "org-join"
    snapshots.GRAPH_PROOF_CACHE.clear()
    stored = {"hidden-later", "kept"}
    release = asyncio.Event()
    refreshes = 0

    async def refresh(_client: Any, _held: ProvenGraph) -> ProvenGraph:
        nonlocal refreshes
        refreshes += 1
        seen = {
            key: Entity(
                id=key,
                name=key,
                entity_type=EntityType.TOPIC,
                metadata={"project_id": "project_a"},
            )
            for key in stored
        }
        await release.wait()
        return ProvenGraph(
            organization_id,
            digests=GraphDigests(entities=dict.fromkeys(seen, "digest")),
            entities=seen,
        )

    asked = 0
    shared_load = snapshots._shared_load

    async def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal asked
        asked += 1
        # A reader that keeps rejoining a finished refresh never yields, so no
        # timeout could end this test.
        assert asked < 100, "a reader spins on a finished refresh"
        return await shared_load(*args, **kwargs)

    monkeypatch.setattr(snapshots, "_shared_load", counted)
    monkeypatch.setattr(snapshots, "refresh_proven_graph", refresh)
    snapshots.GRAPH_PROOF_CACHE[organization_id] = snapshots.HeldProof(
        -1, datetime.now(UTC), ProvenGraph(organization_id)
    )
    load = partial(snapshots._get_visible_graph_snapshot, object(), organization_id, **READER)
    early = asyncio.create_task(load())
    async with asyncio.timeout(5):
        while not refreshes:
            await asyncio.sleep(0)

    stored.discard("hidden-later")
    invalidation.invalidate_graph_caches(organization_id, announce=False)
    late = [asyncio.create_task(load()) for _ in range(late_readers)]
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await early

    for answer in await asyncio.gather(*late):
        assert set(answer.entity_by_id) == {"kept"}
    assert refreshes == 2
    assert snapshots.GRAPH_PROOF_LOADS == {}


@contextmanager
def alarm(seconds: float) -> Iterator[None]:
    """Fail a test whose event loop spins, which no asyncio timeout can end."""

    def expire(*_: Any) -> None:
        raise TimeoutError(f"the event loop did not finish within {seconds} s")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


async def test_readers_are_answered_while_saves_keep_landing(runtime, content_store) -> None:
    """Real refreshes and real saves, in whatever order they fall."""
    graph = await store_graph(runtime)
    saved: set[str] = set()
    writing = 2

    async def writer(number: int) -> None:
        nonlocal writing
        for index in range(40):
            identifier = f"saved-{number}-{index}"
            await runtime.entity_manager.create_direct(
                Entity(
                    id=identifier,
                    name=identifier,
                    entity_type=EntityType.TOPIC,
                    metadata={"project_id": "project_a"},
                ),
                generate_embedding=False,
            )
            saved.add(identifier)
            await asyncio.sleep(0.02)
        writing -= 1

    async def reader(principal_id: str, pause: float) -> int:
        """Ask again after a pause, so readers arrive in the middle of a refresh."""
        answers = 0
        while writing or not answers:
            expected = set(saved)
            answer = await snapshots._get_visible_graph_snapshot(
                graph.client,
                graph.organization_id,
                principal_id=principal_id,
                accessible_projects={"project_a"},
            )
            assert expected <= set(answer.entity_by_id), "a finished save is missing"
            answers += 1
            await asyncio.sleep(pause)
        return answers

    with alarm(30):
        answers = await asyncio.gather(
            *(reader(f"user_{number}", number / 100) for number in range(6)),
            *(writer(number) for number in range(2)),
        )

    assert all(answers[:6])
    assert snapshots.GRAPH_PROOF_LOADS == {}
    assert snapshots._GRAPH_PROOF_WAITERS == {}


def _digests(**tables: Any) -> GraphDigests:
    return GraphDigests(entities={"row": "a"}, entity_associations={"row": "a"}, **tables)


@pytest.mark.parametrize(
    ("before", "now", "asked"),
    [
        (_digests(), _digests(), False),
        (_digests(captures={"other": "a"}), _digests(captures={"other": "b"}), False),
        (_digests(captures={"deep": "a"}), _digests(captures={"deep": "b"}), True),
        (_digests(capture_states={"deep": "a"}), _digests(), True),
        (_digests(), _digests(capture_associations={"deep": "a"}), True),
        # A validation run is not digested, so what rests on one is always asked.
        (
            _digests(validated=frozenset({"deep"})),
            _digests(validated=frozenset({"deep"})),
            True,
        ),
        (_digests(), _digests(reviewed=frozenset({("row", "capture")})), True),
        (_digests(reviewed=frozenset({("row", "capture")})), _digests(), True),
        (
            _digests(reviewed=frozenset({("row", "named")}), captures={"named": "a"}),
            _digests(reviewed=frozenset({("row", "named")}), captures={"named": "b"}),
            True,
        ),
    ],
)
def test_a_yes_stands_until_something_it_was_proven_on_moves(before, now, asked: bool) -> None:
    """`row` was proven on capture `near`, which itself rests on capture `deep`."""
    identity = partial(SourceIdentity, "org")
    near, deep = (identity(SourceKind.RAW_CAPTURE, key) for key in ("near", "deep"))
    row = Entity(id="row", name="row", entity_type=EntityType.NOTE)
    held = ProvenGraph(
        "org",
        digests=before,
        entities={"row": row},
        backed_entities=frozenset({"row"}),
        dependencies={
            identity(SourceKind.GRAPH_ENTITY, "row"): frozenset({near}),
            near: frozenset({deep}),
        },
    )
    entities, _ = graph_proof._unsettled(held, now, {"row": row}, {}, False)
    assert bool(entities) is asked
    assert graph_proof._unsettled(held, now, {"row": row}, {}, True)[0] == {"row": row}


async def test_every_stored_column_is_digested_or_left_out_by_name(runtime, content_store) -> None:
    async with content_client.surreal_content_client() as content:
        stores = (
            (runtime.client, ("entity", "relates_to", "source_states", "memory_derivations")),
            (content, ("raw_captures", "source_states", "memory_derivations")),
        )
    for client, tables in stores:
        database = await client.execute_query("INFO FOR DB;")
        info = database[0] if isinstance(database, list) else database
        for table in tables:
            assert "SCHEMAFULL" in info["tables"][table], table
            rows = await client.execute_query(f"INFO FOR TABLE {table};")
            fields = (rows[0] if isinstance(rows, list) else rows)["fields"]
            stored = {name for name in fields if "*" not in name and "." not in name}
            digested = set(DIGEST_COLUMNS[table])
            assert not digested & UNDIGESTED_COLUMNS[table], table
            assert stored <= digested | UNDIGESTED_COLUMNS[table], table
