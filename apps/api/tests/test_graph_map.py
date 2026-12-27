"""GET /graph/map answers with a reader's own view of the graph and nothing else.

Requests cross routing, the reader's scope and the real view rules. Only the
stored rows, the member list and the reader's project grants are supplied.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sibyl.api.routes import entity_policy, graph as graph_routes
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_org_role,
    get_current_organization,
    get_current_user,
)
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import graph_community_snapshot as snapshots
from sibyl_core.services.graph_cache_invalidation import invalidate_graph_caches
from sibyl_core.services.graph_proof import GraphDigests, ProvenGraph

ORG_ID = UUID("00000000-0000-0000-0000-000000000222")
ADA = UUID("00000000-0000-0000-0000-0000000000a1")
BEN = UUID("00000000-0000-0000-0000-0000000000b2")
FORMER = UUID("00000000-0000-0000-0000-0000000000f6")
BORN = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
COLUMNS = ("ids", "names", "kind", "project", "person", "born", "recalled")


def _item(
    identifier: str, entity_type: EntityType, *, created_by: UUID | None = None, **metadata: Any
) -> Entity:
    return Entity(
        id=identifier,
        name=f"Name of {identifier}",
        entity_type=entity_type,
        organization_id=str(ORG_ID),
        created_by=str(created_by) if created_by else None,
        created_at=BORN,
        metadata=metadata,
    )


def _link(identifier: str, source: str, target: str, **metadata: Any) -> Relationship:
    return Relationship(
        id=identifier,
        source_id=source,
        target_id=target,
        relationship_type=RelationshipType.RELATED_TO,
        metadata=metadata,
    )


def _private(owner: UUID) -> dict[str, str]:
    return {"memory_scope": "private", "principal_id": str(owner)}


ITEMS = [
    _item("open", EntityType.PROJECT, created_by=ADA),
    _item("closed", EntityType.PROJECT, created_by=BEN),
    _item("open-task", EntityType.TASK, created_by=ADA, project_id="open"),
    _item("closed-task", EntityType.TASK, created_by=BEN, project_id="closed"),
    _item("ben-diary", EntityType.NOTE, created_by=BEN, **_private(BEN)),
    _item("ada-diary", EntityType.NOTE, **_private(ADA)),
    _item("ada-topic", EntityType.TOPIC, **_private(ADA)),
    _item("old-note", EntityType.NOTE, created_by=FORMER, project_id="open"),
    _item("lost-task", EntityType.TASK, project_id="deleted"),
    _item("passage", EntityType.PASSAGE, parent_entity_id="old-note", project_id="open"),
]
LINKS = [
    _link("task-topic", "open-task", "ada-topic"),
    _link("topic-task", "ada-topic", "open-task"),
    _link("note-topic", "old-note", "ada-topic"),
    _link("note-itself", "old-note", "old-note"),
    _link("passage-note", "passage", "old-note"),
    _link("to-closed", "old-note", "closed-task"),
    _link("to-diary", "open-task", "ben-diary"),
    _link("ben-says", "open-task", "old-note", **_private(BEN)),
]


@dataclass
class World:
    """What is stored, who is in the organization, and what each may open."""

    items: list[Entity] = field(default_factory=lambda: list(ITEMS))
    links: list[Relationship] = field(default_factory=lambda: list(LINKS))
    names: dict[UUID, str] = field(default_factory=lambda: {ADA: "Ada", BEN: "Ben"})
    projects: dict[UUID, set[str]] = field(
        default_factory=lambda: {ADA: {"open", "deleted"}, BEN: {"open", "closed"}}
    )
    recalled: dict[str, int] = field(default_factory=lambda: {"open-task": 7})
    version: int = 0
    reader: UUID = ADA
    client: TestClient = field(init=False)
    _drawn: tuple[int, ProvenGraph] | None = None

    def changed(self) -> None:
        self.version += 1
        invalidate_graph_caches(str(ORG_ID), announce=False)

    async def refresh(self, _client: Any, held: ProvenGraph) -> ProvenGraph:
        if self._drawn is None or self._drawn[0] != self.version:
            self._drawn = (
                self.version,
                ProvenGraph(
                    held.organization_id,
                    digests=GraphDigests(
                        entities={row.id: row.model_dump_json() for row in self.items},
                        relationships={row.id: row.model_dump_json() for row in self.links},
                        recalled=dict(self.recalled),
                    ),
                    entities={row.id: row for row in self.items},
                    relationships={row.id: row for row in self.links},
                ),
            )
        return self._drawn[1]

    def get(self, **headers: str) -> httpx.Response:
        return self.client.get("/graph/map", headers={"accept-encoding": "identity", **headers})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    world = World()
    organization = AuthOrganization(id=ORG_ID, name="Example", slug="example")

    def user() -> AuthUser:
        return AuthUser(id=world.reader, email="reader@example.test")

    async def runtime(_group_id: str) -> SimpleNamespace:
        return SimpleNamespace(client=object())

    async def projects(ctx: AuthContext) -> set[str]:
        return world.projects[ctx.user.id]

    async def members(*, slug: str, actor_id: UUID) -> list[dict[str, Any]]:
        assert (slug, actor_id) == ("example", world.reader)
        return [
            {"user": {"id": str(identifier), "name": name}, "role": "member"}
            for identifier, name in world.names.items()
        ]

    monkeypatch.setattr(graph_routes, "get_entity_graph_runtime", runtime)
    monkeypatch.setattr(entity_policy, "list_accessible_project_graph_ids", projects)
    monkeypatch.setattr(graph_routes.organization_runtime, "list_org_members", members)
    monkeypatch.setattr(snapshots, "refresh_proven_graph", world.refresh)
    snapshots.GRAPH_PROOF_CACHE.clear()
    snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.clear()
    app = FastAPI()
    app.include_router(graph_routes.router)
    app.dependency_overrides[get_current_organization] = lambda: organization
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_current_org_role] = lambda: OrganizationRole.MEMBER
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user=user(), organization=organization, org_role=OrganizationRole.MEMBER
    )
    with TestClient(app) as client:
        world.client = client
        yield world
    snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.clear()


def _rows(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The answer the way the page reads it: one record per item, names resolved."""
    assert len({len(body[column]) for column in COLUMNS}) == 1

    def named(legend: str, index: int) -> str | None:
        return body[legend][index]["name"] if index >= 0 else None

    return {
        identifier: {
            "name": body["names"][at],
            "kind": body["kinds"][body["kind"][at]],
            "project": named("projects", body["project"][at]),
            "person": named("people", body["person"][at]),
            "born": body["born"][at],
            "recalled": body["recalled"][at],
        }
        for at, identifier in enumerate(body["ids"])
    }


