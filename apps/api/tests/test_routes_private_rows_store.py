"""Who may change and delete a row that only its writer can read, on the real stores.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.auth.authorization import (
    ApiKeyProjectScopeError,
    ProjectAuthorizationError,
    verify_entity_project_access,
)
from sibyl.auth.context import AuthContext
from sibyl.auth.memory_targets import RelatedTargetNotFoundError
from sibyl.mcp_tools import context as mcp_context
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl.mcp_tools.management import _manage_mcp_action
from sibyl.mcp_tools.policy import validate_named_work, validate_relationship_targets_for_caller
from sibyl_core.auth import OrganizationRole, ProjectRole
from sibyl_core.models.entities import Entity, EntityType
from tests.harness.auth import (
    DEFAULT_BOT_ID,
    DEFAULT_USER_ID,
    stub_auth_context,
    stub_bot_context,
)
from tests.harness.cases import each_case, every
from tests.test_routes_net import (
    api_key,
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_task_notes_store import store, stored_ids, world as world  # noqa: PLC0414

ADMIN, VIEWER = OrganizationRole.ADMIN, OrganizationRole.VIEWER

# The two ways a row is one person's: it names no audience, or it says private.
BOTH_KINDS = ("unscoped", "private")


async def row_of(
    world: SimpleNamespace,
    writer: str,
    kind: str,
    entity_type: EntityType = EntityType.PATTERN,
    **metadata: Any,
) -> str:
    if kind == "private":
        metadata |= {"memory_scope": "private", "principal_id": writer}
    return await store(
        world,
        Entity(
            id=f"{entity_type.value}_{uuid4().hex[:12]}",
            entity_type=entity_type,
            name="Quasarwombat",
            content="Quasarwombat drops packets.",
            created_by=writer,
            metadata=metadata,
        ),
    )


@pytest.mark.parametrize(
    ("caller", "refusal"),
    [
        (stub_auth_context(), None),
        (stub_auth_context(api_key_id="key"), None),
        (stub_auth_context(user_id=uuid4()), ProjectAuthorizationError),
        (stub_auth_context(user_id=uuid4(), org_role=ADMIN), ProjectAuthorizationError),
        (stub_auth_context(org_role=VIEWER), ProjectAuthorizationError),
        (stub_auth_context(api_key_project_ids=frozenset({"p"})), ApiKeyProjectScopeError),
        (stub_bot_context(), None),
        (stub_bot_context(sponsor_org_role=VIEWER), ProjectAuthorizationError),
        (stub_bot_context(sponsor_org_role=None), ProjectAuthorizationError),
    ],
)
@pytest.mark.parametrize("role", [ProjectRole.CONTRIBUTOR, ProjectRole.MAINTAINER])
async def test_one_rule_decides_who_writes_a_row_with_one_reader(
    caller: AuthContext, refusal: type[Exception] | None, role: ProjectRole
) -> None:
    only_reader = str(DEFAULT_BOT_ID if caller.is_service else DEFAULT_USER_ID)
    asked = verify_entity_project_access(
        None, caller, None, required_role=role, only_reader=only_reader
    )
    if refusal is None:
        assert await asked is ProjectRole.VIEWER
    else:
        with pytest.raises(refusal) as refused:
            await asked
        assert type(refused.value) is refusal


async def entity_changes(world: SimpleNamespace, token: str, row: str) -> dict[str, int]:
    """What each way to change or delete an entry answers this caller, the delete last."""
    other = await row_of(world, world.ada, "unscoped")
    revision = {"expected_revision": (await world.graph.entity_manager.get(row)).revision}
    path = f"/api/entities/{row}"
    async with client_for(world, world.ada, token=token) as client:
        answers = {
            "link": await client.post(f"{path}/links", json={**revision, "related_to": [other]}),
            "edit": await client.patch(path, json={"content": "It was the queue."}),
            "deletable": await client.get(f"{path}/deletable", params=revision),
            "delete": await client.delete(path),
        }
    return {name: answer.status_code for name, answer in answers.items()}


async def work_item_changes(
    world: SimpleNamespace, token: str, row: str, entity_type: EntityType
) -> dict[str, int]:
    """What each way to work on a task or an epic answers this caller."""
    path = f"/api/{entity_type.value}s/{row}"
    async with client_for(world, world.ada, token=token) as client:
        answers = {
            # Without it a task's edit goes to a job queue that no test runs.
            "edit": await client.patch(path, params={"sync": True}, json={"priority": "high"}),
            "start": await client.post(f"{path}/start", json={}),
            "complete": await client.post(f"{path}/complete", json={}),
            "archive": await client.post(f"{path}/archive", json={}),
        }
        if entity_type is EntityType.TASK:
            answers["note"] = await client.post(f"{path}/notes", json={"content": "Retried."})
    return {name: answer.status_code for name, answer in answers.items()}


async def join_team(world: SimpleNamespace, *people: str) -> str:
    team = str(uuid4())
    await world.auth.execute_query(
        "CREATE teams CONTENT $team;",
        team={"uuid": team, "organization_id": world.id, "name": team, "slug": team},
    )
    for person in people:
        await world.auth.execute_query(
            "CREATE team_members CONTENT $member;",
            member={"uuid": str(uuid4()), "team_id": team, "user_id": person, "role": "member"},
        )
    return team


async def move(world: SimpleNamespace, token: str, row: str, project: str | None) -> int:
    async with client_for(world, world.ada, token=token) as client:
        moved = await client.patch(
            f"/api/entities/{row}", json={"metadata": {"project_id": project}}
        )
    return moved.status_code


async def as_stored(world: SimpleNamespace, row: str) -> tuple[Any, ...]:
    entity = await world.graph.entity_manager.get(row)
    return entity.revision, entity.content, entity.metadata


@each_case(every(kind=BOTH_KINDS, credential=["session", "key"]))
async def test_a_writer_changes_and_deletes_a_row_that_only_they_can_read(
    world: SimpleNamespace, kind: str, credential: str
) -> None:
    token = (
        token_for(world, world.ada)
        if credential == "session"
        else (await api_key(world, world.ada, projects=None))[1]
    )
    row = await row_of(world, world.ada, kind)

    answers = await entity_changes(world, token, row)

    assert answers == {"link": 200, "edit": 200, "deletable": 200, "delete": 204}
    assert row not in await stored_ids(world)


@each_case(every(kind=BOTH_KINDS, entity_type=[EntityType.TASK, EntityType.EPIC]))
async def test_a_writer_works_on_a_task_or_an_epic_that_only_they_can_read(
    world: SimpleNamespace, kind: str, entity_type: EntityType
) -> None:
    row = await row_of(world, world.ada, kind, entity_type)

    answers = await work_item_changes(world, token_for(world, world.ada), row, entity_type)

    assert set(answers.values()) == {200}, answers


NOBODY_ELSE = {"grace": 404, "owen": 404, "vic": 403}
EVERY_TYPE = (EntityType.PATTERN, EntityType.TASK, EntityType.EPIC)


@each_case(
    every(person=NOBODY_ELSE, kind=BOTH_KINDS, in_project=[False], entity_type=EVERY_TYPE),
    every(person=NOBODY_ELSE, kind=["private"], in_project=[True], entity_type=EVERY_TYPE),
)
async def test_nobody_else_changes_a_private_row(
    world: SimpleNamespace, kind: str, in_project: bool, person: str, entity_type: EntityType
) -> None:
    """Not a member or a project's maintainer, not the organization's owner, not a viewer."""
    token = token_for(world, getattr(world, person))
    place = {"project_id": world.shared} if in_project else {}
    row = await row_of(world, world.ada, kind, entity_type, **place)
    before = await as_stored(world, row)

    answers = await entity_changes(world, token, row)
    if entity_type is not EntityType.PATTERN:
        answers |= await work_item_changes(world, token, row, entity_type)

    assert set(answers.values()) == {NOBODY_ELSE[person]}, answers
    assert await as_stored(world, row) == before


@each_case(every(kind=BOTH_KINDS))
async def test_a_viewer_changes_nothing_not_even_their_own_row(
    world: SimpleNamespace, kind: str
) -> None:
    row = await row_of(world, world.vic, kind)
    before = await as_stored(world, row)

    answers = await entity_changes(world, token_for(world, world.vic), row)

    assert set(answers.values()) == {403}, answers
    assert await as_stored(world, row) == before


@each_case(every(kind=BOTH_KINDS))
async def test_a_key_bound_to_a_project_only_reads_and_adds_outside_it(
    world: SimpleNamespace, kind: str
) -> None:
    _, key = await api_key(world, world.ada, projects=[world.shared])
    row = await row_of(world, world.ada, kind)
    before = await as_stored(world, row)

    answers = await entity_changes(world, key, row)
    moved = await move(world, key, row, world.shared)
    async with client_for(world, world.ada, token=key) as client:
        read = await client.get(f"/api/entities/{row}")
    added = await answers_to_adding(world, key, {})

    assert [status for status, _ in added] == [201, 201]
    assert {*answers.values(), moved} == {403}, answers
    assert read.status_code == 200
    assert await as_stored(world, row) == before


async def answers_to_adding(
    world: SimpleNamespace, key: str, metadata: dict[str, Any]
) -> list[tuple[int, Any]]:
    """What a key is told about a new entry, alone and in a batch."""
    alone, batched = (
        {
            "name": f"Quasarwombat {uuid4().hex}",
            "content": "Quasarwombat drops packets.",
            "entity_type": "pattern",
            "metadata": metadata,
            "skip_conflicts": True,
        }
        for _ in range(2)
    )
    async with client_for(world, world.ada, token=key) as client:
        answers = [
            await client.post("/api/entities?sync=true", json=alone),
            await client.post("/api/entities/bulk", json={"entities": [batched]}),
        ]
    return [(answer.status_code, answer.json()) for answer in answers]


async def test_a_key_that_reads_no_private_memory_writes_none(world: SimpleNamespace) -> None:
    """An entry that names no audience is private, and saying so changes nothing."""
    _, key = await api_key(world, world.ada, projects=None, spaces=[("project", world.shared)])
    before = await stored_ids(world)

    unscoped = await answers_to_adding(world, key, {})
    private = await answers_to_adding(world, key, {"memory_scope": "private"})

    assert {status for status, _ in unscoped + private} == {403}, unscoped
    messages = {body["detail"] for _, body in unscoped + private}
    assert len(messages) == 1
    assert f'project "{world.shared}"' in messages.pop()
    assert await stored_ids(world) == before


async def test_a_key_reads_back_what_it_may_write(world: SimpleNamespace) -> None:
    shared = {"project_id": world.shared}
    for space, scopes in [
        (("project", world.shared), [shared, shared | {"memory_scope": "project"}]),
        (("private", world.ada), [{}, {"memory_scope": "private"}]),
    ]:
        _, key = await api_key(world, world.ada, projects=None, spaces=[space])
        for metadata in scopes:
            (added, entry), (batched, _) = await answers_to_adding(world, key, metadata)
            assert (added, batched) == (201, 201), (space, metadata, entry)
            async with client_for(world, world.ada, token=key) as client:
                read = await client.get(f"/api/entities/{entry['id']}")
            assert read.status_code == 200, (space, metadata, read.text)


async def test_a_key_changes_a_private_row_only_with_the_private_space(
    world: SimpleNamespace,
) -> None:
    for space, expected in [
        (("project", world.shared), {404}),
        (("private", world.ada), {200, 204}),
    ]:
        _, key = await api_key(world, world.ada, projects=None, spaces=[space])
        for kind in ("unscoped", "private"):
            row = await row_of(world, world.ada, kind)
            answers = await entity_changes(world, key, row)
            assert {*answers.values()} == expected, (space, kind, answers)


async def test_a_key_moves_nothing_to_where_it_reads_nothing(world: SimpleNamespace) -> None:
    """Owen may take the row out of its project, and there only he would read it."""
    _, key = await api_key(world, world.owen, projects=None, spaces=[("project", world.shared)])
    row = await row_of(world, world.owen, "unscoped", project_id=world.shared)
    before = await as_stored(world, row)

    assert await move(world, key, row, None) == 403
    assert await as_stored(world, row) == before


@each_case(every(kind=BOTH_KINDS))
async def test_a_private_row_moves_only_into_a_project_its_writer_can_write_to(
    world: SimpleNamespace, kind: str
) -> None:
    token = token_for(world, world.ada)
    row = await row_of(world, world.ada, kind)
    before = await as_stored(world, row)

    refused = {await move(world, token, row, place) for place in (world.readonly, world.secret)}
    assert refused == {403}
    assert await as_stored(world, row) == before

    assert await move(world, token, row, world.shared) == 200
    assert (await as_stored(world, row))[2]["project_id"] == world.shared


async def test_a_private_row_leaves_its_project_with_its_writer(world: SimpleNamespace) -> None:
    """What the project reads still takes an administrator to pull out of it."""
    token = token_for(world, world.ada)
    private = await row_of(world, world.ada, "private", project_id=world.shared)
    shared = await row_of(world, world.ada, "unscoped", project_id=world.shared)

    assert await move(world, token, private, None) == 200
    assert (await as_stored(world, private))[2].get("project_id") is None
    assert await move(world, token, shared, None) == 403


@each_case(
    every(
        project=["shared", "readonly"],
        answers=[{"link": 200, "edit": 200, "deletable": 200, "delete": 204}],
    ),
    every(
        project=["secret"],
        answers=[{"link": 403, "edit": 403, "deletable": 403, "delete": 403}],
    ),
)
async def test_a_private_row_in_a_project_takes_being_able_to_open_the_project(
    world: SimpleNamespace, project: str, answers: dict[str, int]
) -> None:
    """Nobody else sees the row, so a role that lets the writer in is enough."""
    row = await row_of(world, world.ada, "private", project_id=getattr(world, project))

    assert await entity_changes(world, token_for(world, world.ada), row) == answers


async def test_the_creator_of_a_project_does_not_own_it_like_a_private_row(
    world: SimpleNamespace,
) -> None:
    project = await store(
        world,
        Entity(
            id=world.other,
            entity_type=EntityType.PROJECT,
            name="Quasarwombat",
            created_by=world.ada,
        ),
    )

    answers = await entity_changes(world, token_for(world, world.ada), project)

    assert (answers["edit"], answers["delete"]) == (200, 403)


@each_case(every(entity_type=[EntityType.TASK, EntityType.EPIC]))
async def test_a_team_works_on_its_tasks_and_epics(
    world: SimpleNamespace, entity_type: EntityType
) -> None:
    """Grace maintains the project. Ada works in it too, and isn't in the team."""
    team = await join_team(world, world.grace)
    audience = {"memory_scope": "team", "scope_key": team, "project_id": world.shared}
    kind = entity_type.value

    for person, answer in ((world.grace, 200), (world.ada, 404)):
        row = await store(
            world,
            Entity(
                id=f"{kind}_{uuid4().hex[:12]}",
                entity_type=entity_type,
                name="Quasarwombat",
                created_by=world.grace,
                metadata=audience,
            ),
        )
        async with client_for(world, person) as client:
            opened = await client.get(f"/api/entities/{row}")
        worked_on = await work_item_changes(world, token_for(world, person), row, entity_type)

        assert (opened.status_code, set(worked_on.values())) == (answer, {answer}), worked_on


