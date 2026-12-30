"""Graph caches hold a bounded number of compact entries."""

from __future__ import annotations

from datetime import timedelta

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_community_snapshot as snapshots
from sibyl_core.services.graph_community_snapshot import BoundedTTLCache
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime


def test_cache_evicts_least_recently_used_beyond_its_bound() -> None:
    cache: BoundedTTLCache[str, int] = BoundedTTLCache(maxsize=3, ttl=timedelta(minutes=5))
    for index in range(3):
        cache[f"key-{index}"] = index
    assert cache["key-0"] == 0

    cache["key-3"] = 3

    assert len(cache) == 3
    assert set(cache) == {"key-0", "key-2", "key-3"}
    assert "key-1" not in cache


def test_cache_sweeps_expired_entries_on_write_and_refuses_them_on_read(monkeypatch) -> None:
    cache: BoundedTTLCache[str, int] = BoundedTTLCache(maxsize=10, ttl=timedelta(seconds=30))
    clock = {"now": 1000.0}
    monkeypatch.setattr(snapshots.time, "monotonic", lambda: clock["now"])
    cache["old"] = 1
    clock["now"] += 31
    assert "old" not in cache
    cache["old"] = 1
    clock["now"] += 31
    cache["new"] = 2

    assert set(cache) == {"new"}
    assert cache.copy() == {"new": 2}


def test_an_expired_entry_does_not_stand_in_the_way_of_the_others(monkeypatch) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(snapshots.time, "monotonic", lambda: clock["now"])

    def filled() -> BoundedTTLCache[str, int]:
        cache: BoundedTTLCache[str, int] = BoundedTTLCache(maxsize=10, ttl=timedelta(seconds=30))
        cache["old"] = 1
        clock["now"] += 20
        cache["new"] = 2
        cache["newer"] = 3
        clock["now"] += 20
        return cache

    assert len(filled()) == 2
    assert dict(filled().items()) == {"new": 2, "newer": 3}
    assert list(filled().values()) == [2, 3]
    assert filled().popitem() == ("new", 2)

    cache = filled()
    cache.clear()
    assert cache.copy() == {}


@pytest.mark.parametrize(
    ("cache", "size"),
    [
        (snapshots.GRAPH_PROOF_CACHE, snapshots.GRAPH_PROOF_CACHE_SIZE),
        (snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE, snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE_SIZE),
    ],
)
def test_module_caches_are_bounded(cache, size) -> None:
    assert isinstance(cache, BoundedTTLCache)
    assert cache.maxsize == size


async def test_held_rows_carry_no_bodies_or_vectors_and_are_shared(runtime, content_store) -> None:
    snapshots.GRAPH_PROOF_CACHE.clear()
    snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.clear()
    org = runtime.client.group_id
    await runtime.entity_manager.create_direct(
        Entity(
            id="fat",
            name="Fat node",
            entity_type=EntityType.TOPIC,
            organization_id=org,
            content="a very long body " * 100,
            embedding=[0.25] * 1024,
            metadata={"summary": "kept", "project_id": "project_a"},
        )
    )

    visible = await snapshots._get_visible_graph_snapshot(
        runtime.client, org, principal_id="user_a", accessible_projects={"project_a"}
    )

    cached = visible.entity_by_id["fat"]
    assert "very long body" not in cached.model_dump_json()
    assert cached.embedding is None
    assert cached.metadata["summary"] == "kept"
    assert not {"content", "embedding", "name_embedding"} & cached.metadata.keys()
    assert cached.name == "Fat node"
    assert visible.fingerprint is not None
    # A second reader shares the proven graph's row objects rather than copies.
    other = await snapshots._get_visible_graph_snapshot(
        runtime.client, org, principal_id="user_b", accessible_projects={"project_a"}
    )
    assert other is not visible
    assert other.entity_by_id["fat"] is cached
    held = snapshots.GRAPH_PROOF_CACHE[org]
    assert held.graph.entities["fat"] is cached
    assert {id(view) for _, view in snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.values()} == {
        id(visible),
        id(other),
    }
