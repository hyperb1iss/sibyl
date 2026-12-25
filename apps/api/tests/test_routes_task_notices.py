"""Who learns what a task is called from the messages the server posts about it.

Every member reads every channel, so each test looks at the stored messages and
at what each reader's feed says. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from sibyl.api.pubsub import get_pubsub
from sibyl.api.routes import memory as memory_routes
from sibyl.jobs.net import distill_idle_net_threads
from sibyl.mcp_tools import context as mcp_context, management, memory as mcp_memory
from sibyl.persistence.surreal.auth_runtime.api_keys import create_api_key_for_user
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.net import post_net_message
from tests.test_jobs_net import (
    go_quiet,
    reflections as reflections,  # noqa: PLC0414
)
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    settle,
    stored_messages,
    token_for,
)
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414

TITLE = "Quasarwombat"
NOTE = "The zebrafinch branch is ready."
WITHHELD = "This is about a task you can't open."


async def create(world: SimpleNamespace, table: str, **record: Any) -> str:
    record = {"uuid": str(uuid4()), **record}
    await world.auth.execute_query(f"CREATE {table} CONTENT $record;", record=record)
    return record["uuid"]


@pytest.fixture
async def net(world: SimpleNamespace) -> SimpleNamespace:
    """Ada, Grace and Owen can open the shared project, and Vic can't.

    Everybody can open the project called ``open``. Ada and Vic are in a team,
    and Ada has a key that reads the shared project's memory and none of hers.
    """
    world.open = f"project_{uuid4().hex[:12]}"
    record = await create(
        world,
        "projects",
        organization_id=world.id,
        name=world.open,
        slug=world.open,
        graph_project_id=world.open,
        visibility="org",
    )
    await create(
        world,
        "project_members",
        organization_id=world.id,
        project_id=record,
        user_id=world.ada,
        role="project_contributor",
    )
    await store(world, Entity(id=world.open, entity_type=EntityType.PROJECT, name="Open"))
    team = await create(
        world, "teams", organization_id=world.id, name="Core", slug=f"core-{world.id[:8]}"
    )
    for user in (world.ada, world.vic):
        await create(world, "team_members", team_id=team, user_id=user, role="member")
    space = await create(
        world,
        "memory_spaces",
        organization_id=world.id,
        memory_scope="project",
        scope_key=world.shared,
        created_by_user_id=world.ada,
    )
    _, limited = await create_api_key_for_user(
        organization_id=UUID(world.id),
        user_id=UUID(world.ada),
        name="agent",
        live=False,
        scopes=["api:read"],
        memory_space_ids=[UUID(space)],
        expires_at=None,
        request=None,
    )
    world.tokens = {
        **{
            name: token_for(world, getattr(world, name)) for name in ("ada", "grace", "vic", "owen")
        },
        "ada's limited key": limited,
    }
    world.hers = {"memory_scope": "private", "principal_id": world.ada}
    world.teams = {"memory_scope": "team", "scope_key": team}
    return world


async def task(
    net: SimpleNamespace,
    *assignees: str,
    project: str | None = None,
    task_id: str | None = None,
    **own: Any,
) -> str:
    return await store(
        net,
        Entity(
            id=task_id or str(uuid4()),
            entity_type=EntityType.TASK,
            name=TITLE,
            created_by=net.ada,
            metadata={
                "project_id": project or net.shared,
                "status": "todo",
                "assignees": list(assignees),
                **own,
            },
        ),
    )


async def call(net: SimpleNamespace, method: str, path: str, **body: Any) -> dict[str, Any]:
    """Ada's request, which has to succeed."""
    async with client_for(net, net.ada) as client:
        response = await client.request(method, f"/api{path}", json=body or None)
    assert response.is_success, response.text
    return response.json()


async def post_notice(net: SimpleNamespace, task_id: str, kind: str, body: str) -> None:
    """What an older server put into Grace's inbox, whoever could open the task."""
    await post_net_message(
        organization_id=net.id,
        channel="@grace",
        thread=f"task:{task_id}",
        kind=kind,
        body=body,
        author_user_id=net.ada,
        project_id=net.shared,
    )


