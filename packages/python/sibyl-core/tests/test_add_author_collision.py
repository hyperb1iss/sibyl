"""Two authors who write the same title must not overwrite each other.

Entity ids hash type, title, and category, and the write path upserts at the
id, so on a shared server one teammate's memory replaced another's of the
same title and took over its authorship, private memories included. These
run the real `add()` against embedded Surreal and assert the ids each write
lands on. The embedded engine does not apply a replace to an existing row the
way a 3.x server does, so content assertions are limited to rows that only
one write ever touched.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import pytest

import sibyl_core.tools.add as add_module
from sibyl_core.auth.memory_policy import memory_metadata_read_allowed, memory_scope_policy_key
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph import (
    EntityManager,
    GraphRuntime,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.tools.add import add, resolve_write_target
from sibyl_core.tools.helpers import _generate_id

GROUP = "author-collision-org"
ALICE = "user-alice"
BOB = "user-bob"


@pytest.fixture
async def runtime(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[GraphRuntime]:
    client = SurrealGraphClient(group_id=GROUP, url="memory://")
    await client.connect()
    try:
        await prepare_graph_schema(client)
        graph = GraphRuntime(
            client=client,
            entity_manager=EntityManager(client, group_id=GROUP),
            relationship_manager=RelationshipManager(client, group_id=GROUP),
        )

        async def runtime_factory(requested_group_id: str, **_kwargs: Any) -> GraphRuntime:
            assert requested_group_id == GROUP
            return graph

        async def no_auto_links(**_kwargs: Any) -> list[tuple[str, float]]:
            return []

        monkeypatch.setattr(add_module, "get_graph_runtime", runtime_factory)
        monkeypatch.setattr(add_module, "_auto_discover_links", no_auto_links)
        yield graph
    finally:
        await client.close()


async def _write(
    title: str,
    content: str,
    *,
    principal: str | None,
    entity_type: str = "decision",
    scope: str | None = "private",
    project: str | None = None,
    category: str | None = None,
    scope_key: str | None = None,
    **reader: Any,
) -> Any:
    return await add(
        title,
        content,
        entity_type=entity_type,
        category=category,
        metadata={"organization_id": GROUP},
        principal_id=principal,
        memory_scope=scope,
        scope_key=project if scope == "project" else scope_key,
        project=project,
        sync=True,
        generate_embeddings=False,
        check_conflicts=False,
        **reader,
    )


async def test_a_refusal_and_a_broken_write_say_which_they_are(
    runtime: GraphRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = "Use Temporal for workflows"
    homeless = await _write(title, "Its reasoning", principal=ALICE, entity_type="task")
    unreadable = await add(
        title,
        "Its reasoning",
        metadata={"organization_id": GROUP},
        retrieval_keys=["bell\x07"],
        check_conflicts=False,
    )
    monkeypatch.setattr(
        type(runtime.entity_manager),
        "create_direct_bulk_authorized",
        AsyncMock(side_effect=ConnectionError("no close frame received or sent")),
    )
    broken = await _write(title, "Its reasoning", principal=ALICE)

    assert (homeless.success, homeless.failure) == (False, "refused")
    assert (unreadable.success, unreadable.failure) == (False, "refused")
    assert (broken.success, broken.failure) == (False, "unfinished")
    assert broken.message == (
        "The write did not finish. It may already be saved, so look for it before adding it again."
    )


async def _content(graph: GraphRuntime, entity_id: str) -> str:
    return (await graph.entity_manager.get(entity_id)).content


@pytest.mark.asyncio
async def test_a_second_author_gets_their_own_row(runtime: GraphRuntime) -> None:
    first = await _write("Use Temporal for workflows", "Alice's private reasoning", principal=ALICE)
    second = await _write("Use Temporal for workflows", "Bob's private reasoning", principal=BOB)

    assert first.success and second.success
    assert first.id != second.id
    assert await _content(runtime, str(first.id)) == "Alice's private reasoning"
    assert await _content(runtime, str(second.id)) == "Bob's private reasoning"
    alice_row = await runtime.entity_manager.get(str(first.id))
    assert alice_row.metadata.get("principal_id") == ALICE


@pytest.mark.asyncio
async def test_an_author_rewriting_their_title_keeps_their_id(runtime: GraphRuntime) -> None:
    first = await _write("Use Temporal for workflows", "Alice's private reasoning", principal=ALICE)
    second = await _write("Use Temporal for workflows", "Bob's private reasoning", principal=BOB)
    bob_again = await _write("Use Temporal for workflows", "Bob, revised", principal=BOB)
    alice_again = await _write("Use Temporal for workflows", "Alice, revised", principal=ALICE)

    assert bob_again.id == second.id
    assert alice_again.id == first.id
    assert first.id == _generate_id("decision", "Use Temporal for workflows", "general")


@pytest.mark.asyncio
async def test_a_row_with_no_recorded_author_is_not_taken_over(runtime: GraphRuntime) -> None:
    legacy_id = _generate_id("decision", "Legacy decision", "general")
    await runtime.entity_manager.create_direct(
        Entity(
            id=legacy_id,
            entity_type=EntityType.DECISION,
            name="Legacy decision",
            description="written before authors were recorded",
            content="written before authors were recorded",
            metadata={"organization_id": GROUP, "project_id": "project_p"},
        ),
        generate_embedding=False,
    )

    written = await _write(
        "Legacy decision", "Alice's own", principal=ALICE, scope="project", project="project_p"
    )
    again = await _write(
        "Legacy decision",
        "Alice's own, again",
        principal=ALICE,
        scope="project",
        project="project_p",
    )

    assert written.success and again.success, (written.message, again.message)
    assert written.id == again.id != legacy_id
    legacy = await runtime.entity_manager.get(legacy_id)
    assert (legacy.content, legacy.created_by, legacy.metadata.get("principal_id")) == (
        "written before authors were recorded",
        None,
        None,
    )

    unsigned = await _write(
        "Legacy decision", "Not signed", principal=None, scope=None, project="project_p"
    )
    assert unsigned.id == legacy_id, unsigned.message


@pytest.mark.asyncio
async def test_a_team_row_with_no_recorded_author_stays_as_it_is(runtime: GraphRuntime) -> None:
    legacy_id = _generate_id("decision", "Team decision", "general")
    await runtime.entity_manager.create_direct(
        Entity(
            id=legacy_id,
            entity_type=EntityType.DECISION,
            name="Team decision",
            content="the team's",
            metadata={"organization_id": GROUP, "memory_scope": "team", "scope_key": "platform"},
        ),
        generate_embedding=False,
    )

    outside = await _write("Team decision", "Bob's", principal=BOB)
    in_the_team = await _write(
        "Team decision",
        "Alice's",
        principal=ALICE,
        scope="team",
        scope_key="platform",
        accessible_teams={"platform"},
    )

    assert outside.success and in_the_team.success
    assert len({legacy_id, outside.id, in_the_team.id}) == 3
    assert await _content(runtime, legacy_id) == "the team's"


@pytest.mark.asyncio
async def test_a_key_leaves_a_row_alone_that_only_its_owner_can_read(
    runtime: GraphRuntime,
) -> None:
    private = await _write("Rotate the keys", "Alice's", principal=ALICE, project="project_p")

    by_key = await _write(
        "Rotate the keys",
        "the key's",
        principal=ALICE,
        scope="project",
        project="project_p",
        allowed_memory_scope_keys={memory_scope_policy_key("project", "project_p")},
    )

    assert by_key.success and by_key.id != private.id
    assert await _content(runtime, str(private.id)) == "Alice's"


@pytest.mark.asyncio
async def test_a_second_authors_project_of_the_same_name_is_refused(
    runtime: GraphRuntime,
) -> None:
    first = await _write(
        "Platform", "Alice's project", principal=ALICE, entity_type="project", scope=None
    )
    second = await _write(
        "Platform",
        "Bob's project",
        principal=BOB,
        entity_type="project",
        scope=None,
        accessible_projects={first.id},
    )

    assert first.success, first.message
    assert not second.success
    assert second.failure == "name_taken"
    assert "already exists" in second.message
    assert await _content(runtime, str(first.id)) == "Alice's project"

    alice_again = await _write(
        "Platform",
        "Alice's project, revised",
        principal=ALICE,
        entity_type="project",
        scope=None,
    )
    assert alice_again.id == first.id


@pytest.mark.asyncio
async def test_unscoped_rows_record_their_author_and_are_protected(
    runtime: GraphRuntime,
) -> None:
    first = await _write(
        "Fix the flaky deploy",
        "Alice's task",
        principal=ALICE,
        entity_type="task",
        scope=None,
        project="project_p",
    )
    second = await _write(
        "Fix the flaky deploy",
        "Bob's task",
        principal=BOB,
        entity_type="task",
        scope=None,
        project="project_p",
    )

    assert first.success and second.success, (first.message, second.message)
    assert first.id != second.id
    alice_row = await runtime.entity_manager.get(str(first.id))
    assert alice_row.created_by == ALICE


@pytest.mark.asyncio
async def test_a_write_in_another_project_never_moves_an_existing_row(
    runtime: GraphRuntime,
) -> None:
    first = await _write(
        "Rotate the signing keys",
        "in project p",
        principal=ALICE,
        scope="project",
        project="project_p",
    )
    by_bob = await _write(
        "Rotate the signing keys",
        "in project q",
        principal=BOB,
        scope="project",
        project="project_q",
    )
    by_alice = await _write(
        "Rotate the signing keys",
        "also in q",
        principal=ALICE,
        scope="project",
        project="project_q",
    )

    assert len({first.id, by_bob.id, by_alice.id}) == 3
    original = await runtime.entity_manager.get(str(first.id))
    assert original.metadata.get("project_id") == "project_p"
    assert original.created_by == ALICE


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "second"), [("project_p", None), (None, "project_p")])
async def test_an_author_reusing_a_title_never_moves_it_in_or_out_of_a_project(
    runtime: GraphRuntime, first: str | None, second: str | None
) -> None:
    """The write proved access to its own project, never to the one the row is in."""
    kept = await _write("Rotate the keys", "first", principal=ALICE, project=first)
    written = await _write("Rotate the keys", "second", principal=ALICE, project=second)
    again = await _write("Rotate the keys", "third", principal=ALICE, project=second)

    assert written.success and written.id != kept.id
    assert again.id == written.id
    original = await runtime.entity_manager.get(str(kept.id))
    assert original.content == "first"
    assert original.metadata.get("project_id") == first


@pytest.mark.asyncio
async def test_same_named_epics_live_in_different_projects_but_not_twice_in_one(
    runtime: GraphRuntime,
) -> None:
    alice_p = await _write(
        "Platform",
        "Alice's epic",
        principal=ALICE,
        entity_type="epic",
        scope=None,
        project="project_p",
    )
    bob_q = await _write(
        "Platform", "Bob's epic", principal=BOB, entity_type="epic", scope=None, project="project_q"
    )
    bob_p = await _write(
        "Platform",
        "Bob's epic in p",
        principal=BOB,
        entity_type="epic",
        scope=None,
        project="project_p",
    )

    assert alice_p.success and bob_q.success, (alice_p.message, bob_q.message)
    assert alice_p.id != bob_q.id
    assert not bob_p.success and "already exists" in bob_p.message


@pytest.mark.asyncio
async def test_a_title_that_spells_another_entrys_id_doesnt_block_it(
    runtime: GraphRuntime,
) -> None:
    first = await _write("Shared title", "Alice's first row", principal=ALICE, category="general")
    qualified = await _write(
        "Shared title:general",
        "Alice's other row",
        principal=ALICE,
        category=f"author:{BOB}",
    )
    assert first.success and qualified.success
    assert qualified.id == _generate_id("decision", "Shared title", "general", f"author:{BOB}")

    written = await _write("Shared title", "Bob's row", principal=BOB, category="general")

    assert written.success and written.id not in {first.id, qualified.id}
    assert await _content(runtime, str(written.id)) == "Bob's row"
    assert await _content(runtime, str(first.id)) == "Alice's first row"
    assert await _content(runtime, str(qualified.id)) == "Alice's other row"


@pytest.mark.asyncio
@pytest.mark.parametrize("created_by", [None, BOB])
async def test_a_legacy_private_owner_keeps_their_row(
    runtime: GraphRuntime, created_by: str | None
) -> None:
    legacy_id = _generate_id("decision", "Legacy private decision", "general")
    await runtime.entity_manager.create_direct(
        Entity(
            id=legacy_id,
            entity_type=EntityType.DECISION,
            name="Legacy private decision",
            content="Alice's legacy private body",
            created_by=created_by,
            metadata={
                "organization_id": GROUP,
                "memory_scope": "private",
                "scope_key": ALICE,
            },
        ),
        generate_embedding=False,
    )
    previous = await runtime.entity_manager.get(legacy_id)
    assert memory_metadata_read_allowed(
        previous.metadata,
        principal_id=ALICE,
        row_author_id=previous.created_by,
        private_scope_granted=True,
        accessible_projects=set(),
    )
    assert not memory_metadata_read_allowed(
        previous.metadata,
        principal_id=BOB,
        row_author_id=previous.created_by,
        private_scope_granted=True,
        accessible_projects=set(),
    )

    written = await _write("Legacy private decision", "Bob's body", principal=BOB)

    assert written.success, written.message
    assert written.id != legacy_id
    assert await _content(runtime, legacy_id) == "Alice's legacy private body"
    assert await _content(runtime, str(written.id)) == "Bob's body"


@pytest.mark.asyncio
async def test_occupied_project_and_author_qualified_ids_are_refused() -> None:

    base = ("Shared title", "general")
    identities = [
        _generate_id("decision", *base),
        _generate_id("decision", *base, "project:project_q"),
        _generate_id("decision", *base, "project:project_q", f"author:{BOB}"),
    ]
    rows = {
        identity: Entity(
            id=identity,
            entity_type=EntityType.DECISION,
            name="Shared title",
            created_by=ALICE,
            metadata={
                "principal_id": ALICE,
                "project_id": "project_p" if index == 0 else "project_q",
            },
        )
        for index, identity in enumerate(identities)
    }
    visited = []

    async def get(identity: str) -> Entity:
        visited.append(identity)
        return rows[identity]

    with pytest.raises(ValueError, match="already exists"):
        await resolve_write_target(
            get,
            entity_type="decision",
            base_parts=base,
            title="Shared title",
            categories={"general"},
            principal_id=BOB,
            project="project_q",
            can_read=lambda _row: True,
            replaced=AsyncMock(return_value=False),
        )
    assert visited == identities


@pytest.mark.parametrize(
    ("stored", "asked", "stands_in"),
    [
        ({}, {}, True),
        ({"memory_scope": "team", "scope_key": "team_1"}, {}, True),
        ({"memory_scope": "organization", "project_id": "project_p"}, {}, True),
        ({"memory_scope": "organization"}, {}, False),
        ({"memory_scope": "public"}, {}, False),
        ({"lifecycle_state": "deleted"}, {}, False),
        ({"category": "network"}, {}, False),
        ({}, {"title": "Shared title, as it is now"}, False),
        ({}, {"principal_id": BOB}, False),
        ({"project_id": "project_p"}, {"project": "project_q"}, False),
        ({}, {"can_read": lambda _row: False}, False),
        ({}, {"may_change": AsyncMock(return_value=False)}, False),
    ],
)
async def test_a_save_stands_in_for_a_replaced_entry_that_its_writer_may_replace(
    stored: dict[str, str], asked: dict[str, Any], stands_in: bool
) -> None:
    base = ("Shared title", "general")
    old = Entity(
        id=_generate_id("decision", *base),
        entity_type=EntityType.DECISION,
        name="Shared title",
        created_by=ALICE,
        metadata={"principal_id": ALICE, **stored},
    )
    said = {
        "entity_type": "decision",
        "base_parts": base,
        "title": "Shared title",
        "categories": {"general"},
        "principal_id": ALICE,
        "project": stored.get("project_id"),
        "can_read": lambda _row: True,
        "replaced": AsyncMock(return_value=True),
        "may_change": AsyncMock(return_value=True),
        **asked,
    }

    target = await resolve_write_target(AsyncMock(side_effect={old.id: old}.get), **said)

    assert (target.id != old.id, target.row) == (True, None)
    assert target.stands_in_for == ((old.id,) if stands_in else ())
