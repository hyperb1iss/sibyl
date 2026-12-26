"""An edit is checked for what readers make of it, not only for the keys it names.

Rows from before Sibyl 1.3 hold a second copy of their metadata inside it, and
readers fill what a row lacks from that copy. No request may bring such a copy.
Ada contributes to the project and wrote none of the entries here. Runs on the
embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from sibyl.api.routes import (
    context as context_routes,
    epics as epic_routes,
    experience as experience_routes,
    memory_sources as source_routes,
)
from sibyl.mcp_tools import management, memory as mcp_memory
from sibyl_core.memory_pipeline.structure import STRUCTURE_METADATA_KEYS
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_records
from sibyl_core.services.graph import EntityManager
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import (
    LONG,
    act_as_ada_over_mcp,
    app as app,  # noqa: PLC0414
    call,
)
from tests.test_routes_task_notes_store import (
    store,
    stored_ids,
    world as world,  # noqa: PLC0414
)

FORMS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "once": lambda keys: {"metadata": keys},
    "twice": lambda keys: {"metadata": {"metadata": keys}},
    "as text": lambda keys: {"metadata": json.dumps(keys)},
    "as text, twice": lambda keys: {"metadata": json.dumps({"metadata": json.dumps(keys)})},
    "beside a fine key": lambda keys: {"seen": "twice", "metadata": keys},
}


def edits(app: SimpleNamespace) -> dict[str, dict[str, Any]]:
    """What Ada may not do to an entry of somebody else, each with the keys for it."""
    return {
        "archive": {"lifecycle_state": "archived"},
        "delete": {"lifecycle_state": "deleted", "lifecycle_flags": ["hidden"]},
        "replace": {"superseded_by_source_id": "another"},
        "retire by a correction": {"correction_blockers": {"a": {"reason": "wrong"}}},
        "take over": {"memory_scope": "private", "principal_id": app.ada},
        "hand to a scope": {"memory_scope": "project", "scope_key": app.other},
        "open to everybody": {"memory_scope": None, "scope_key": None, "project_id": None},
        "move": {"project_id": app.secret},
        "change the author": {"created_by": app.ada, "principal_id": app.ada},
    }


async def add(app: SimpleNamespace, kind: EntityType, author: str | None, **metadata: Any) -> str:
    return await store(
        app,
        Entity(
            id=f"{kind.value}_{uuid4().hex[:12]}",
            entity_type=kind,
            name="Quasarwombat stays",
            content="Quasarwombat stays.",
            created_by=author,
            metadata={"project_id": app.shared, **metadata},
        ),
    )


async def entries(app: SimpleNamespace) -> dict[str, str]:
    """Entries that Ada may edit: ordinary ones, and two as older versions stored them."""
    by_grace = {"principal_id": app.grace}
    in_project = {**by_grace, "memory_scope": "project", "scope_key": app.shared}
    rows = {
        "decision": await add(app, EntityType.DECISION, app.grace, **by_grace),
        "project memory": await add(app, EntityType.DECISION, app.grace, **in_project),
        "task": await add(app, EntityType.TASK, app.grace, status="todo"),
        "without an author": await add(app, EntityType.DECISION, None),
        "with a copy": await add(app, EntityType.DECISION, app.grace),
    }
    await app.graph.client.execute_query(
        """
        UPDATE entity SET project_id = NONE, memory_scope = NONE, attributes = {metadata: $copy}
        WHERE uuid = $uuid;
        """,
        uuid=rows["with a copy"],
        copy=json.dumps({**in_project, "project_id": app.shared, "feature": "queues"}),
    )
    return rows


async def stored(app: SimpleNamespace, row: str) -> dict[str, Any]:
    [found] = await app.graph.client.execute_query(
        "SELECT * FROM entity WHERE uuid = $uuid;", uuid=row
    )
    return found


async def openers(app: SimpleNamespace, row: str) -> set[str]:
    """Who can open an entry. Vic is in the organization and in none of its projects."""
    return {
        name
        for name in ("ada", "grace", "owen", "vic")
        if (await call(app, "GET", f"/entities/{row}", user=getattr(app, name))).status_code == 200
    }


@pytest.mark.parametrize("form", FORMS)
async def test_no_edit_brings_a_copy_of_metadata(app: SimpleNamespace, form: str) -> None:
    for kind, row in (await entries(app)).items():
        assert await openers(app, row) == {"ada", "grace", "owen"}, kind
        before = await stored(app, row)
        for what, keys in edits(app).items():
            answer = await call(
                app, "PATCH", f"/entities/{row}", json={"metadata": FORMS[form](keys)}
            )
            assert (answer.status_code, "metadata.metadata" in answer.text) == (422, True), (
                kind,
                what,
                answer.text,
            )
            assert await stored(app, row) == before, (kind, what)
        assert await openers(app, row) == {"ada", "grace", "owen"}, kind


# Readers find nothing in most of these, but a client has no use for the key.
OTHER_COPIES: dict[str, Any] = {
    "plain text": 'the "project_id" and the "memory_scope" are missing',
    "unclosed": '{"project_id": "another", "memory_scope": ',
    "empty text": "",
    "number": 7,
    "false": False,
    "list": [{"memory_scope": "private"}],
    "nothing": None,
    "empty": {},
    "long title": {"title": LONG},
    "long title, twice": {"metadata": {"title": LONG}},
}


@pytest.mark.parametrize("copy", OTHER_COPIES.values(), ids=OTHER_COPIES)
async def test_the_key_of_a_copy_is_refused_whatever_it_holds(
    app: SimpleNamespace, copy: Any
) -> None:
    metadata = {"project_id": app.shared, "metadata": copy}
    for kind, row in (await entries(app)).items():
        before = await stored(app, row)
        answer = await call(app, "PATCH", f"/entities/{row}", json={"metadata": metadata})
        assert (answer.status_code, "metadata.metadata" in answer.text) == (422, True), (
            kind,
            answer.text,
        )
        assert await stored(app, row) == before, kind
        assert await openers(app, row) == {"ada", "grace", "owen"}, kind
    before = await app.graph.client.execute_query("SELECT uuid FROM entity ORDER BY uuid;")
    for path in ("/entities", "/entities?sync=true"):
        for kind in ("decision", "task"):
            new = {"name": "New", "entity_type": kind, "metadata": metadata}
            answer = await call(app, "POST", path, json=new)
            assert (answer.status_code, "metadata.metadata" in answer.text) == (422, True), (
                path,
                kind,
                answer.text,
            )
    after = await app.graph.client.execute_query("SELECT uuid FROM entity ORDER BY uuid;")
    assert after == before


async def test_an_edit_does_not_change_what_kind_an_entry_is(app: SimpleNamespace) -> None:
    """Its kind is a column, and the same key among its metadata says nothing."""
    app.app.include_router(context_routes.router, prefix="/api")
    # A pack leaves out what repeats another entry, so there is only this one.
    row = await add(app, EntityType.DECISION, app.grace, principal_id=app.grace)
    for claimed in ("decision", "project", "claim", "passage", "made up"):
        edit = {"metadata": {"entity_type": claimed}}
        answer = await call(app, "PATCH", f"/entities/{row}", json=edit)
        assert (answer.status_code, answer.json().get("entity_type")) == (200, "decision")
        for user in (app.ada, app.grace):
            for path, request in (
                ("/context/pack", {"goal": "Quasarwombat"}),
                ("/search", {"query": "Quasarwombat", "types": ["decision"]}),
            ):
                found = await call(app, "POST", path, user=user, json=request)
                assert row in found.text, (claimed, path, found.text)


async def test_a_private_entry_is_not_opened_with_a_copy(app: SimpleNamespace) -> None:
    """Its scope is in the column only, where any copy of a scope would win over it."""
    row = await add(app, EntityType.DECISION, app.grace, principal_id=app.grace)
    await app.graph.client.execute_query(
        "UPDATE entity SET memory_scope = 'private' WHERE uuid = $uuid;", uuid=row
    )
    assert await openers(app, row) == {"grace"}
    keys = {"memory_scope": "project", "scope_key": app.shared}
    for user in (app.ada, app.owen, app.grace):
        for form in FORMS.values():
            answer = await call(
                app, "PATCH", f"/entities/{row}", user=user, json={"metadata": form(keys)}
            )
            assert answer.status_code == 422, answer.text
        plain = await call(app, "PATCH", f"/entities/{row}", user=user, json={"metadata": keys})
        assert plain.status_code == (200 if user == app.grace else 404), plain.text
        assert await openers(app, row) == {"grace"}


async def test_no_edit_changes_whose_an_entry_is_or_who_reads_it(app: SimpleNamespace) -> None:
    """The same keys, sent plainly: refused, or left out with the rest of the edit done."""
    refused = {"archive", "delete", "replace", "move"}
    for kind, row in (await entries(app)).items():
        for what, keys in edits(app).items():
            if what == "open to everybody":
                # Out of every project takes an administrator, which has its own tests.
                keys = {key: value for key, value in keys.items() if key != "project_id"}
            answer = await call(app, "PATCH", f"/entities/{row}", json={"metadata": keys})
            assert (answer.status_code == 200) == (what not in refused), (kind, what, answer.text)
            assert await openers(app, row) == {"ada", "grace", "owen"}, (kind, what)
        # Nothing above made her the author, who could do this.
        archived = await call(
            app, "PATCH", f"/entities/{row}", json={"metadata": {"lifecycle_state": "archived"}}
        )
        assert archived.status_code == 403, (kind, archived.text)
        author = (await stored(app, row)).get("attributes", {}).get("created_by")
        assert author is None, kind


async def test_a_second_place_that_readers_look_in_is_checked_as_well(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readers get to unwrap one more key here, which no check has heard of."""
    decode = graph_records.entity_metadata_from_surreal_row

    def unwrapping_more(row: Any) -> dict[str, object]:
        metadata = decode(row)
        more = metadata.pop("more", None)
        return (more if isinstance(more, dict) else {}) | metadata

    monkeypatch.setattr(graph_records, "entity_metadata_from_surreal_row", unwrapping_more)
    rows = await entries(app)
    for kind in ("decision", "without an author"):
        before = await stored(app, rows[kind])
        for what in ("archive", "delete", "replace", "take over", "hand to a scope"):
            answer = await call(
                app,
                "PATCH",
                f"/entities/{rows[kind]}",
                json={"metadata": {"more": edits(app)[what]}},
            )
            assert answer.status_code == 403, (kind, what, answer.text)
            assert await stored(app, rows[kind]) == before, (kind, what)
    fine = {"metadata": {"more": {"color": "red"}}}
    answer = await call(app, "PATCH", f"/entities/{rows['decision']}", json=fine)
    assert (answer.status_code, answer.json()["metadata"]["color"]) == (200, "red")