async def told(net: SimpleNamespace) -> list[str]:
    """The channels that something was posted to."""
    return sorted({str(row["channel"]) for row in await stored_messages(net)})


async def feeds(net: SimpleNamespace, **params: Any) -> dict[str, list[str]]:
    """Every message in the organization, as each reader sees it."""
    await settle(net)
    seen = {}
    for reader, token in net.tokens.items():
        async with client_for(net, net.ada, token=token) as client:
            page = await client.get("/api/net/feed", params=params)
        assert page.status_code == 200, page.text
        seen[reader] = [row["body"] for row in page.json()["messages"]]
    return seen


async def page_readers(net: SimpleNamespace, task_id: str) -> set[str]:
    """Who can open the task's page."""
    opened = set()
    for reader, token in net.tokens.items():
        async with client_for(net, net.ada, token=token) as client:
            if (await client.get(f"/api/entities/{task_id}")).is_success:
                opened.add(reader)
    return opened


def readers(seen: dict[str, list[str]]) -> set[str]:
    """Who read something of the task. Everybody else saw only that there is a message."""
    named = {
        reader
        for reader, bodies in seen.items()
        if any(word in body for body in bodies for word in (TITLE, NOTE, "zebrafinch"))
    }
    for reader, bodies in seen.items():
        if reader not in named:
            assert set(bodies) <= {WITHHELD}, reader
    return named


@pytest.fixture
async def live_events() -> AsyncIterator[list[object]]:
    received: list[object] = []

    async def collect(*event: object, **more: object) -> None:
        received.append((event, more))

    pubsub = get_pubsub()
    await pubsub.subscribe(collect)
    yield received
    pubsub._subscribers.remove(collect)


async def test_a_private_task_is_not_announced_to_a_teammate(
    net: SimpleNamespace, live_events: list[object]
) -> None:
    hers = await task(net, **net.hers)

    answer = await call(net, "POST", f"/tasks/{hers}/assign", to="@grace", note=NOTE)

    assert answer["message"] is None
    assert answer["changed"] is True
    assert answer["task"]["metadata"]["assignees"] == ["@grace"]
    assert answer["mutation_receipt"]["affected_records"] == [f"entity:{hers}"]
    (warning,) = answer["warnings"]
    assert warning.startswith("@grace can't open this task yet")
    assert "in a project you share" in warning

    for action, body in (
        ("start", {}),
        ("block", {"reason": "The zebrafinch branch is late."}),
        ("complete", {}),
        ("unassign", {"assignee": "@grace"}),
    ):
        await call(net, "POST", f"/tasks/{hers}/{action}", **body)
    assert await told(net) == []
    assert TITLE not in str(live_events)
    assert NOTE not in str(live_events)


async def test_only_who_can_open_the_task_reads_what_was_posted_about_it(
    net: SimpleNamespace, live_events: list[object]
) -> None:
    """An inbox is one person's, and everybody can read along."""
    hers = await task(net, **net.hers)

    answer = await call(net, "POST", f"/tasks/{hers}/assign", to="@ada", note=NOTE)
    assert (answer["warnings"], NOTE in answer["message"]["body"]) == ([], True)
    await call(net, "POST", f"/tasks/{hers}/start")
    await call(net, "POST", f"/tasks/{hers}/block", reason="The zebrafinch branch is late.")

    seen = await feeds(net, channel="@ada")
    assert readers(seen) == {"ada"}
    assert [body.splitlines()[0].split(":")[0] for body in seen["ada"]] == [
        "Assigned",
        "Started",
        "Blocked",
    ]
    assert readers(await feeds(net, thread=f"task:{hers}")) == {"ada"}
    assert readers(await feeds(net)) == {"ada"}
    assert TITLE not in str(live_events)


