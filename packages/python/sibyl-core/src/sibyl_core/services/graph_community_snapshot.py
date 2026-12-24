"""Cached graph snapshots and reader-scoped visibility."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterator, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import structlog

from sibyl_core.models.entities import Entity, Relationship
from sibyl_core.services.graph_cache_invalidation import (
    graph_generation,
    register_invalidation_listener,
)
from sibyl_core.services.graph_community_managers import (
    _list_all_entities,
    _list_all_relationships,
)
from sibyl_core.services.graph_community_models import GraphSnapshot
from sibyl_core.services.graph_compute import compute_rows, graph_build, off_loop
from sibyl_core.services.graph_proof import ProvenGraph, refresh_proven_graph
from sibyl_core.services.graph_visibility import graph_row_read_allowed

log = structlog.get_logger()

type _ReaderCacheKey = tuple[
    str, tuple[str, ...], tuple[str, ...] | None, tuple[str, ...], tuple[str, ...]
]
type _SnapshotKey = tuple[str, int | None, int | None]
type _VisibleSnapshotKey = tuple[str, int | None, int | None, _ReaderCacheKey]
type _VisibleLoadKey = tuple[ProvenGraph, _VisibleSnapshotKey]


class BoundedTTLCache[K, V](MutableMapping[K, V]):
    """Insertion-ordered mapping that evicts by size and by age.

    Every graph cache holds whole-organization material keyed per reader,
    per filter or per caps, so an unbounded dict grows with every distinct
    reader for the life of the process. Reads refresh an entry's recency and
    refuse one older than the TTL; writes sweep expired entries and then
    evict the least recently used until the bound holds. Each cache keeps
    its own age check on the stamp it stores, so the TTL here is the memory
    bound, not the freshness rule.
    """

    def __init__(self, *, maxsize: int, ttl: timedelta) -> None:
        self.maxsize = max(int(maxsize), 1)
        self.ttl = ttl.total_seconds()
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()

    def _expired(self, stamp: float) -> bool:
        return time.monotonic() - stamp >= self.ttl

    def __getitem__(self, key: K) -> V:
        stamp, value = self._entries[key]
        if self._expired(stamp):
            del self._entries[key]
            raise KeyError(key)
        self._entries.move_to_end(key)
        return value

    def __setitem__(self, key: K, value: V) -> None:
        self._entries[key] = (time.monotonic(), value)
        self._entries.move_to_end(key)
        for stale in [key for key, (stamp, _) in self._entries.items() if self._expired(stamp)]:
            del self._entries[stale]
        while len(self._entries) > self.maxsize:
            self._entries.popitem(last=False)

    def __delitem__(self, key: K) -> None:
        del self._entries[key]

    def __iter__(self) -> Iterator[K]:
        return iter(list(self._entries))

    def __len__(self) -> int:
        return len(self._entries)

    def copy(self) -> dict[K, V]:
        return {key: value for key, (_, value) in self._entries.items()}


GRAPH_SNAPSHOT_CACHE_TTL = timedelta(minutes=5)
GRAPH_SNAPSHOT_CACHE_SIZE = 16
GRAPH_SNAPSHOT_CACHE: BoundedTTLCache[_SnapshotKey, tuple[datetime, GraphSnapshot]] = (
    BoundedTTLCache(maxsize=GRAPH_SNAPSHOT_CACHE_SIZE, ttl=GRAPH_SNAPSHOT_CACHE_TTL)
)
GRAPH_SNAPSHOT_LOADS: dict[_SnapshotKey, asyncio.Task[GraphSnapshot]] = {}
_GRAPH_SNAPSHOT_WAITERS: dict[asyncio.Task[GraphSnapshot], int] = {}


@dataclass(frozen=True, slots=True)
class HeldProof:
    """A proven graph, and what was known when its digests were read."""

    generation: int
    checked_at: datetime
    graph: ProvenGraph


# One proven graph per organization, shared by its readers. A write does not
# drop it: the write moves the organization's generation, and the next reader
# brings the held graph up to date by what changed. GRAPH_SNAPSHOT_CACHE_TTL
# bounds how long an entry answers without asking the store at all, which
# covers writes no generation announces. The TTL here only frees the memory of
# an organization nobody has looked at for a day.
GRAPH_PROOF_CACHE_SIZE = 8
GRAPH_PROOF_CACHE_TTL = timedelta(hours=24)
GRAPH_PROOF_CACHE: BoundedTTLCache[str, HeldProof] = BoundedTTLCache(
    maxsize=GRAPH_PROOF_CACHE_SIZE, ttl=GRAPH_PROOF_CACHE_TTL
)
GRAPH_PROOF_LOADS: dict[str, asyncio.Task[HeldProof]] = {}
_GRAPH_PROOF_WAITERS: dict[asyncio.Task[HeldProof], int] = {}

# What one reader may see of a proven graph. An entry names the graph it was
# drawn from and answers only while that same graph is the current one.
GRAPH_VISIBLE_SNAPSHOT_CACHE_SIZE = 64
GRAPH_VISIBLE_SNAPSHOT_CACHE: BoundedTTLCache[
    _VisibleSnapshotKey, tuple[ProvenGraph, GraphSnapshot]
] = BoundedTTLCache(maxsize=GRAPH_VISIBLE_SNAPSHOT_CACHE_SIZE, ttl=GRAPH_SNAPSHOT_CACHE_TTL)
GRAPH_VISIBLE_SNAPSHOT_LOADS: dict[_VisibleLoadKey, asyncio.Task[GraphSnapshot]] = {}
_GRAPH_VISIBLE_SNAPSHOT_WAITERS: dict[asyncio.Task[GraphSnapshot], int] = {}


def _drop_organization_entries(organization_id: str) -> None:
    for key in [key for key in GRAPH_SNAPSHOT_CACHE if key[0] == organization_id]:
        GRAPH_SNAPSHOT_CACHE.pop(key, None)


register_invalidation_listener(_drop_organization_entries)


async def _shared_load[K, T](
    loads: dict[K, asyncio.Task[T]],
    waiters: dict[asyncio.Task[T], int],
    key: K,
    start: Callable[[], Coroutine[Any, Any, T]],
    *,
    event: str,
    organization_id: str,
) -> T:
    """Join the in-flight load for a key, or start it, as one of its peer waiters."""
    task = loads.get(key)
    # A finished load stays listed until its last waiter has run. Joining it
    # would hand back the same answer without yielding, so a caller that asks
    # again because the answer is too old would never let that waiter run.
    if task is not None and not task.done():
        log.debug(f"{event}_joined", org_id=organization_id)
    else:
        task = asyncio.create_task(start())
        loads[key] = task

    waiters[task] = waiters.get(task, 0) + 1
    try:
        # Every caller is a peer waiter. Shielding prevents one cancelled
        # request from deciding the lifetime of work another request needs.
        return await asyncio.shield(task)
    finally:
        remaining = waiters[task] - 1
        if remaining > 0:
            waiters[task] = remaining
        else:
            waiters.pop(task, None)
            if loads.get(key) is task:
                loads.pop(key, None)
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    log.debug(
                        f"{event}_cancelled_loader_failed",
                        org_id=organization_id,
                        error=str(error),
                    )


def _fresh_snapshot(cached: tuple[datetime, GraphSnapshot] | None) -> GraphSnapshot | None:
    if cached is None:
        return None
    cached_at, snapshot = cached
    if datetime.now(UTC) - cached_at < GRAPH_SNAPSHOT_CACHE_TTL:
        return snapshot
    return None


async def _get_graph_snapshot(
    client: Any,
    organization_id: str,
    *,
    max_entities: int | None = None,
    max_relationships: int | None = None,
) -> GraphSnapshot:
    cache_key = (organization_id, max_entities, max_relationships)
    snapshot = _fresh_snapshot(GRAPH_SNAPSHOT_CACHE.get(cache_key))
    if snapshot is not None:
        log.debug(
            "graph_snapshot_cache_hit",
            org_id=organization_id,
            max_entities=max_entities,
            max_relationships=max_relationships,
        )
        return snapshot

    return await _shared_load(
        GRAPH_SNAPSHOT_LOADS,
        _GRAPH_SNAPSHOT_WAITERS,
        cache_key,
        lambda: _load_graph_snapshot(
            client,
            organization_id,
            max_entities=max_entities,
            max_relationships=max_relationships,
        ),
        event="graph_snapshot_load",
        organization_id=organization_id,
    )


@graph_build
async def _load_graph_snapshot(
    client: Any,
    organization_id: str,
    *,
    max_entities: int | None,
    max_relationships: int | None,
) -> GraphSnapshot:
    generation = graph_generation(organization_id)
    entities, relationships = await asyncio.gather(
        _list_all_entities(
            client,
            organization_id,
            batch_size=max_entities or 1000,
            max_items=max_entities,
        ),
        _list_all_relationships(
            client,
            organization_id,
            batch_size=max_relationships or 1000,
            max_items=max_relationships,
        ),
    )
    snapshot = await compute_rows(
        len(entities) + len(relationships), _enumerated_snapshot, entities, relationships
    )
    entities = snapshot.entities
    if graph_generation(organization_id) != generation:
        # A write landed while the pages were read. The callers that waited
        # get this snapshot; the next one re-enumerates.
        log.info("graph_snapshot_stale_after_load", org_id=organization_id)
        return snapshot
    GRAPH_SNAPSHOT_CACHE[(organization_id, max_entities, max_relationships)] = (
        datetime.now(UTC),
        snapshot,
    )
    log.info(
        "graph_snapshot_cache_updated",
        org_id=organization_id,
        entity_count=len(entities),
        relationship_count=len(relationships),
        max_entities=max_entities,
        max_relationships=max_relationships,
    )
    return snapshot


def _enumerated_snapshot(
    entities: list[Entity], relationships: list[Relationship]
) -> GraphSnapshot:
    # Enumerated rows are already body-free by projection; compacting here
    # keeps that true for any loader, since every reader snapshot of this
    # organization will reference these same objects.
    entities = [_compact_entity(entity) for entity in entities]
    return GraphSnapshot(
        entities=entities,
        relationships=relationships,
        entity_by_id=_entity_index(entities),
    )


def _entity_index(entities: list[Entity]) -> dict[str, Entity]:
    return {entity.id: entity for entity in entities if entity.id}


def _reader_cache_key(
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
) -> _ReaderCacheKey:
    """Identity component for every cache holding reader-visible graph rows.

    Detection input, cluster summaries and rendered levels of detail are all
    derived from a filtered snapshot, so an org-only key would serve one
    reader's allowed set to the next reader who asks.
    """
    return (
        str(principal_id or ""),
        tuple(sorted(str(project_id) for project_id in accessible_projects or ())),
        None
        if allowed_memory_scope_keys is None
        else tuple(sorted(str(key) for key in allowed_memory_scope_keys)),
        tuple(sorted(str(key) for key in accessible_teams or ())),
        tuple(sorted(str(key) for key in accessible_delegations or ())),
    )


async def _get_proven_graph(client: Any, organization_id: str) -> ProvenGraph:
    """The organization's proven graph, no older than the moment of asking.

    A refresh already in flight may have read its digests before a write this
    caller has to see, so joining one is not enough: the answer is checked
    against the generation the caller arrived at.
    """
    needed = graph_generation(organization_id)
    held = GRAPH_PROOF_CACHE.get(organization_id)
    if (
        held is not None
        and held.generation == needed
        and datetime.now(UTC) - held.checked_at < GRAPH_SNAPSHOT_CACHE_TTL
    ):
        return held.graph
    while True:
        held = await _shared_load(
            GRAPH_PROOF_LOADS,
            _GRAPH_PROOF_WAITERS,
            organization_id,
            lambda: _refresh_held_proof(client, organization_id),
            event="graph_proof_load",
            organization_id=organization_id,
        )
        if held.generation >= needed:
            return held.graph


@graph_build
async def _refresh_held_proof(client: Any, organization_id: str) -> HeldProof:
    held = GRAPH_PROOF_CACHE.get(organization_id)
    graph = held.graph if held is not None else ProvenGraph(organization_id)
    # Reading a whole graph for the first time takes seconds, so a second pass
    # picks up what was written, hidden or deleted meanwhile.
    for _ in range(1 if held is not None else 2):
        generation = graph_generation(organization_id)
        checked_at = datetime.now(UTC)
        graph = await refresh_proven_graph(client, graph)
    held = HeldProof(generation, checked_at, graph)
    GRAPH_PROOF_CACHE[organization_id] = held
    # A view keeps the whole graph it was drawn from in memory.
    for key, (drawn_from, _) in GRAPH_VISIBLE_SNAPSHOT_CACHE.copy().items():
        if key[0] == organization_id and drawn_from is not graph:
            GRAPH_VISIBLE_SNAPSHOT_CACHE.pop(key, None)
    return held


async def _get_visible_graph_snapshot(
    client: Any,
    organization_id: str,
    *,
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
    max_entities: int | None = None,
    max_relationships: int | None = None,
) -> GraphSnapshot:
    """Reduce the proven graph to the rows this reader is authorized to see.

    The scope predicate is expressible in SurrealQL against the flexible
    attributes object, but pushing it down would restate a policy whose
    branches (owner as principal_id or scope_key, unrecognized scopes denied,
    team and delegated scopes require persisted reader grants) already
    live in memory_metadata_read_allowed. Two implementations in two languages
    is the drift this filter exists to prevent, so the graph loads whole and
    is narrowed here, once, through the shared rule.
    """
    graph = await _get_proven_graph(client, organization_id)
    cache_key: _VisibleSnapshotKey = (
        organization_id,
        max_entities,
        max_relationships,
        _reader_cache_key(
            principal_id,
            accessible_projects,
            allowed_memory_scope_keys,
            accessible_teams,
            accessible_delegations,
        ),
    )
    cached = GRAPH_VISIBLE_SNAPSHOT_CACHE.get(cache_key)
    if cached is not None and cached[0] is graph:
        log.debug("graph_visible_snapshot_cache_hit", org_id=organization_id)
        return cached[1]

    visible = partial(
        graph_row_read_allowed,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )

    @graph_build
    async def draw() -> GraphSnapshot:
        snapshot = await off_loop(
            graph.reader_view,
            visible,
            max_entities=max_entities,
            max_relationships=max_relationships,
        )
        held = GRAPH_PROOF_CACHE.get(organization_id)
        if held is not None and held.graph is graph:
            GRAPH_VISIBLE_SNAPSHOT_CACHE[cache_key] = (graph, snapshot)
        log.info(
            "graph_visible_snapshot_cache_updated",
            org_id=organization_id,
            entity_count=len(snapshot.entities),
            relationship_count=len(snapshot.relationships),
        )
        return snapshot

    return await _shared_load(
        GRAPH_VISIBLE_SNAPSHOT_LOADS,
        _GRAPH_VISIBLE_SNAPSHOT_WAITERS,
        (graph, cache_key),
        draw,
        event="graph_visible_snapshot_load",
        organization_id=organization_id,
    )


# Body text and vectors never reach a rendered node.
_BODY_METADATA_KEYS = frozenset({"content", "embedding", "name_embedding", "fact_embedding"})


def _compact_entity(entity: Entity) -> Entity:
    update: dict[str, Any] = {}
    if entity.content:
        update["content"] = ""
    if entity.embedding is not None:
        update["embedding"] = None
    if _BODY_METADATA_KEYS & entity.metadata.keys():
        update["metadata"] = {
            key: value for key, value in entity.metadata.items() if key not in _BODY_METADATA_KEYS
        }
    return entity.model_copy(update=update) if update else entity


def _snapshot_fingerprint(snapshot: GraphSnapshot) -> str:
    """Bind derived cache values to their current, authorized input content.

    Computed once per snapshot object and remembered on it: a snapshot's rows
    never change after it is built, and the derived caches ask on every call.
    """
    if snapshot.fingerprint is not None:
        return snapshot.fingerprint
    payload = {
        "entities": [
            entity.model_dump(mode="json", exclude={"embedding"})
            for entity in sorted(snapshot.entities, key=lambda entity: entity.id)
        ],
        "relationships": [
            relationship.model_dump(mode="json", exclude={"embedding"})
            for relationship in sorted(
                snapshot.relationships, key=lambda relationship: relationship.id
            )
        ],
    }
    snapshot.fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return snapshot.fingerprint