def _links(body: dict[str, Any]) -> list[set[str]]:
    ends = [body["ids"][index] for index in body["links"]]
    return [{ends[at], ends[at + 1]} for at in range(0, len(ends), 2)]


def test_map_holds_every_item_the_reader_can_see(world: World) -> None:
    response = world.get()

    assert response.status_code == 200
    rows = _rows(response.json())
    assert set(rows) == {
        "open",
        "open-task",
        "ada-diary",
        "ada-topic",
        "old-note",
        "lost-task",
    }
    assert rows["open-task"] == {
        "name": "Name of open-task",
        "kind": "task",
        "project": "Name of open",
        "person": "Ada",
        "born": int(BORN.timestamp()),
        "recalled": 7,
    }
    # A project is its own home.
    assert rows["open"]["project"] == "Name of open"
    assert rows["ada-topic"]["kind"] == "topic"
    assert rows["ada-topic"]["recalled"] == 0


def test_people_and_projects_are_named_only_when_known(world: World) -> None:
    rows = _rows(world.get().json())

    # Saved in the background, so only the scope stamp names its author.
    assert rows["ada-diary"]["person"] == "Ada"
    # On a derived row the same stamp says whose memory it came from.
    assert rows["ada-topic"]["person"] is None
    assert rows["old-note"]["person"] is None
    assert rows["lost-task"]["project"] is None


def test_nothing_the_reader_may_not_see_is_in_the_answer(world: World) -> None:
    response = world.get()

    # Neither the items nor the project and person only they would name.
    for hidden in ("closed", "ben-diary", "Ben", str(BEN), str(FORMER), "deleted"):
        assert hidden not in response.text
    # Each pair once, and never through a hidden end or a hidden link.
    assert sorted(map(sorted, _links(response.json()))) == [
        ["ada-topic", "old-note"],
        ["ada-topic", "open-task"],
    ]


def test_each_reader_gets_their_own_map(world: World) -> None:
    ada = world.get()
    world.reader = BEN
    ben = world.get(**{"if-none-match": ada.headers["etag"]})

    assert ben.status_code == 200
    rows = _rows(ben.json())
    assert {"closed", "closed-task", "ben-diary"} <= set(rows)
    assert not {"ada-diary", "ada-topic", "lost-task"} & set(rows)
    assert {"open-task", "ben-diary"} in _links(ben.json())
    assert {"open-task", "old-note"} in _links(ben.json())


def test_naming_someone_elses_project_opens_nothing(world: World) -> None:
    """The map takes no filter, and a project in the query is no grant."""
    named = world.client.get("/graph/map?projects=closed&project_ids=closed")

    assert named.status_code == 200
    assert "closed" not in named.text
    assert named.json() == world.get().json()


def test_an_unscoped_item_without_a_project_is_on_its_writers_map_only(world: World) -> None:
    world.items = [
        _item("loose", EntityType.NOTE, created_by=BEN),
        _item("nobodys", EntityType.NOTE),
    ]
    world.links = [_link("between", "loose", "nobodys")]

    assert world.reader == ADA
    assert _rows(world.get().json()) == {}
    world.reader = BEN
    bens = world.get().json()
    assert {name: row["person"] for name, row in _rows(bens).items()} == {"loose": "Ben"}
    assert _links(bens) == []