async def test_a_task_in_a_project_reaches_the_people_of_that_project(
    net: SimpleNamespace,
) -> None:
    shared = await task(net)

    for handle in ("@grace", "@vic"):
        answer = await call(net, "POST", f"/tasks/{shared}/assign", to=handle, note=NOTE)
        assert (answer["message"] is None) is (handle == "@vic")
        assert [line.split(" can't")[0] for line in answer["warnings"]] == (
            ["@vic"] if handle == "@vic" else []
        )
    await call(net, "POST", f"/tasks/{shared}/start")

    assert await told(net) == ["@grace"]
    assert readers(await feeds(net)) == {"ada", "grace", "owen", "ada's limited key"}


async def test_a_notice_about_a_team_task_is_for_the_team(net: SimpleNamespace) -> None:
    """Vic is in the team and not in the shared project, where he can't open its task."""
    for project, others in ((net.open, ["vic"]), (net.shared, [])):
        teams = await task(net, project=project, **net.teams)
        await post_notice(net, teams, "event", f"Started: {TITLE} (task {teams})")

        seen = await feeds(net, thread=f"task:{teams}")

        # Owners and administrators are in every team.
        assert readers(seen) == {"ada", "owen", *others}


async def test_a_room_hears_of_a_task_that_everybody_can_open(net: SimpleNamespace) -> None:
    for project, own, posted in (
        (net.open, {}, True),
        (net.open, net.hers, False),
        (net.shared, {}, False),
    ):
        some = await task(net, project=project, **own)
        answer = await call(net, "POST", f"/tasks/{some}/assign", to="#reviews", note=NOTE)
        assert (answer["message"] is not None) is posted
        reasons = [line.split(", and ")[0] for line in answer["warnings"]]
        assert reasons == (
            []
            if posted
            else ["#reviews only hears about tasks that are open to your whole organization"]
        )
        await call(net, "POST", f"/tasks/{some}/start")
        lines = [row for row in await stored_messages(net) if row["thread"] == f"task:{some}"]
        assert len(lines) == (2 if posted else 0)
    assert readers(await feeds(net)) == set(net.tokens)


async def test_messages_from_before_are_closed_to_whoever_cannot_open_the_task(
    net: SimpleNamespace,
) -> None:
    """What people wrote themselves stays as it is, whatever thread it is in."""
    hers = await task(net, **net.hers)
    gone = str(uuid4())
    for kind, body in (
        ("message", f"Assigned: {TITLE}\n{NOTE}\nTask: {{task}}"),
        ("event", f"Blocked: {TITLE} (task {{task}})\nThe zebrafinch branch is late."),
        ("message", f"Unassigned: {TITLE} (task {{task}})"),
    ):
        for task_id in (hers, gone):
            await post_notice(net, task_id, kind, body.format(task=task_id))
    for thread in (f"task:{hers}", "task:JIRA-12"):
        await call(
            net, "POST", "/net/messages", channel="@grace", thread=thread, body="Can we talk?"
        )

    seen = await feeds(net, channel="@grace")

    for reader, bodies in seen.items():
        assert len(bodies) == 8
        assert bodies.count("Can we talk?") == 2
        # Nobody can open a task that is gone.
        assert bodies.count(WITHHELD) == (3 if reader == "ada" else 6)
        assert sum(TITLE in body for body in bodies) == (3 if reader == "ada" else 0)