async def test_an_entry_sent_back_as_it_was_read_is_taken(app: SimpleNamespace) -> None:
    """Clients do that, so what only the store writes is left out and not refused."""
    for kind, row in (await entries(app)).items():
        read = (await call(app, "GET", f"/entities/{row}")).json()["metadata"]
        await app.graph.client.execute_query(
            """
            UPDATE entity SET retrieval_count = 7, attributes.retrieval_count = 7
            WHERE uuid = $uuid;
            """,
            uuid=row,
        )
        answer = await call(
            app,
            "PATCH",
            f"/entities/{row}",
            json={
                "metadata": {
                    **read,
                    "retrieval_count": 5,
                    "organization_id": "another",
                    "feature": "queues",
                }
            },
        )
        assert answer.status_code == 200, (kind, answer.text)
        after = answer.json()["metadata"]
        assert (after["feature"], after["retrieval_count"]) == ("queues", 7), kind
        for key in ("project_id", "principal_id", "memory_scope", "scope_key", "organization_id"):
            assert after.get(key) == read.get(key), (kind, key)


async def test_an_older_entry_reads_as_before_and_an_edit_heals_it(app: SimpleNamespace) -> None:
    row = (await entries(app))["with a copy"]
    read = (await call(app, "GET", f"/entities/{row}")).json()["metadata"]
    assert (read["project_id"], read["principal_id"], read["feature"]) == (
        app.shared,
        app.grace,
        "queues",
    )

    for edit, left in (({"seen": "twice"}, "queues"), ({"feature": None}, None)):
        answer = await call(app, "PATCH", f"/entities/{row}", json={"metadata": edit})
        assert answer.status_code == 200, answer.text
        now = (await call(app, "GET", f"/entities/{row}")).json()["metadata"]
        assert (now["seen"], now.get("feature")) == ("twice", left)
        assert [now[key] for key in ("project_id", "principal_id", "memory_scope")] == [
            app.shared,
            app.grace,
            "project",
        ]
        assert await openers(app, row) == {"ada", "grace", "owen"}
    # Clearing a key folds the copy into the row, or it would bring the key back.
    assert "metadata" not in (await stored(app, row))["attributes"]