def test_stats_count_the_view_the_map_was_drawn_from(world: World) -> None:
    drawn = len(world.get().json()["ids"])
    counted = world.client.get("/graph/stats")

    assert counted.status_code == 200
    # Everything on Ada's map, and the passage it leaves out.
    assert counted.json() == {
        "total_nodes": drawn + 1,
        "total_edges": 5,
        "by_type": {"project": 1, "task": 2, "note": 2, "topic": 1, "passage": 1},
    }
    assert len(snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE) == 1

    world.reader = BEN
    others = world.client.get("/graph/stats").json()
    assert others["by_type"] == {"project": 2, "task": 2, "note": 2, "passage": 1}


def test_passages_are_left_out_with_their_links(world: World) -> None:
    body = world.get().json()

    ((_, view),) = snapshots.GRAPH_VISIBLE_SNAPSHOT_CACHE.values()
    assert "passage" in view.entity_by_id, "the reader may see the passage itself"
    assert "passage" not in body["ids"]
    assert "passage" not in body["kinds"]
    assert not any("passage" in pair for pair in _links(body))


@pytest.mark.parametrize("order", [(ADA, BEN), (BEN, ADA)])
def test_readers_with_the_same_projects_never_share_a_map(
    world: World, order: tuple[UUID, UUID]
) -> None:
    """Same organization, role and projects: only their own private rows differ."""
    world.projects = {ADA: {"open"}, BEN: {"open"}}
    own = {ADA: "ada-diary", BEN: "ben-diary"}
    tags: dict[UUID, str] = {}
    # The second round asks again with every view already drawn and cached.
    for reader, other in (order, order[::-1]) * 2:
        world.reader = reader
        response = world.get(**{"if-none-match": tags.get(other, '"none"')})
        assert response.status_code == 200
        assert own[reader] in response.json()["ids"]
        assert own[other] not in response.text
        tags[reader] = response.headers["etag"]
        assert world.get(**{"if-none-match": tags[reader]}).status_code == 304
    assert tags[ADA] != tags[BEN]


def test_readers_who_see_the_same_rows_still_hold_their_own_tag(world: World) -> None:
    world.projects = {ADA: {"open"}, BEN: {"open"}}
    world.items = [row for row in world.items if "memory_scope" not in row.metadata]
    world.links = [row for row in world.links if "memory_scope" not in row.metadata]
    ada = world.get()
    world.reader = BEN
    ben = world.get(**{"if-none-match": ada.headers["etag"]})

    assert ben.status_code == 200
    assert ben.json() == ada.json()
    assert ben.headers["etag"] != ada.headers["etag"]


def test_an_unchanged_map_answers_304_without_drawing_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = world.get()
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, no-cache"
    assert "Authorization" in first.headers["vary"]
    assert "Cookie" in first.headers["vary"]

    def drawn(*_args: Any, **_kwargs: Any) -> bytes:
        raise AssertionError("an unchanged map was drawn again")

    monkeypatch.setattr(graph_routes, "map_body", drawn)
    for held in (etag, etag.removeprefix("W/"), f'"other", {etag}'):
        again = world.get(**{"if-none-match": held})
        assert again.status_code == 304
        assert again.content == b""
        assert again.headers["etag"] == etag


def _new_item(world: World) -> None:
    world.items.append(_item("fresh", EntityType.NOTE, project_id="open"))
    world.changed()


def _item_hidden(world: World) -> None:
    world.items = [
        _item(row.id, row.entity_type, project_id="open", excluded_from_recall=True)
        if row.id == "old-note"
        else row
        for row in world.items
    ]
    world.changed()


def _link_removed(world: World) -> None:
    world.links = [row for row in world.links if row.id != "note-topic"]
    world.changed()


def _project_access_lost(world: World) -> None:
    world.projects[ADA] = {"deleted"}


def _member_renamed(world: World) -> None:
    world.names[ADA] = "Ada L"


@pytest.mark.parametrize(
    "change",
    [_new_item, _item_hidden, _link_removed, _project_access_lost, _member_renamed],
)
def test_a_map_that_changed_is_sent_again(world: World, change: Any) -> None:
    before = world.get()
    change(world)
    after = world.get(**{"if-none-match": before.headers["etag"]})

    assert after.status_code == 200
    assert after.headers["etag"] != before.headers["etag"]
    assert after.json() != before.json()
    if change is _project_access_lost:
        assert "Name of open" not in after.text
    if change is _item_hidden:
        assert "old-note" not in after.text


def test_map_is_gzipped_for_a_caller_that_accepts_it(world: World) -> None:
    plain = world.get()
    assert "content-encoding" not in plain.headers
    with world.client.stream(
        "GET", "/graph/map", headers={"accept-encoding": "gzip, br"}
    ) as response:
        raw = b"".join(response.iter_raw())

    assert response.headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in response.headers["vary"]
    assert json.loads(gzip.decompress(raw)) == plain.json()