async def test_a_team_links_to_its_epic(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over REST and MCP, and for the team alone."""
    team = await join_team(world, world.grace)
    audience = {"memory_scope": "team", "scope_key": team, "project_id": world.shared}
    epic = await store(
        world,
        Entity(
            id=f"epic_{uuid4().hex[:12]}",
            entity_type=EntityType.EPIC,
            name="Quasarwombat",
            created_by=world.grace,
            metadata=audience,
        ),
    )

    async def linked(person: str) -> tuple[int, bool]:
        token = token_for(world, person)
        monkeypatch.setattr(mcp_context, "get_access_token", lambda: SimpleNamespace(token=token))
        ctx = await mcp_context.require_context(write=True)
        async with client_for(world, person) as client:
            sent = {
                "name": f"Drops packets for {person}",
                "content": "The queue is full.",
                "entity_type": "pattern",
                "metadata": {"project_id": world.shared},
                "related_to": [epic],
            }
            over_rest = await client.post("/api/entities?sync=true", json=sent)
        try:
            await validate_named_work(
                ctx=ctx, metadata={"epic_id": epic}, depends_on=None, project=world.shared
            )
            await validate_relationship_targets_for_caller(
                ctx=ctx,
                related_to=[epic],
                accessible_projects=await mcp_context.get_accessible_projects(ctx),
            )
        except (ToolRefusedError, RelatedTargetNotFoundError):
            return over_rest.status_code, False
        return over_rest.status_code, True

    assert await linked(world.grace) == (201, True)
    assert await linked(world.ada) == (404, False)


async def manage(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, token: str, action: str, row: str
) -> dict[str, Any]:
    monkeypatch.setattr(mcp_context, "get_access_token", lambda: SimpleNamespace(token=token))
    data = {"content": "Retried.", "priority": "high"}
    return await _manage_mcp_action(action=action, entity_id=row, data=data)


ACTIONS = {
    EntityType.TASK: ("update_task", "start_task", "add_note", "complete_task", "archive_task"),
    EntityType.EPIC: ("update_epic", "start_epic", "complete_epic", "archive_epic"),
}


@each_case(every(kind=BOTH_KINDS, entity_type=ACTIONS))
async def test_mcp_changes_a_private_row_for_its_writer_alone(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str, entity_type: EntityType
) -> None:
    row = await row_of(world, world.ada, kind, entity_type)
    before = await as_stored(world, row)
    _, key = await api_key(world, world.ada, projects=None, scopes=("mcp",))
    _, bound = await api_key(world, world.ada, projects=[world.shared], scopes=("mcp",))
    grace, owen, vic = (token_for(world, person) for person in (world.grace, world.owen, world.vic))

    for action in ACTIONS[entity_type]:
        for token, refusal in (
            (grace, f"Entity not found: {row}"),
            (owen, f"Entity not found: {row}"),
            (vic, "organization_write_forbidden"),
            (bound, "project_write_not_allowed"),
        ):
            with pytest.raises(ToolRefusedError, match=rf"^{refusal}$"):
                await manage(world, monkeypatch, token, action, row)
    assert await as_stored(world, row) == before

    for token in (key, token_for(world, world.ada)):
        for action in ACTIONS[entity_type]:
            done = await manage(world, monkeypatch, token, action, row)
            assert done["success"], (action, done["message"])
        await world.graph.entity_manager.update(row, {"metadata": {"status": "todo"}})


async def test_mcp_keeps_a_viewer_from_changing_their_own_row(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await row_of(world, world.vic, "unscoped", EntityType.TASK)

    with pytest.raises(ToolRefusedError, match=r"^organization_write_forbidden$"):
        await manage(world, monkeypatch, token_for(world, world.vic), "start_task", row)