async def test_a_notice_about_a_task_made_from_a_memory_opens_with_its_page(
    net: SimpleNamespace,
) -> None:
    """A page asks for the project of the task, and not for the one its memory is filed under."""
    net.app.include_router(memory_routes.router, prefix="/api")
    hers = await call(
        net,
        "POST",
        "/memory/raw",
        title="The branch",
        raw_content="It is late.",
        memory_scope="private",
        metadata={"project_id": net.open},
    )
    await net.auth.execute_query(
        "DELETE project_members WHERE user_id = $user AND project_id IN "
        "(SELECT VALUE uuid FROM projects WHERE graph_project_id = $project);"
        "UPDATE projects SET visibility = 'private' WHERE graph_project_id = $project;",
        user=net.ada,
        project=net.open,
    )
    opened = []
    for raw_memory_id, own in ((hers["id"], net.hers), (hers["id"], {}), (str(uuid4()), {})):
        made = await task(net, raw_memory_id=raw_memory_id, **own)
        await post_notice(net, made, "event", f"Started: {TITLE} (task {made})")
        pages = await page_readers(net, made)
        async with client_for(net, net.ada) as client:
            assigned = await client.post(f"/api/tasks/{made}/assign", json={"to": "@ada"})

        assert readers(await feeds(net, thread=f"task:{made}")) == pages
        assert assigned.status_code == (200 if "ada" in pages else 404)
        assert "ada" not in pages or assigned.json()["message"] is not None
        if "ada" in pages:
            given = {"assignees": ["@ada", "@grace"]}
            edited = await call(net, "PATCH", f"/entities/{made}", metadata=given)
            assert (edited["warnings"] is None) == ("grace" in pages)
        opened.append("ada" in pages)
    # The last one was made from a memory that is gone.
    assert opened == [True, True, False]


async def test_a_task_that_names_no_reader_is_only_its_writers(net: SimpleNamespace) -> None:
    """The feed, the warnings, the handoffs and the page agree."""
    outside = await task(net, project_id=None)
    in_no_readable_project = await task(net, project_id=5)

    for made, can_open in ((outside, {"ada"}), (in_no_readable_project, set())):
        await post_notice(net, made, "event", f"Started: {TITLE} (task {made})")
        assert await page_readers(net, made) == can_open
        assert readers(await feeds(net, thread=f"task:{made}")) == can_open
    names = ["@ada", "@grace", "#reviews"]
    assigned = [
        await call(net, "POST", f"/tasks/{outside}/assign", to=name, note=NOTE) for name in names
    ]
    assert [answer["message"] is not None for answer in assigned] == [True, False, False]
    warned = [line for answer in assigned for line in answer["warnings"]]
    assert [line.split()[0] for line in warned] == ["@grace", "#reviews"]
    another = await task(net, project_id=None)
    edited = await call(net, "PATCH", f"/entities/{another}", metadata={"assignees": names})
    assert edited["warnings"] == warned


async def test_a_reader_who_loses_the_task_loses_what_was_posted_about_it(
    net: SimpleNamespace,
) -> None:
    shared = await task(net, "@grace")
    await call(net, "POST", f"/tasks/{shared}/start")
    assert "grace" in readers(await feeds(net))

    # Ada stays in the project that the task goes to, and Owen may open every one.
    await net.auth.execute_query(
        "DELETE project_members WHERE user_id = $user AND project_id IN "
        "(SELECT VALUE uuid FROM projects WHERE graph_project_id = $project);",
        user=net.grace,
        project=net.other,
    )
    await call(net, "PATCH", f"/entities/{shared}", metadata={"project_id": net.other})

    assert readers(await feeds(net)) == {"ada", "owen", "ada's limited key"}


async def test_a_stored_title_over_the_limit_keeps_every_notice(net: SimpleNamespace) -> None:
    fine, overlong = [await task(net, "@grace") for _ in range(2)]
    for task_id in (fine, overlong):
        await call(net, "POST", f"/tasks/{task_id}/start")
    await net.graph.client.execute_query(
        "UPDATE entity SET name = $name, attributes.title = $name WHERE uuid = $uuid;",
        name=TITLE * 40,
        uuid=overlong,
    )

    seen = await feeds(net, channel="@grace")

    assert [TITLE in body for body in seen["ada"]] == [True, True]


