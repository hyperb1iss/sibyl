"""The audit log says who did what to which memory, and not what anybody wrote.

Ada puts a word of its own into every field that takes text, and none of the words
may come back, whether an event is listed, exported or searched for. Runs on the
embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import pytest

from sibyl.api.routes import admin as admin_routes
from sibyl.persistence.auth_runtime import log_memory_audit_event
from tests.test_routes_net import (
    api_key,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
)


class Words(dict[str, str]):
    """A word for every field, made when the field is filled in."""

    def __init__(self) -> None:
        super().__init__({"name like an ID": "person_491701234567"})

    def __missing__(self, field: str) -> str:
        self[field] = f"zq{field.replace(' ', '')}zq"
        return self[field]


FILTERS = ("source_id", "derived_id", "project_id", "memory_scope")
VIEWS = (
    "/memory/audit?limit=200",
    "/admin/audit?limit=200",
    "/admin/audit/export?format=json",
    "/admin/audit/export?format=csv",
)


async def ask(
    app: SimpleNamespace, method: str, path: str, body: Any, *statuses: int, user: str | None = None
) -> Any:
    answer = await call(app, method, path, user=user or app.ada, json=body)
    assert answer.status_code in (statuses or (200, 201)), (path, answer.text)
    return answer.json()


async def everything(app: SimpleNamespace) -> Words:
    """What Ada does with memories that only she can open."""
    said = Words()
    agent = f"the helper of {said['agent']}"
    find = "Quasarwombat"
    noted = {
        "title": f"{find} {said['title']}",
        "raw_content": f"{find} {said['body']}",
        "source_id": f"{said['source name']}: {said['file name']}",
        "memory_scope": "private",
        "tags": [said["tag"]],
        "capture_surface": said["capture surface"],
        "metadata": {
            "basis": said["basis"],
            "pinned": said["pinned"],
            "suggested_memory_scope": said["proposed scope"],
            "participants": [said["participant"]],
            "labels": [said["label"]],
            "thread_id": said["thread"],
            "source_title": said["source title"],
        },
        "provenance": {"from": said["provenance"]},
    }
    note = await ask(app, "POST", "/memory/raw", noted)
    app.note = note["id"]
    diary = {**noted, "diary": True, "agent_id": agent, "source_id": said["diary"]}
    await ask(app, "POST", "/memory/raw", diary)
    phoned = {**noted, "source_id": said["name like an ID"]}
    phoned = await ask(app, "POST", "/memory/raw", phoned)
    await ask(app, "GET", f"/memory/inspect/{phoned['id']}", None, user=app.owen)
    await ask(app, "GET", f"/memory/blame/{phoned['id']}", None)

    session = {
        "content": f"Decision: {find} {said['decided']} stays.",
        "source_title": f"{find} {said['session title']}",
        "domain": said["domain"],
        "persist": True,
    }
    await ask(app, "POST", "/context/reflect", session)
    reviewed = await ask(app, "POST", "/context/reflect", {**session, "persist_review": True})

    filters = {
        "participants": [said["participant"]],
        "labels": [said["label"]],
        "thread_id": said["thread"],
        "occurred_after": "2020-01-01T00:00:00Z",
    }
    await ask(app, "POST", "/memory/raw/recall", {"query": find})
    await ask(app, "POST", "/memory/raw/recall", {"query": said["query"], **filters})
    diaries = {"query": find, "diary": True, "agent_id": agent}
    await ask(app, "POST", "/memory/raw/recall", diaries)
    goal = {"goal": f"{find} {said['goal']}", "domain": said["domain"], "agent_id": agent}
    await ask(app, "POST", "/context/pack", {**goal, "goal": find, "limit": 50})
    await ask(app, "POST", "/context/pack", {**goal, "project": app.shared})

    correction = {
        "action": "mark_stale",
        "reason": said["correction reason"],
        "metadata": {said["metadata key"]: said["metadata"], "ticket": {"id": said["ticket"]}},
    }
    for path in ("corrections/preview", "corrections"):
        await ask(app, "POST", f"/memory/inspect/{app.note}/{path}", correction)
    refused = {**correction, "action": "supersede", "replacement_source_id": said["replacement"]}
    await ask(app, "POST", f"/memory/inspect/{app.note}/corrections", refused)
    await ask(app, "GET", f"/memory/blame/{app.note}", None)

    cited = {
        "cited_ids": [app.note, said["cited"]],
        "source_surface": said["citing surface"],
        "metadata": {said["cite key"]: said["cite metadata"]},
    }
    for body in (cited, {**cited, "misled": True}, {**cited, "project_id": app.shared}):
        await ask(app, "POST", "/memory/cite", body)

    shared = {"source_ids": [app.note, said["shared"]], "target_scope": "project"}
    shared |= {"target_scope_key": app.shared, "recipient_organization_id": said["recipient"]}
    for path in ("share/preview", "share"):
        await ask(app, "POST", f"/memory/{path}", shared)
    promoted = {"candidate_id": app.note, "domain": said["domain"]}
    for body in (promoted, {**promoted, "candidate_id": said["candidate"]}):
        await ask(app, "POST", "/memory/promote/preview", body, 200, 404)
        await ask(app, "POST", "/memory/promote", body, 200, 404)
    for candidate in reviewed["candidates"]:
        body = {**promoted, "candidate_id": candidate["persisted_id"]}
        await ask(app, "POST", "/memory/reflection/promote/preview", body, 200, 404)
        await ask(app, "POST", "/memory/reflection/review/auto", body, 200, 404)
        await ask(app, "POST", "/memory/reflection/promote", body, 200, 404)
    drain = {"dry_run": False, "archive_exceptions": True, "domain": said["domain"]}
    await ask(app, "POST", "/memory/reflection/review/drain", drain)

    decided = {"channel": f"#{said['channel']}", "thread": said["thread name"], "kind": "decision"}
    await ask(app, "POST", "/net/messages", {**decided, "body": f"{find} {said['message']}"})

    # A refusal repeats what was asked for.
    elsewhere = {"scope_key": said["scope key"], "memory_scope": "project"}
    asked = {"query": find, "project_id": said["project"]}
    await ask(app, "POST", "/memory/raw/recall", {**asked, **elsewhere}, 403)
    await ask(app, "POST", "/memory/raw/recall", asked, 403, 404)
    await ask(app, "POST", "/context/pack", {**goal, "project": said["project"]}, 403, 404)

    ada = app.member("ada")
    correction = {"action": said["correction action"], "reason": said["correction reason"]}
    manage = {"action": "correct_memory", "entity_id": app.note, "data": correction}
    for tool, body in (
        ("manage", manage),
        ("manage", {**manage, "data": {**correction, "action": "hide"}}),
        ("reflect", session),
        ("context", {**goal, "all_projects": True}),
    ):
        await ada.use(tool, body)
    return said


async def words_in_the_log(app: SimpleNamespace) -> Words:
    """Events that have words in every place, put straight into the store."""
    said = Words()
    agent = f"the helper of {said['agent']}"
    app.note = str(uuid4())
    app.project = f"proj_{uuid4().hex[:16]}"

    def event(action: str, scope: str | None = "private", **payload: Any) -> dict[str, Any]:
        return {
            "uuid": str(uuid4()),
            "organization_id": app.id,
            "user_id": app.ada,
            "action": action,
            "details": {"memory_scope": scope, "derived_ids": [app.note], **payload},
            "created_at": datetime.now(UTC),
        }

    corrected = {"policy_allowed": True, "policy_reason": said["correction reason"]}
    refused = f"{{'error': 'project_access_denied', 'project_id': '{said['project']}'}}"
    records = [
        event(
            "memory.remember",
            source_surface=said["capture surface"],
            source_ids=[f"reflection:{said['title']}", said["name like an ID"]],
            details={
                "agent_id": agent,
                "capture_flags": {"basis": said["basis"], "pinned": said["pinned"]},
                "channel": said["channel"],
                "thread": said["thread name"],
                "tag_count": 3,
            },
        ),
        event(
            "memory.recall",
            source_ids=[said["source name"], said["name like an ID"], app.note],
            details={
                "participants": [said["participant"]],
                "labels": [said["label"]],
                "thread_id": said["thread"],
                "result_count": 3,
            },
        ),
        event(
            "memory.context_pack",
            "project",
            scope_key=app.project,
            project_id=app.project,
            source_ids=[said["source title"], said["name like an ID"]],
            details={"domain": said["domain"], "agent_id": agent, "result_count": 3},
        ),
        event(
            "memory.correction.mark_stale",
            **corrected,
            details={"metadata": {said["metadata key"]: said["metadata"]}, "applied": True},
        ),
        event("memory.inspect", source_ids=[app.note, said["name like an ID"]]),
        event("memory.blame", source_ids=[app.note, said["name like an ID"]]),
        # Without a scope there is no telling whose memory it was.
        event(
            "memory.correction.hide",
            None,
            policy_reason=said["correction reason"],
            details={"metadata": {"note": said["metadata"]}},
        ),
        event(f"memory.correction.{said['correction action']}"),
        event(
            "memory.cite",
            "project",
            source_surface=said["citing surface"],
            source_ids=[said["cited"]],
            details={
                "metadata": {said["cite key"]: said["cite metadata"]},
                "usage": {
                    "cited_count": 3,
                    "session_key": f"{said['citing surface']}:0f",
                    "exclusions": [{"cited_id": said["cited"], "reason": "invalid_item_id"}],
                },
            },
        ),
        event("memory.reflect.dream_review", said["proposed scope"], scope_key=said["scope key"]),
        event("memory.policy_deny", policy_allowed=False, policy_reason=refused),
    ]
    await app.auth.execute_query("INSERT INTO audit_logs $records;", records=records)
    return said


@pytest.fixture
async def log(ways: SimpleNamespace) -> SimpleNamespace:
    """The log can be read by Owen, the owner, and by Vic, an admin."""
    ways.app.include_router(admin_routes.router, prefix="/api")
    await ways.auth.execute_query(
        "UPDATE organization_members SET role = 'admin' "
        "WHERE organization_id = $org AND user_id = $user;",
        org=ways.id,
        user=ways.vic,
    )
    return ways


async def read_log(app: SimpleNamespace, path: str, user: str, **filters: str) -> Any:
    query = "".join(f"&{name}={quote(value)}" for name, value in filters.items())
    answer = await call(app, "GET", f"{path}{query}", user=user)
    assert answer.status_code == 200, (path, answer.text)
    return answer


async def events(app: SimpleNamespace, path: str, **filters: str) -> list[dict[str, Any]]:
    return (await read_log(app, path, app.vic, **filters)).json()["events"]


@pytest.mark.parametrize("happened", [everything, words_in_the_log])
async def test_no_view_of_the_log_repeats_a_word(log: SimpleNamespace, happened: Any) -> None:
    said = await happened(log)

    for path in VIEWS:
        for reader in (log.owen, log.vic):
            shown = (await read_log(log, path, reader)).text
            assert log.note in shown
            assert [field for field, word in said.items() if word in shown] == [], path


@pytest.mark.parametrize("happened", [everything, words_in_the_log])
async def test_no_filter_confirms_a_word(log: SimpleNamespace, happened: Any) -> None:
    said = await happened(log)

    async def found(word: str) -> list[str]:
        asked = [
            *(("/memory/audit?limit=200", name) for name in FILTERS),
            ("/admin/audit?limit=200", "resource"),
            ("/admin/audit/export?format=json", "resource"),
        ]
        by_name = f"memory.correction.{word}"
        return [
            *[f"{path} {name}" for path, name in asked if await events(log, path, **{name: word})],
            *[path for path in VIEWS[:3] if await events(log, path, action=by_name)],
        ]

    assert {field: at for field, word in said.items() if (at := await found(word))} == {}
    assert len(await found(log.note)) == 4


async def test_no_word_is_stored(log: SimpleNamespace) -> None:
    said = await everything(log)

    # A live server keeps the events of the other tests in the same table.
    own = "SELECT * FROM audit_logs WHERE organization_id = $org;"
    stored = str(await log.auth.execute_query(own, org=log.id))

    assert log.note in stored
    assert [field for field, word in said.items() if word in stored] == []


async def test_events_with_words_still_show_their_ids_and_numbers(log: SimpleNamespace) -> None:
    await words_in_the_log(log)

    shown = {event["action"]: event for event in await events(log, VIEWS[0])}

    assert all(event["derived_ids"] == [log.note] for event in shown.values())
    assert shown["memory.remember"]["details"] == {"tag_count": 3}
    assert shown["memory.recall"]["source_ids"] == [log.note]
    assert shown["memory.context_pack"]["project_id"] == log.project
    assert len(await events(log, VIEWS[0], project_id=log.project)) == 1
    assert shown["memory.cite"]["details"] == {"usage": {"cited_count": 3}}
    assert shown["memory.correction.unknown"]["memory_scope"] == "private"


@pytest.mark.parametrize(("agent", "events_with_it"), [("night-shift", 5), ("plans a party", 0)])
async def test_events_name_an_agent_that_goes_by_one_word(
    log: SimpleNamespace, agent: str, events_with_it: int
) -> None:
    note = {"title": "Queue", "raw_content": "The queue has one worker."}
    diary = {"diary": True, "agent_id": agent}
    goal = {"goal": "queue", "agent_id": agent}
    await ask(log, "POST", "/memory/raw", {**note, **diary})
    await ask(log, "POST", "/memory/raw/recall", {"query": "queue", **diary})
    await ask(log, "POST", "/context/pack", goal)
    await log.member("ada").use("context", {**goal, "all_projects": True})
    space = await call(log, "POST", "/memory/spaces", user=log.owen, json={"name": "Queue"})
    preview = f"/memory/spaces/{space.json()['id']}/members/preview"
    await call(log, "POST", preview, user=log.owen, json={"target_principal_id": agent})

    for path in VIEWS:
        shown = (await read_log(log, path, log.owen)).text
        assert "memory.access.preview" in shown
        assert shown.count(agent) == events_with_it, path
    for path in VIEWS[1:3]:
        assert len(await events(log, path, resource=agent)) == events_with_it, path


async def test_inspecting_a_memory_repeats_no_word_of_its_events(log: SimpleNamespace) -> None:
    said = await everything(log)

    answer = await call(log, "GET", f"/memory/inspect/{log.note}", user=log.owen)
    shown = str(answer.json()["recent_audit_events"])

    assert log.note in shown
    assert [field for field, word in said.items() if word in shown] == []


async def test_inspect_and_blame_list_the_events_of_a_search_result(log: SimpleNamespace) -> None:
    note = {"title": "Queue", "raw_content": "The queue has one worker."}
    note = await ask(log, "POST", "/memory/raw", note, user=log.owen)
    other = {"title": "Other", "raw_content": "Another queue worker."}
    other = await ask(log, "POST", "/memory/raw", other, user=log.owen)
    pack = await ask(log, "POST", "/context/pack", {"goal": "queue worker"}, user=log.owen)
    found = f"raw_memory:{note['id']}"
    in_pack = {item["id"] for part in pack["sections"] for item in part["items"]}
    assert in_pack >= {found, f"raw_memory:{other['id']}"}
    for form in (note["id"], found, f"raw_capture:{note['id']}"):
        cited = [form, other["id"]]
        await ask(log, "POST", "/memory/cite", {"cited_ids": cited}, user=log.owen)
    # An older version logged the name that somebody gave to another memory.
    named_like_it = {
        "uuid": str(uuid4()),
        "organization_id": log.id,
        "action": "memory.remember",
        "details": {"source_ids": [found], "derived_ids": [other["id"]]},
        "created_at": datetime.now(UTC),
    }
    await log.auth.execute_query("INSERT INTO audit_logs $record;", record=named_like_it)
    # Older than the newest events that the other filters look through.
    for _ in range(100):
        await log_memory_audit_event(
            action="memory.recall",
            organization_id=log.id,
            user_id=log.owen,
            request=None,
            policy_allowed=True,
            policy_reason="private",
            derived_ids=[str(uuid4())],
        )

    inspected = await ask(log, "GET", f"/memory/inspect/{note['id']}", None, user=log.owen)
    blamed = await ask(log, "GET", f"/memory/blame/{note['id']}", None, user=log.owen)

    for source in (inspected, blamed["source"]):
        actions = {event["action"] for event in source["recent_audit_events"]}
        assert {"memory.remember", "memory.context_pack", "memory.cite"} <= actions
        assert "memory.recall" not in actions
        events_shown = {event["id"] for event in source["recent_audit_events"]}
        assert named_like_it["uuid"] not in events_shown
        named = [
            event["source_ids"]
            for event in source["recent_audit_events"]
            if event["action"] == "memory.cite"
        ]
        assert named == [[note["id"]]] * 3
        assert other["id"] not in str(source["recent_audit_events"])


async def test_a_refused_key_is_logged_with_the_reason_it_got(log: SimpleNamespace) -> None:
    _, secret = await api_key(log, log.ada, projects=[log.shared])
    asked = {"query": "queue", "project_id": log.other}
    bound = {"Authorization": f"Bearer {secret}"}

    answer = await call(log, "POST", "/memory/raw/recall", user=log.ada, json=asked, headers=bound)

    assert answer.json() == {"detail": "project_scope_denied"}
    [denied] = await events(log, VIEWS[0], action="memory.policy_deny")
    assert denied["policy_reason"] == "project_scope_denied"


async def test_administrators_read_the_metadata_of_corrections_in_projects(
    log: SimpleNamespace,
) -> None:
    remembered = {"title": "Queue", "raw_content": "The queue has one worker."}
    corrected = {"action": "mark_stale", "metadata": {"ticket": "OPS-12"}}
    for scope in (
        {"memory_scope": "project", "scope_key": log.shared},
        {"memory_scope": "private"},
    ):
        note = await ask(log, "POST", "/memory/raw", {**remembered, **scope})
        for path in ("corrections/preview", "corrections"):
            await ask(log, "POST", f"/memory/inspect/{note['id']}/{path}", corrected)

    for path in VIEWS:
        for reader in (log.owen, log.vic):
            shown = (await read_log(log, path, reader)).text
            assert shown.count("OPS-12") == 2, path
    ticket = await events(log, VIEWS[1], resource="OPS-12")
    assert {event["details"]["memory_scope"] for event in ticket} == {"project"}