@pytest.mark.parametrize("form", FORMS)
async def test_no_request_that_takes_metadata_takes_a_copy_of_it(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    await act_as_ada_over_mcp(app, monkeypatch)
    app.app.include_router(experience_routes.router, prefix="/api")
    bag = {"project_id": app.shared, **FORMS[form]({"project_id": app.secret})}
    odd = {"name": "Odd", "content": "Quasarwombat", "metadata": bag}
    fine = {"name": "Fine", "content": "Quasarwombat"}
    seen = {"id": "one", "ordinal": 0, "evidence": [{"id": "a", "content": "Quasarwombat"}]}
    experience = {
        "source_id": "run-1",
        "goal": "Quasarwombat",
        "project_id": app.shared,
        "observations": [seen],
        "metadata": bag,
    }
    before = await app.graph.client.execute_query("SELECT uuid FROM entity ORDER BY uuid;")
    for path, body in (
        ("/entities", odd),
        ("/entities?sync=true", odd),
        ("/entities/bulk", {"entities": [fine, odd]}),
        ("/memory/raw", {"raw_content": "Quasarwombat", "metadata": bag}),
        ("/memory/experience", {"experience": experience}),
    ):
        answer = await call(app, "POST", path, json=body)
        assert (answer.status_code, "metadata.metadata" in answer.text) == (422, True), (
            path,
            answer.text,
        )

    tools = MCPServer("test")
    mcp_memory.register_memory_tools(tools)
    said = {"title": "Odd", "content": "Quasarwombat", "metadata": bag, "project": app.shared}
    assert "metadata.metadata" in str(await tools.call_tool("add", said))
    with pytest.raises(ToolError, match=r"metadata\.metadata"):
        await tools.call_tool("remember", said)

    after = await app.graph.client.execute_query("SELECT uuid FROM entity ORDER BY uuid;")
    assert after == before
    assert await app.content.execute_query("SELECT uuid FROM raw_captures;") == []


async def test_no_other_request_stores_a_copy(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """These name their fields one by one, and a copy among them goes nowhere."""
    await act_as_ada_over_mcp(app, monkeypatch)
    for routes in (epic_routes, source_routes):
        app.app.include_router(routes.router, prefix="/api")
    rows = await entries(app)
    task = rows["task"]
    epic = await add(app, EntityType.EPIC, app.grace)
    hide = {"lifecycle_state": "archived", "principal_id": app.ada}
    copies = {"metadata": {**hide, "metadata": hide}, "attributes": {"metadata": hide}}
    raw = await call(app, "POST", "/memory/raw", json={"raw_content": "Quasarwombat", "tags": []})
    assert raw.status_code == 200, raw.text
    correction = {"action": "revise", "reason": "Wrong", "revised_content": "Wombat"}
    channel = f"#{app.shared}"
    for method, path, body in (
        ("POST", "/tasks", {"title": "New", "project_id": app.shared}),
        ("PATCH", f"/tasks/{task}?sync=true", {"priority": "high"}),
        ("POST", f"/tasks/{task}/start", {}),
        ("POST", f"/tasks/{task}/complete", {}),
        ("POST", f"/tasks/{task}/notes", {"content": "Quasarwombat."}),
        ("PATCH", f"/epics/{epic}", {"priority": "high"}),
        (
            "POST",
            "/net/messages",
            {"channel": channel, "body": "Quasarwombat.", "kind": "decision"},
        ),
        ("POST", f"/memory/inspect/{raw.json()['id']}/corrections", correction),
    ):
        answer = await call(app, method, path, json={**body, **copies})
        assert answer.status_code in (200, 201), (path, answer.text)
    manage: list[tuple[str, dict[str, Any]]] = [
        ("update_task", {"feature": "queues"}),
        ("add_note", {"content": "Quasarwombat."}),
        ("update_epic", {"priority": "low"}),
    ]
    for action, data in manage:
        target = epic if action == "update_epic" else task
        done = await management._manage_mcp_action(
            action=action, entity_id=target, data={**data, **copies}
        )
        assert done["success"], (action, done)

    copied = await app.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE attributes.metadata != NONE;"
    )
    assert [row["uuid"] for row in copied] == [rows["with a copy"]]
    captured = await app.content.execute_query(
        "SELECT uuid FROM raw_captures WHERE metadata.metadata != NONE;"
    )
    assert captured == []
    for row in (task, epic):
        assert await openers(app, row) == {"ada", "grace", "owen"}


@pytest.mark.parametrize("copy", ["object", "text"])
async def test_an_entry_whose_copy_holds_another_is_edited_like_any(
    app: SimpleNamespace, copy: str
) -> None:
    """Readers unwrap one copy, so what the inner one says counts for nobody."""
    inner = {"memory_scope": "private", "principal_id": app.ada, "epic_id": "epic_none"}
    for kind in (EntityType.DECISION, EntityType.TASK):
        row = await add(app, kind, app.grace)
        outer = {"project_id": app.shared, "principal_id": app.grace, "metadata": inner}
        await app.graph.client.execute_query(
            "UPDATE entity SET attributes = {metadata: $copy} WHERE uuid = $uuid;",
            uuid=row,
            copy=outer
            if copy == "object"
            else json.dumps({**outer, "metadata": json.dumps(inner)}),
        )
        assert await openers(app, row) == {"ada", "grace", "owen"}
        for user in (app.ada, app.grace):
            edit = {"name": f"Renamed by {user}", "metadata": {"feature": user}}
            answer = await call(app, "PATCH", f"/entities/{row}", user=user, json=edit)
            assert answer.status_code == 200, (kind, answer.text)
            assert await openers(app, row) == {"ada", "grace", "owen"}
        hide = {"metadata": {"lifecycle_state": "archived"}}
        refused = await call(app, "PATCH", f"/entities/{row}", json=hide)
        assert refused.status_code == 403, refused.text


async def test_an_edit_plants_no_plan_and_no_receipt(app: SimpleNamespace) -> None:
    """How an entry is cut, and what a rehearsal of it found, is for Sibyl to say."""
    row = (await entries(app))["decision"]
    before = await stored(app, row)
    planted = {key: ["Quasarwombat"] for key in STRUCTURE_METADATA_KEYS}
    answer = await call(
        app, "PATCH", f"/entities/{row}", json={"metadata": {**planted, "feature": "queues"}}
    )
    assert answer.status_code == 200, answer.text
    after = await stored(app, row)
    assert after["attributes"]["feature"] == "queues"
    assert {
        key: value for key, value in after["attributes"].items() if key in STRUCTURE_METADATA_KEYS
    } == {
        key: value for key, value in before["attributes"].items() if key in STRUCTURE_METADATA_KEYS
    }


async def test_a_task_moves_only_to_an_epic_of_its_new_project(app: SimpleNamespace) -> None:
    epics = {
        project: await add(app, EntityType.EPIC, app.grace, project_id=project)
        for project in (app.shared, app.other)
    }
    task = await add(app, EntityType.TASK, app.grace, status="todo")
    for epic, status in ((epics[app.shared], 400), ("epic_none", 404), (epics[app.other], 200)):
        move = {"metadata": {"project_id": app.other, "epic_id": epic}}
        before = await stored(app, task)
        answer = await call(app, "PATCH", f"/entities/{task}", json=move)
        assert answer.status_code == status, answer.text
        assert (await stored(app, task) == before) == (status != 200)
    moved = (await stored(app, task))["attributes"]
    assert (moved["project_id"], moved["epic_id"]) == (app.other, epics[app.other])


UNREQUESTED = {
    "organization_id": "another",
    "created_by": "somebody",
    "retrieval_count": 99,
    "citation_count": 99,
    "last_recalled_at": "2020-01-01T00:00:00Z",
    "updated_at": "2020-01-01T00:00:00Z",
    "total_tasks": 99,
    "embedding_metadata": {"provider": "somebody"},
}


async def test_what_only_sibyl_writes_is_left_out_on_every_way_in(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act_as_ada_over_mcp(app, monkeypatch)
    before = await stored_ids(app)
    bag = {"project_id": app.shared, **UNREQUESTED, "feature": "queues"}

    def new(name: str, kind: str = "decision") -> dict[str, Any]:
        said = {"name": name, "content": "Quasarwombat", "entity_type": kind, "metadata": bag}
        return {**said, "skip_conflicts": True}

    for path, body in (
        ("/entities?sync=true", new("One")),
        ("/entities?sync=true", new("Two", "task")),
        ("/entities?sync=true&protect_ownership=true", new("Three")),
        ("/entities/bulk", {"entities": [new("Four"), new("Five")]}),
        ("/entities", new("Written later")),
    ):
        answer = await call(app, "POST", path, json=body)
        assert answer.status_code == 201, (path, answer.text)
        shown = [entity["metadata"] for entity in answer.json().get("entities", [answer.json()])]
        for metadata in shown:
            assert metadata["feature"] == "queues"
            assert [key for key, value in UNREQUESTED.items() if metadata.get(key) == value] == []
    tools = MCPServer("test")
    mcp_memory.register_memory_tools(tools)
    said = {"title": "Six", "content": "Quasarwombat", "metadata": bag, "project": app.shared}
    assert "somebody" not in str(await tools.call_tool("add", {**said, "sync": True}))

    captured = await call(
        app, "POST", "/memory/raw", json={"raw_content": "Seven", "metadata": bag}
    )
    assert captured.status_code == 200, captured.text
    [capture] = await app.content.execute_query("SELECT * FROM raw_captures;")
    assert capture["metadata"]["feature"] == "queues"
    counted = ("retrieval_count", "citation_count", "last_recalled_at", "embedding_metadata")
    assert [key for key in counted if capture["metadata"].get(key) == UNREQUESTED[key]] == []
    assert capture.get("retrieval_count") != 99

    rows = [await stored(app, row) for row in await stored_ids(app) - before]
    assert {"One", "Two", "Three", "Four", "Five", "Six"} <= {row["name"] for row in rows}
    for row in rows:
        for held in (row, row["attributes"]):
            kept = [key for key, value in UNREQUESTED.items() if held.get(key) == value]
            assert kept == [], row["name"]
        assert row.get("created_by") in (app.ada, None), row["name"]
        assert row["attributes"].get("organization_id") in (app.id, None), row["name"]


@pytest.mark.parametrize("way", ["sync", "protected", "bulk"])
@pytest.mark.parametrize("scope", ["private", None])
async def test_nobody_becomes_the_author_of_an_entry_by_creating_it_again(
    app: SimpleNamespace, way: str, scope: str | None
) -> None:
    async def create(user: str, content: str, **metadata: Any) -> str:
        entity = {
            "name": "Quasarwombat stays",
            "entity_type": "decision",
            "content": content,
            "skip_conflicts": True,
            "metadata": {"project_id": app.shared, **metadata},
        }
        path = {
            "sync": "/entities?sync=true",
            "protected": "/entities?sync=true&protect_ownership=true",
            "bulk": "/entities/bulk",
        }[way]
        body = {"entities": [entity]} if way == "bulk" else entity
        answer = await call(app, "POST", path, user=user, json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()["entities"][0]["id"] if way == "bulk" else answer.json()["id"]

    row = await create(app.grace, "Everybody's.")
    await app.graph.client.execute_query(
        """
        UPDATE entity SET created_by = NONE, attributes.created_by = NONE,
            attributes.principal_id = NONE
        WHERE uuid = $uuid;
        """,
        uuid=row,
    )
    before = await stored(app, row)
    assert await openers(app, row) == {"ada", "grace", "owen"}

    hers = await create(app.ada, "Ada's.", **({"memory_scope": scope} if scope else {}))
    assert hers != row
    assert await stored(app, row) == before
    assert await openers(app, row) == {"ada", "grace", "owen"}
    assert (await stored(app, hers))["created_by"] == app.ada
    assert await openers(app, hers) == ({"ada"} if scope else {"ada", "grace", "owen"})
    # Saving her own again still finds it.
    again = await create(app.ada, "Ada's.", **({"memory_scope": scope} if scope else {}))
    assert again == hers


async def test_an_edit_is_decided_again_when_the_entry_changes_meanwhile(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The author closes the entry, or adds a word, while an edit of it is decided."""
    update = EntityManager.update
    meanwhile: list[dict[str, Any]] = []

    async def changing_first(self: EntityManager, entity_id: str, *args: Any, **more: Any) -> Any:
        if meanwhile:
            await update(self, entity_id, meanwhile.pop())
        return await update(self, entity_id, *args, **more)

    monkeypatch.setattr(EntityManager, "update", changing_first)
    row = (await entries(app))["decision"]
    meanwhile.append({"content": "A word more.", "metadata": {"seen": "twice"}})
    both = await call(app, "PATCH", f"/entities/{row}", json={"metadata": {"feature": "queues"}})
    assert both.status_code == 200, both.text
    kept = (both.json()["content"], *(both.json()["metadata"][key] for key in ("seen", "feature")))
    assert kept == ("A word more.", "twice", "queues")

    closed = {"memory_scope": "private", "scope_key": None}
    meanwhile.append({"content": "Only for me.", "metadata": closed})
    answer = await call(app, "PATCH", f"/entities/{row}", json={"name": "Ada's now"})
    assert (answer.status_code, "Only for me." in answer.text) == (404, False), answer.text
    assert (await stored(app, row))["name"] == "Quasarwombat stays"
    assert await openers(app, row) == {"grace"}

    # Somebody who changes it at every look is told to try again, not left waiting.
    row = (await entries(app))["task"]
    meanwhile.extend({"metadata": {"seen": number}} for number in range(20))
    busy = await call(app, "PATCH", f"/entities/{row}", json={"name": "Ada's now"})
    assert (busy.status_code, busy.json()["detail"]["error"]) == (409, "entity_locked")