async def test_a_private_task_never_reaches_what_its_project_remembers(
    net: SimpleNamespace, reflections: list[SimpleNamespace]
) -> None:
    """The shared project keeps new memories for all its people, handoffs included."""
    tasks = {"hers": await task(net, **net.hers), "everyone's": await task(net)}
    for task_id in tasks.values():
        await call(net, "POST", f"/tasks/{task_id}/assign", to="@ada", note=NOTE)
    # An imported task can have any ID, so a name doesn't say whose task it was.
    gone = {"gone": await task(net), "gone, and imported": await task(net, task_id="legacy-123")}
    for task_id in gone.values():
        await post_notice(net, task_id, "message", "The zebrafinch branch is late.")
        await net.graph.client.execute_query("DELETE entity WHERE uuid = $uuid;", uuid=task_id)
    tasks |= {**gone, "taken back": await task(net, raw_memory_id=str(uuid4()))}
    await post_notice(net, tasks["taken back"], "message", "The zebrafinch branch is late.")
    await go_quiet(net)

    summary = await distill_idle_net_threads({})

    assert summary["distilled"] == 5, summary
    assert {
        name: [
            (call.project, call.memory_scope)
            for call in reflections
            if f"task:{task_id}" in call.transcript
        ]
        for name, task_id in tasks.items()
    } == {
        **{name: [(None, "private")] for name in tasks},
        "everyone's": [(net.shared, "project")],
    }


async def test_whoever_assigns_a_task_hears_who_cannot_open_it(net: SimpleNamespace) -> None:
    """However a task gets its assignees, and also when nothing is posted at once."""
    names = ["Bob", "vic", "@vic", "@grace", "@nobody"]
    body = {"title": TITLE, "project_id": net.shared}
    created = await call(net, "POST", "/tasks", **body, assignees=names)
    entity = {"name": TITLE, "entity_type": "task", "content": NOTE}
    metadata = {"project_id": net.shared, "assignees": names}
    path = f"/entities/{created['task_id']}"
    answers = {
        "create": created,
        "start": await call(net, "POST", f"/tasks/{created['task_id']}/start", assignee="@vic"),
        "update": await call(
            net, "PATCH", f"/tasks/{created['task_id']}?sync=true", assignees=names
        ),
        "entity": await call(net, "POST", "/entities?sync=true", **entity, metadata=metadata),
        "edit": await call(net, "PATCH", path, metadata={"assignees": [*names, "Eve"]}),
    }

    for how, answer in answers.items():
        unknown = [] if how == "start" else ["Nobody reads @nobody"]
        reasons = [line.split(", so ")[0] for line in answer["warnings"]]
        assert reasons == ["@vic can't open this task yet", *unknown], how

    quiet = await call(net, "PATCH", path, metadata={"assignees": ["@grace", "vic"]})
    assert quiet["warnings"] is None
    renamed = await call(net, "PATCH", path, metadata={"feature": "queues"})
    assert renamed["warnings"] is None


async def test_an_agent_that_assigns_over_mcp_hears_it_too(
    net: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ada(**_: object) -> mcp_context.McpContext:
        authority = await mcp_context._resolve_principal_authority(
            user_id=net.ada, org_id=net.id, scopes=None
        )
        return mcp_context.McpContext(org_id=net.id, user_id=net.ada, authority=authority)

    monkeypatch.setattr(mcp_context, "require_context", ada)
    shared = await task(net)

    async def manage(action: str, **data: Any) -> dict[str, Any]:
        return await management._manage_mcp_action(action=action, entity_id=shared, data=data)

    answers = {
        "start_task": await manage("start_task", assignee="@vic"),
        "update_task": await manage("update_task", assignees=["@vic", "@grace"]),
        "add": await mcp_memory._add_mcp_entity(
            title=TITLE,
            content=NOTE,
            entity_type="task",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project=net.shared,
            priority=None,
            assignees=["@vic", "@grace"],
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        ),
    }

    for tool, answer in answers.items():
        assert answer["success"] is True, (tool, answer)
        assert [line.split(" can't")[0] for line in answer["warnings"]] == ["@vic"], tool
    assert "warnings" not in await manage("update_task", assignees=["@grace"])
