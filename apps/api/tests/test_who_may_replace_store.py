"""Who may replace an entry, and from whom a replacement takes it away.

Replacing an entry takes it out of recall, as a correction does, so it asks for
the same right, by whatever way the request comes in. Those who can't open the
new entry keep the old one, and so does everybody once the new one is gone. Runs
on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.api.routes import memory as memory_routes
from sibyl.jobs import queue
from sibyl.jobs.lifecycle_repair import resolve_source_authority
from sibyl.mcp_tools import context as mcp_context
from sibyl_core import runtime_ports
from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.services import memory_embedding, revised_entries
from sibyl_core.services.memory_expiry import capture_expiry_stamp, expire_due_captures
from sibyl_core.services.surreal_content import get_raw_memory, save_raw_memory
from sibyl_core.tools import context as context_module, core as core_tools
from sibyl_core.tools.responses import AddResponse
from tests.test_every_named_entry_store import Caller, Jobs, stored
from tests.test_every_read_agrees_store import add, link, read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414


@pytest.fixture
def ways(read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The shared project that Grace maintains and Ada contributes to, over REST and MCP."""
    read.app.include_router(memory_routes.router, prefix="/api")

    def member(name: str) -> Caller:
        user = getattr(read, name)
        caller = Caller(read, EntityType.DECISION, name, token_for(read, user))
        caller.user = user
        monkeypatch.setattr(
            mcp_context, "get_access_token", lambda: SimpleNamespace(token=caller.token)
        )
        return caller

    # What a promoted entry was made from is proven as its author, whom the server looks up.
    monkeypatch.setattr(
        "sibyl_core.runtime_ports._source_authority_resolver", resolve_source_authority
    )
    # A correction isn't finished until a queue has the jobs for new facts and vectors.
    jobs = Jobs()
    for module in (memory_embedding, revised_entries):
        monkeypatch.setattr(module, "get_queue_port", lambda: runtime_ports._queue_port or jobs)
    read.member = member
    read.in_project = {"project_id": read.shared}
    return read


async def decision(app: SimpleNamespace, author: str, word: str, **metadata: Any) -> str:
    fields = {"created_by": getattr(app, author), "description": word}
    placed = {"project_id": app.shared, **metadata}
    return await add(app, EntityType.DECISION, f"Quasarwombat {word}", **fields, metadata=placed)


async def replace_over(
    way: str, app: SimpleNamespace, caller: Caller, old: str, **metadata: Any
) -> tuple[int, str]:
    """Ask for an entry that replaces another, and get the status and the answer."""
    words = f"Decision {uuid4().hex} stays."
    placed = {"project_id": app.shared, **metadata}
    related = {"related_to": [f"supersedes:{old}"]}
    entry = {"name": words, "content": words, "entity_type": "decision", "metadata": placed}
    said = {"title": words, "content": words, "project": app.shared, **related}
    if way in {"add", "remember", "reflect"}:
        kind = {"add": {"entity_type": "decision"}, "remember": {"kind": "decision"}}
        noted = {"content": words, "project": app.shared, "persist": True, **related}
        return await caller.use(way, {**said, **kind[way]} if way in kind else noted)
    if way == "links":
        own = await add(app, EntityType.DECISION, words, created_by=caller.user, metadata=placed)
        revision = (await app.graph.entity_manager.get(own)).revision
        path, body = f"/entities/{own}/links", {"expected_revision": revision, **related}
    elif way == "bulk":
        path, body = "/entities/bulk", {"entities": [{**entry, **related, "skip_conflicts": True}]}
    elif way == "the text before an entry":
        path = "/memory/raw"
        body = {
            "title": words,
            "raw_content": words,
            "memory_scope": "project",
            "scope_key": app.shared,
            "metadata": {"remember_kind": "decision", **placed},
            "provenance": related,
        }
    else:
        path, body = f"/entities?sync={way == 'saved at once'}", {**entry, **related}
    answer = await caller.ask("POST", path, json=body)
    return answer.status_code, answer.text


WAYS = (
    "saved at once",
    "saved later",
    "bulk",
    "links",
    "the text before an entry",
    "add",
    "remember",
    "reflect",
)


async def replaced(app: SimpleNamespace, old: str) -> bool:
    rows = await stored(app)
    return any(
        row.get("name") == RelationshipType.SUPERSEDES.value and row.get("target") == old
        for row in rows.values()
    )


@pytest.mark.parametrize("way", WAYS)
async def test_whoever_replaces_an_entry_may_correct_it(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    jobs = Jobs()
    monkeypatch.setattr(queue, "get_queue", lambda: jobs)
    theirs = await decision(ways, "grace", "ledger")
    ada = ways.member("ada")
    before = await stored(ways)

    status, answer = await replace_over(way, ways, ada, theirs)

    assert status in {403, 404}, answer
    assert "right to correct" in answer, answer
    assert theirs in answer
    kept = {row for row in await stored(ways) if row not in before}
    # The entry that asks for a link is the caller's own, and was there first.
    assert len(kept) == (1 if way == "links" else 0), kept
    assert not jobs.given

    # The author may replace it, and so may who maintains the project.
    for name, old in (("ada", await decision(ways, "ada", "canary")), ("grace", theirs)):
        status, answer = await replace_over(way, ways, ways.member(name), old)
        assert status in {200, 201}, (name, answer)


@pytest.mark.parametrize("way", WAYS)
async def test_an_entry_for_the_whole_organization_is_replaced_by_whoever_may_edit_it(
    ways: SimpleNamespace, way: str
) -> None:
    """Outside a project those are the owner and the admins, whoever wrote the entry."""
    ada = ways.member("ada")
    everybody = {"memory_scope": "organization", "project_id": None}
    for role in ("member", "admin", "owner"):
        await ways.auth.execute_query(
            "UPDATE organization_members SET role = $role "
            "WHERE organization_id = $org AND user_id = $user;",
            role=role,
            org=ways.id,
            user=ways.ada,
        )
        old = await decision(ways, "ada", role, **everybody)
        status, answer = await replace_over(way, ways, ada, old)
        hide = {"metadata": {"excluded_from_recall": True}}
        edited = await ada.ask("PATCH", f"/entities/{old}", json=hide)
        if role == "member":
            assert (status in {403, 404}, edited.status_code) == (True, 403), answer
            assert "the owner and admins of the organization" in answer
        else:
            assert (status in {200, 201}, edited.status_code) == (True, 200), (answer, edited.text)


async def test_an_entry_for_everybody_in_a_project_is_its_authors_and_maintainers_to_replace(
    ways: SimpleNamespace,
) -> None:
    everybody = {"memory_scope": "organization"}
    hers, theirs = [
        await decision(ways, author, "ledger", **everybody) for author in ("ada", "grace")
    ]
    retire = {"metadata": {"excluded_from_recall": True}}
    for name, old, may in (("ada", theirs, False), ("ada", hers, True), ("grace", theirs, True)):
        caller = ways.member(name)
        for way in ("saved at once", "add"):
            status, answer = await replace_over(way, ways, caller, old)
            assert (status in {200, 201}) is may, (name, way, answer)
            assert ("the maintainers of its project" in answer) is not may
        edited = await caller.ask("PATCH", f"/entities/{old}", json=retire)
        assert (edited.status_code == 200) is may, edited.text


@pytest.mark.parametrize("path", ["/memory/raw", "/entities"])
async def test_a_refused_text_can_be_sent_again(ways: SimpleNamespace, path: str) -> None:
    """A refusal keeps no claim on the request, so the answer stays the same."""
    theirs = await decision(ways, "grace", "ledger")
    words, related = "Quasarwombat again", [f"supersedes:{theirs}"]
    if path == "/entities":
        body = {
            "name": words,
            "content": words,
            "entity_type": "decision",
            "metadata": ways.in_project,
            "related_to": related,
        }
    else:
        body = {
            "title": words,
            "raw_content": words,
            "memory_scope": "project",
            "scope_key": ways.shared,
            "metadata": {"remember_kind": "decision", **ways.in_project},
            "provenance": {"related_to": related},
        }
    sent = {"json": body, "headers": {"Idempotency-Key": f"text-{uuid4()}"}}
    once = f"{path}?replay_interrupted=false"
    refused = [await call(ways, "POST", once, user=ways.ada, **sent) for _ in range(2)]
    assert [answer.status_code for answer in refused] == [403, 403], refused[1].text


async def test_a_plain_link_takes_no_right(ways: SimpleNamespace) -> None:
    theirs = await decision(ways, "grace", "ledger")
    ada = ways.member("ada")
    for related in (theirs, f"contradicts:{theirs}", f"supports:{theirs}"):
        answer = await ada.ask(
            "POST",
            "/entities?sync=true",
            json={
                "name": f"Decision {uuid4().hex}",
                "content": "Another view.",
                "entity_type": "decision",
                "metadata": ways.in_project,
                "related_to": [related],
            },
        )
        assert answer.status_code == 201, answer.text
    assert not await replaced(ways, theirs)


async def test_a_private_entry_is_its_readers_to_replace(ways: SimpleNamespace) -> None:
    """Whoever wrote it down, as a program does for somebody."""
    private = {"memory_scope": "private", "principal_id": ways.grace}
    hers = await decision(ways, "ada", "ledger", **private)
    grace = ways.member("grace")
    status, answer = await replace_over("saved at once", ways, grace, hers, memory_scope="private")
    assert status == 201, answer


def found_in(answer: dict[str, Any]) -> str:
    """What an answer found. Its account of how it searched names other entries too."""
    return json.dumps(answer.get("results") or answer.get("sections") or [])


async def searched_by(app: SimpleNamespace, name: str, *rows: str) -> set[tuple[str, ...]]:
    """Which of the entries each way to search the graph names."""
    answers = set()
    for enhanced in (True, False):
        words = {"query": "Quasarwombat", "limit": 50, "use_enhanced": enhanced}
        answer = await call(app, "POST", "/search", user=getattr(app, name), json=words)
        assert answer.status_code == 200, answer.text
        found = found_in(answer.json())
        answers.add(tuple(row for row in rows if row in found))
    return answers


async def found_by(
    app: SimpleNamespace, name: str, *rows: str, project: str | None = None
) -> set[tuple[str, ...]]:
    """Which of the entries each way to search names. One answer means that all of them agree."""
    words: dict[str, Any] = {"query": "Quasarwombat", "limit": 50}
    goal = {"goal": "Quasarwombat", "limit": 50, "include_related": False}
    place = {"project": project} if project else {}
    asked = [
        ("/search", {**words, **place}),
        ("/search", {**words, **place, "use_enhanced": False}),
        ("/context/pack", {**goal, **place}),
    ]
    if not project:
        asked.append(("/context/pack", {**goal, "evidence": {"retrieval_mode": "naive"}}))
    answers = set()
    for path, body in asked:
        answer = await call(app, "POST", path, user=getattr(app, name), json=body)
        assert answer.status_code == 200, (path, body, answer.text)
        found = found_in(answer.json())
        answers.add(tuple(row for row in rows if row in found))
    caller = app.member(name)
    for tool, body in (("search", words), ("context", goal)):
        status, told = await caller.use(tool, {**body, **(place or {"all_projects": True})})
        assert status == 200, told
        found = told.split('"diagnostics"')[0].split('"retrieval"')[0]
        answers.add(tuple(row for row in rows if f'"id":"{row}"' in found.replace(" ", "")))
    return answers


@pytest.mark.parametrize(
    ("audience", "for_ada", "for_grace"),
    [
        ({}, "new", "new"),
        ({"memory_scope": "private"}, "new", "old"),
        ({"project_id": "secret"}, "old", "new"),
        ({"raw_memory_id": "private"}, "new", "old"),
        ({"lifecycle_reconciliation_pending": True}, "old", "old"),
    ],
    ids=[
        "for the same readers",
        "for one reader",
        "in another project",
        "from a private capture",
        "that isn't finished",
    ],
)
async def test_an_entry_stays_with_those_who_cannot_open_the_new_one(
    ways: SimpleNamespace, audience: dict[str, Any], for_ada: str, for_grace: str
) -> None:
    from tests.test_scope_backfill_store import capture

    fields = dict(audience)
    if fields.get("project_id"):
        fields["project_id"] = ways.secret
    if fields.get("memory_scope"):
        fields["principal_id"] = ways.ada
    if fields.get("raw_memory_id"):
        fields["raw_memory_id"] = await capture(ways, ways.ada, "private")
    old = await decision(ways, "ada", "ledger")
    new = await decision(ways, "ada", "canary", **fields)
    await link(ways, new, old, RelationshipType.SUPERSEDES)
    shown = {"old": (old,), "new": (new,)}

    for name, theirs in (("ada", for_ada), ("grace", for_grace)):
        assert await found_by(ways, name, old, new) == {shown[theirs]}
        # Whoever asks for one project isn't told what was replaced from another.
        elsewhere = theirs == "new" and "project_id" in audience
        in_project = () if elsewhere else shown[theirs]
        assert await found_by(ways, name, old, new, project=ways.shared) == {in_project}


def gates(answer: Any) -> list[dict[str, Any]]:
    """Every account in an answer of what it checked and left out."""
    inner = answer.values() if isinstance(answer, dict) else answer
    found = [gate for value in inner if isinstance(value, dict | list) for gate in gates(value)]
    return [answer, *found] if isinstance(answer, dict) and "edge_rows_read" in answer else found


@pytest.mark.parametrize("path", ["/search", "/context/pack"])
@pytest.mark.parametrize("enhanced", [True, False])
async def test_an_answer_does_not_count_a_replacement_that_its_reader_cannot_open(
    ways: SimpleNamespace, path: str, enhanced: bool
) -> None:
    old = await decision(ways, "grace", "ledger")
    if path == "/search":
        body = {"query": "Quasarwombat", "limit": 50, "use_enhanced": enhanced}
    else:
        mode = {} if enhanced else {"evidence": {"retrieval_mode": "naive"}}
        body = {"goal": "Quasarwombat", "limit": 50, **mode}

    async def told(name: str) -> list[dict[str, Any]]:
        answer = await call(ways, "POST", path, user=getattr(ways, name), json=body)
        assert answer.status_code == 200, answer.text
        return gates(answer.json())

    before = {name: await told(name) for name in ("ada", "grace")}
    private = {"memory_scope": "private", "principal_id": ways.grace}
    new = await decision(ways, "grace", "canary", **private)
    await link(ways, new, old, RelationshipType.SUPERSEDES)

    assert await told("ada") == before["ada"]
    if path == "/search":
        assert await told("grace") != before["grace"]


async def test_a_pack_made_by_plain_search_knows_every_project_of_its_reader(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pack for one project falls back on search, and the new entry is in another one."""
    old = await decision(ways, "grace", "ledger")
    new = await decision(ways, "grace", "canary", project_id=ways.secret)
    await link(ways, new, old, RelationshipType.SUPERSEDES)
    monkeypatch.setattr(
        context_module, "_compile_native_sections", AsyncMock(side_effect=RuntimeError("away"))
    )
    asked = {"goal": "Quasarwombat", "project": ways.shared, "include_related": False}

    async def told(name: str) -> str:
        answer = await call(ways, "POST", "/context/pack", user=getattr(ways, name), json=asked)
        assert answer.status_code == 200, answer.text
        return found_in(answer.json())

    # Ada can't open the project that the new entry is in.
    assert old in await told("ada")
    for_grace = await told("grace")
    assert old not in for_grace
    assert new not in for_grace


async def test_an_entry_comes_back_when_the_new_one_moves_away_or_is_deleted(
    ways: SimpleNamespace,
) -> None:
    old = await decision(ways, "grace", "ledger")
    new = await decision(ways, "grace", "canary")
    await link(ways, new, old, RelationshipType.SUPERSEDES)
    assert await found_by(ways, "ada", old, new) == {(new,)}

    moved = await call(
        ways,
        "PATCH",
        f"/entities/{new}",
        user=ways.grace,
        json={"metadata": {"project_id": ways.secret}},
    )
    assert moved.status_code == 200, moved.text
    assert await found_by(ways, "ada", old, new) == {(old,)}
    assert await found_by(ways, "grace", old, new) == {(new,)}

    await ways.graph.entity_manager.delete(new)
    assert await found_by(ways, "grace", old, new) == {(old,)}

    again = await decision(ways, "grace", "beacon")
    await link(ways, again, old, RelationshipType.SUPERSEDES)
    assert await found_by(ways, "ada", old, again) == {(again,)}
    deleted = await call(ways, "DELETE", f"/entities/{again}", user=ways.grace)
    assert deleted.status_code == 204, deleted.text
    assert await found_by(ways, "ada", old, again) == {(old,)}


async def test_the_last_entry_of_a_line_is_the_one_a_reader_can_open(
    ways: SimpleNamespace,
) -> None:
    first, second = [await decision(ways, "grace", word) for word in ("ledger", "canary")]
    private = {"memory_scope": "private", "principal_id": ways.grace}
    third = await decision(ways, "grace", "beacon", **private)
    await link(ways, second, first, RelationshipType.SUPERSEDES)
    await link(ways, third, second, RelationshipType.SUPERSEDES)

    assert await found_by(ways, "ada", first, second, third) == {(second,)}
    assert await found_by(ways, "grace", first, second, third) == {(third,)}


@pytest.mark.parametrize("kind", [EntityType.DECISION, EntityType.PLAN])
async def test_a_pack_lists_the_related_entry_that_a_reader_still_needs(
    ways: SimpleNamespace, kind: EntityType
) -> None:
    """Also one of a kind that this pack doesn't search for itself, as a plan is."""
    anchor = await decision(ways, "ada", "anchor")
    fields = {"created_by": ways.ada, "metadata": ways.in_project}
    old = await add(ways, kind, "Ledger", **fields)
    new = await decision(ways, "ada", "canary", project_id=ways.secret)
    await link(ways, anchor, old, RelationshipType.RELATED_TO)
    await link(ways, new, old, RelationshipType.SUPERSEDES)

    for place in ({}, {"project": ways.shared}):
        body = {"goal": "Quasarwombat", "include_related": True, "limit": 50, **place}
        for name, listed in (("ada", True), ("grace", False)):
            answer = await call(ways, "POST", "/context/pack", user=getattr(ways, name), json=body)
            assert answer.status_code == 200, answer.text
            found = found_in(answer.json())
            assert anchor in found
            assert (old in found) is listed, (name, place)


async def remember(caller: Caller, word: str, **fields: Any) -> tuple[str, str]:
    """Save a decision, and return the entry and the capture behind it."""
    words = f"Quasarwombat {word} {uuid4().hex}"
    asked = {"title": words, "content": words, "kind": "decision", **fields}
    status, answer = await caller.use("remember", asked)
    assert status == 200, answer
    entry = re.search(r"decision_\w+", answer)
    assert entry is not None, answer
    row = await caller.app.graph.entity_manager.get(entry.group(0))
    return row.id, row.metadata["raw_memory_id"]


async def private_text(caller: Caller, word: str) -> str:
    body = {"title": word, "raw_content": f"Quasarwombat {word}", "memory_scope": "private"}
    answer = await caller.ask("POST", "/memory/raw", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def correct(caller: Caller, capture: str, action: str, **fields: Any) -> dict[str, Any]:
    answer = await caller.ask(
        "POST",
        f"/memory/inspect/{capture}/corrections",
        json={"action": action, "reason": "Seen since.", **fields},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["applied"] is True, answer.text
    return answer.json()


@pytest.mark.parametrize(
    ("action", "comes_back"),
    [
        ("mark_wrong", True),
        ("delete", True),
        ("mark_stale", False),
        ("hide", False),
        ("redact", False),
        ("supersede", False),
    ],
)
async def test_an_entry_comes_back_when_the_new_one_is_taken_back(
    ways: SimpleNamespace, action: str, comes_back: bool
) -> None:
    """A replacement that is hidden, out of date or replaced in turn still replaces."""
    grace = ways.member("grace")
    old, _ = await remember(grace, "ledger", project=ways.shared)
    related = [f"supersedes:{old}"]
    new, capture = await remember(grace, "canary", project=ways.shared, related_to=related)
    _, newest = await remember(grace, "beacon", project=ways.shared)
    fields = {"replacement_source_id": newest} if action == "supersede" else {}
    assert (await correct(grace, capture, action, **fields))["applied"] is True

    searched = {"query": "Quasarwombat", "limit": 50, "include_documents": False}
    for name in ("ada", "grace"):
        answer = await call(ways, "POST", "/search", user=getattr(ways, name), json=searched)
        found = found_in(answer.json())
        assert new not in found
        assert (old in found) is comes_back, (name, action)

    if comes_back:
        assert all(old in one for one in await found_by(ways, "ada", old, new))
        assert (await correct(grace, capture, "restore"))["applied"] is True
        answer = await call(ways, "POST", "/search", user=ways.grace, json=searched)
        found = found_in(answer.json())
        assert new in found
        assert old not in found


@pytest.mark.parametrize(
    ("action", "named"),
    [("supersede", "replacement_source_id"), ("mark_duplicate", "duplicate_of_source_id")],
)
async def test_a_correction_names_a_memory_with_as_many_readers(
    ways: SimpleNamespace, action: str, named: str
) -> None:
    grace = ways.member("grace")
    old, capture = await remember(grace, "ledger", project=ways.shared)
    _, same = await remember(grace, "beacon", project=ways.shared)
    behind_private, mine = [await private_text(grace, word) for word in ("canary", "harbor")]

    before = await stored(ways)
    for step in ("/preview", ""):
        answer = await grace.ask(
            "POST",
            f"/memory/inspect/{capture}/corrections{step}",
            json={"action": action, "reason": "Seen since.", named: behind_private},
        )
        assert answer.json()["allowed"] is False, answer.text
        assert answer.json()["reason"] == f"{named.removesuffix('_id')}_has_fewer_readers".replace(
            "duplicate_of_source", "duplicate_source"
        )
    status, told = await grace.use(
        "manage",
        {
            "action": "correct_memory",
            "entity_id": capture,
            "data": {"action": action, "reason": "Seen since.", named: behind_private},
        },
    )
    assert status == 200
    assert "Name one with the same readers, or revise this one" in told
    assert await stored(ways) == before
    assert (old,) in await found_by(ways, "ada", old)

    assert (await correct(grace, capture, action, **{named: same}))["applied"] is True
    # What only she can read is hers to replace with anything that she can read.
    assert (await correct(grace, behind_private, action, **{named: mine}))["applied"] is True
    assert (await correct(grace, mine, action, **{named: same}))["applied"] is True


async def let_time_pass(app: SimpleNamespace, capture: str) -> None:
    """The memory's time is over, and the server's schedule hasn't run yet."""
    text = await get_raw_memory(organization_id=app.id, memory_id=capture)
    assert text is not None
    assert text.metadata["expires_at"] > capture_expiry_stamp(datetime.now(UTC))
    over = capture_expiry_stamp(datetime.now(UTC) - timedelta(minutes=1))
    await save_raw_memory(replace(text, metadata={**text.metadata, "expires_at": over}))


@pytest.mark.parametrize("by_hand", ["never", "before", "after", "restored", "restored and again"])
async def test_an_entry_comes_back_when_the_new_one_runs_out(
    ways: SimpleNamespace, by_hand: str
) -> None:
    """A temporary replacement lasts for its time. Marking one out of date is for good."""
    ada = ways.member("ada")
    old, _ = await remember(ada, "ledger", project=ways.shared)
    fields = {"project": ways.shared, "related_to": [f"supersedes:{old}"]}
    new, capture = await remember(ada, "canary", expires="1m", **fields)

    async def found() -> set[tuple[str, ...]]:
        return {one for name in ("ada", "grace") for one in await searched_by(ways, name, old, new)}

    if by_hand == "before":
        assert (await correct(ada, capture, "mark_stale", reason="expired"))["applied"] is True
    await let_time_pass(ways, capture)
    if by_hand == "after":
        assert (await correct(ada, capture, "mark_stale"))["applied"] is True
    # It holds until the schedule has run, however long that takes.
    assert await found() == {() if by_hand in {"before", "after"} else (new,)}
    assert len((await expire_due_captures()).expired) == 1
    if by_hand.startswith("restored"):
        assert await found() == {(old,)}
        assert (await correct(ada, capture, "restore"))["applied"] is True
        assert await found() == {(new,)}
    if by_hand == "restored and again":
        assert (await correct(ada, capture, "mark_stale"))["applied"] is True

    expected = {"never": (old,), "restored": (new,)}.get(by_hand, ())
    assert await found() == {expected}
    if expected:
        for name in ("ada", "grace"):
            assert all(expected[0] in one for one in await found_by(ways, name, old, new))


async def save_with_the_cli(caller: Caller, title: str, content: str, **fields: Any) -> dict:
    """What `sibyl remember` sends: the text, and then the entry that names it."""
    text = await caller.ask(
        "POST",
        "/memory/raw",
        json={
            "title": title,
            "raw_content": content,
            "metadata": {
                "capture_mode": "remember",
                "remember_kind": "decision",
                "project_id": caller.app.shared,
            },
            "provenance": {"remember_kind": "decision", "related_to": []},
            **fields,
        },
    )
    assert text.status_code == 200, text.text
    entry = await caller.ask(
        "POST",
        "/entities?scope_from_default=true",
        json={
            "name": title,
            "content": content,
            "entity_type": "decision",
            "metadata": {
                "capture_mode": "remember",
                "remember_kind": "decision",
                "project_id": caller.app.shared,
                "memory_scope": text.json()["memory_scope"],
                "scope_key": text.json()["scope_key"],
                "raw_memory_id": text.json()["id"],
            },
        },
    )
    assert entry.status_code == 201, entry.text
    return entry.json()


async def freeze(
    ways: SimpleNamespace, way: str, title: str, text: str, expires: str | None, **asked: Any
) -> tuple[str, str, str | None]:
    """Ada saves it. Returns the entry, the memory behind it, and the end that both have."""
    ada = ways.member("ada")
    if way == "mcp":
        asked |= {"title": title, "content": text, "kind": "decision", "project": ways.shared}
        status, answer = await ada.use("remember", asked | {"expires": expires})
        assert status == 200, answer
        found = re.search(r"decision_\w+", answer)
        assert found is not None, answer
        entry = found.group(0)
    else:
        if way == "cli, scope named":
            asked |= {"memory_scope": "project", "scope_key": ways.shared}
        if expires is not None:
            asked["expires_in"] = expires
        saved = await save_with_the_cli(ada, title, text, **asked)
        entry, answer = saved["id"], str(saved)
    memory, end = await end_of(ways, entry)
    assert memory.raw_content == text
    assert end is None or end in answer
    return entry, memory.id, end


async def end_of(ways: SimpleNamespace, entry: str) -> tuple[Any, str | None]:
    row = await ways.graph.entity_manager.get(entry)
    memory = await get_raw_memory(organization_id=ways.id, memory_id=row.metadata["raw_memory_id"])
    assert memory is not None
    end = memory.metadata.get("expires_at")
    assert row.metadata.get("expires_at") == end
    return memory, end


@pytest.mark.parametrize("way", ["mcp", "cli", "cli, scope named"])
@pytest.mark.parametrize("then", ["says nothing", "says never", "says 3h", "is late"])
async def test_a_temporary_entry_ends_when_it_was_said_to(
    ways: SimpleNamespace, way: str, then: str
) -> None:
    """Saving a title again leaves its end as it is, unless the save names another."""
    title = f"Quasarwombat freeze {uuid4().hex}"
    entry, old, end = await freeze(ways, way, title, "Nobody deploys until six.", "2h")
    assert end is not None
    if then == "is late":
        await run_out(ways, old)

    named = {"says never": "never", "says 3h": "3h"}.get(then)
    text = "Nobody deploys until six, except Grace."
    again, new, new_end = await freeze(ways, way, title, text, named)

    # What has run out is not edited any more. The same words make a new entry.
    assert (again == entry) is (then != "is late")
    if then == "says nothing":
        assert new_end == end
    elif then == "says 3h":
        assert new_end is not None
        assert new_end > end
    else:
        assert new_end is None
    if new_end:
        await let_time_pass(ways, new)
    await expire_due_captures()
    assert await searched_by(ways, "grace", again) == {() if new_end else (again,)}


@pytest.mark.parametrize("way", ["mcp", "cli"])
async def test_a_date_that_only_the_entry_shows_ends_nothing(
    ways: SimpleNamespace, way: str
) -> None:
    """Releases before this one kept it there when the title was saved again without an end."""
    title = f"Quasarwombat freeze {uuid4().hex}"
    entry, _, _ = await freeze(ways, way, title, "Nobody deploys on Fridays.", None)
    soon = capture_expiry_stamp(datetime.now(UTC) + timedelta(hours=1))
    await ways.graph.entity_manager.update(entry, {"metadata": {"expires_at": soon}})

    again, _, end = await freeze(ways, way, title, "Nobody deploys on Fridays, ever.", None)

    assert (again, end) == (entry, None)


async def test_an_edit_that_brings_no_text_of_its_own_leaves_the_end(
    ways: SimpleNamespace,
) -> None:
    title = f"Quasarwombat freeze {uuid4().hex}"
    entry, _, end = await freeze(ways, "mcp", title, "Nobody deploys until six.", "2h")

    asked = {"title": title, "content": "Until seven.", "entity_type": "decision"}
    status, answer = await ways.member("ada").use("add", asked | {"project": ways.shared})

    assert status == 200, answer
    assert (await ways.graph.entity_manager.get(entry)).content == "Until seven."
    assert (await end_of(ways, entry))[1] == end


@pytest.mark.parametrize("meanwhile", ["nothing", "kept for good", "it ran out", "it is due"])
async def test_a_retried_save_has_the_end_of_the_text_that_it_finishes(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """The first run stored the text, and broke off before it wrote the entry."""
    title = f"Quasarwombat freeze {uuid4().hex}"
    entry, old, end = await freeze(ways, "mcp", title, "Nobody deploys until six.", "2h")
    ada = ways.member("ada")
    text = "Nobody deploys until six, except Grace."
    asked = {"title": title, "content": text, "kind": "decision", "project": ways.shared}
    with monkeypatch.context() as broken:
        breaks_off = AsyncMock(
            return_value=AddResponse(
                success=False,
                id=None,
                message="broke off",
                timestamp=datetime.now(UTC),
                failure="unfinished",
            )
        )
        broken.setattr(core_tools, "add", breaks_off)
        _, answer = await ada.use("remember", asked | {"idempotency_key": "freeze"})
    assert "broke off" in answer
    unfinished = re.search(r"raw_memory_id\W+([0-9a-f-]{36})", answer)
    assert unfinished is not None, answer
    if meanwhile == "kept for good":
        await freeze(ways, "mcp", title, "Nobody deploys, for now.", "never")
    elif meanwhile == "it ran out":
        await run_out(ways, old, unfinished.group(1))
    elif meanwhile == "it is due":
        await let_time_pass(ways, unfinished.group(1))

    again, memory, left = await freeze(ways, "mcp", title, text, None, idempotency_key="freeze")

    if meanwhile.startswith("it "):
        # Nobody can read the first text any more, or won't soon. So the retry saves it again.
        assert memory != unfinished.group(1)
        assert left == (end if meanwhile == "it is due" else None)
        await expire_due_captures()
        assert await searched_by(ways, "grace", again) == {(again,)}
    else:
        assert (again, memory, left) == (entry, unfinished.group(1), end)


async def run_out(app: SimpleNamespace, *captures: str) -> None:
    for capture in captures:
        await let_time_pass(app, capture)
    assert len((await expire_due_captures()).expired) == len(captures)


@pytest.mark.parametrize(
    ("then", "ada_finds", "grace_finds"),
    [
        ("holds", "third", "third"),
        ("is somebody else's", "first", "third"),
        ("runs out", "first", "first"),
        ("delete", "first", "first"),
        ("mark_wrong", "first", "first"),
        ("mark_stale", None, None),
    ],
)
async def test_an_entry_that_ran_out_hands_its_place_to_the_one_that_prolonged_it(
    ways: SimpleNamespace, then: str, ada_finds: str | None, grace_finds: str | None
) -> None:
    """Frozen until five, then until eight. At five the usual answer stays away."""
    grace = ways.member("grace")
    first, _ = await remember(grace, "ledger", project=ways.shared)
    fields = {"project": ways.shared, "expires": "1m"}
    second, short = await remember(grace, "canary", related_to=[f"supersedes:{first}"], **fields)
    if then == "is somebody else's":
        fields["project"] = ways.secret
    third, longer = await remember(grace, "beacon", **fields)
    await link(ways, third, second, RelationshipType.SUPERSEDES)
    await run_out(ways, short)
    if then == "runs out":
        await run_out(ways, longer)
    elif then in {"delete", "mark_wrong", "mark_stale"}:
        assert (await correct(grace, longer, then))["applied"] is True

    ids = {"first": first, "third": third}
    for name, finds in (("ada", ada_finds), ("grace", grace_finds)):
        found = await found_by(ways, name, first, second, third)
        assert found == {(ids[finds],) if finds else ()}, name


async def test_a_line_that_ran_out_piece_by_piece_leaves_the_last_that_holds(
    ways: SimpleNamespace,
) -> None:
    ada, short = ways.member("ada"), []
    line = [(await remember(ada, "ledger", project=ways.shared))[0]]
    for word in ("canary", "beacon", "lantern"):
        related = {"related_to": [f"supersedes:{line[-1]}"], "expires": "1m"}
        entry, capture = await remember(ada, word, project=ways.shared, **related)
        line.append(entry)
        short.append(capture)

    await run_out(ways, short[1])
    assert await searched_by(ways, "ada", *line) == {(line[3],)}
    await run_out(ways, short[0])
    assert await searched_by(ways, "ada", *line) == {(line[3],)}
    await run_out(ways, short[2])
    assert await searched_by(ways, "ada", *line) == {(line[0],)}


async def test_a_line_with_forks_counts_each_link_once(ways: SimpleNamespace) -> None:
    """However many ways lead to an entry, the link into it is one."""
    ada, short = ways.member("ada"), []
    first, _ = await remember(ada, "ledger", project=ways.shared)
    line, before = [first], [first]
    for _ in range(5):
        related = {"related_to": [f"supersedes:{old}" for old in before], "expires": "1m"}
        pair = [await remember(ada, "canary", project=ways.shared, **related) for _ in range(2)]
        before = [entry for entry, _ in pair]
        line += before
        short += [capture for _, capture in pair]
    links = [f"supersedes:{old}" for old in before]
    last, _ = await remember(ada, "beacon", project=ways.shared, related_to=links)
    await run_out(ways, *short)

    assert await searched_by(ways, "ada", *line, last) == {(last,)}
    body = {"query": "Quasarwombat", "limit": 50, "use_enhanced": False}
    answer = await call(ways, "POST", "/search", user=ways.ada, json=body)
    counts = [gate["edge_rows_read"] for gate in gates(answer.json())]
    assert counts == [2], "both links of the last entry, for the first one"


async def test_an_entry_that_its_reader_never_had_hands_nothing_on(ways: SimpleNamespace) -> None:
    """It didn't take the old one from them, so what replaced it doesn't either."""
    grace = ways.member("grace")
    first, _ = await remember(grace, "ledger", project=ways.shared)
    second, short = await remember(grace, "canary", project=ways.secret, expires="1m")
    third, _ = await remember(grace, "beacon", project=ways.shared)
    await link(ways, second, first, RelationshipType.SUPERSEDES)
    await link(ways, third, second, RelationshipType.SUPERSEDES)
    for step in ("in force", "ran out"):
        if step == "ran out":
            await run_out(ways, short)
        assert await searched_by(ways, "ada", first, third) == {(first, third)}, step
        assert await searched_by(ways, "grace", first, third) == {(third,)}, step


@pytest.mark.parametrize("circle", ["back to the first", "between those that ran out"])
async def test_a_circle_takes_no_entry_from_everybody(ways: SimpleNamespace, circle: str) -> None:
    ada = ways.member("ada")
    first, _ = await remember(ada, "ledger", project=ways.shared)
    fields = {"project": ways.shared, "expires": "1m"}
    second, one = await remember(ada, "canary", related_to=[f"supersedes:{first}"], **fields)
    third, two = await remember(ada, "beacon", related_to=[f"supersedes:{second}"], **fields)
    last = first if circle == "back to the first" else second
    await link(ways, last, third, RelationshipType.SUPERSEDES)

    await run_out(ways, one, two)
    assert await found_by(ways, "ada", first, second, third) == {(first,)}


@pytest.mark.parametrize(
    ("action", "named", "reason"),
    [
        ("supersede", "replacement_source_id", "replacement_source_runs_out"),
        ("mark_duplicate", "duplicate_of_source_id", "duplicate_source_runs_out"),
    ],
)
async def test_a_mark_that_stays_names_a_memory_that_stays(
    ways: SimpleNamespace, action: str, named: str, reason: str
) -> None:
    grace = ways.member("grace")
    old, marked = await remember(grace, "ledger", project=ways.shared)
    passing_entry, passing = await remember(grace, "canary", project=ways.shared, expires="1m")
    made_from_it = await made_of(ways, passing)

    before = await stored(ways)
    for other in (passing, made_from_it):
        asked = {"action": action, "reason": "Seen since.", named: other}
        path = f"/memory/inspect/{marked}/corrections"
        for step in ("/preview", ""):
            answer = await grace.ask("POST", path + step, json=asked)
            assert (answer.json()["allowed"], answer.json()["reason"]) == (False, reason)
        sent = {"action": "correct_memory", "entity_id": marked, "data": asked}
        status, told = await grace.use("manage", sent)
        assert status == 200
        assert "with supersedes:<id> in related_to" in told
    assert await stored(ways) == before

    # What it says to do instead hides the entry and its text, until the new one expires.
    text = f"raw_memory:{marked}"
    before_the_link = await found_by(ways, "ada", old, text)
    assert all(old in one for one in before_the_link)
    await link(ways, passing_entry, old, RelationshipType.SUPERSEDES)
    assert await found_by(ways, "ada", old, text) == {()}

    await let_time_pass(ways, passing)
    assert len((await expire_due_captures()).expired) == 1
    assert await found_by(ways, "ada", old, text) == before_the_link


async def made_of(app: SimpleNamespace, *notes: str) -> str:
    """A text of the shared project that was made from others, as a summary is."""
    from tests.test_scope_backfill_store import capture

    summary = await capture(app, app.ada, "project", app.shared)
    text = await get_raw_memory(organization_id=app.id, memory_id=summary)
    assert text is not None
    await save_raw_memory(replace(text, metadata={**text.metadata, "raw_source_ids": [*notes]}))
    return summary


async def promoted(caller: Caller, capture: str, *, supersedes: str | None = None) -> str:
    """Publish a private text to the shared project, and return the entry."""
    answer = await caller.ask(
        "POST",
        "/memory/promote",
        json={
            "candidate_id": capture,
            "promote_to_scope": "project",
            "promote_to_scope_key": caller.app.shared,
            "project": caller.app.shared,
        },
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["success"], answer.text
    entry = answer.json()["promoted_id"]
    if supersedes:
        await link(caller.app, entry, supersedes, RelationshipType.SUPERSEDES)
    return entry


@pytest.mark.parametrize(
    ("action", "comes_back"), [("mark_stale", False), ("hide", False), ("mark_wrong", True)]
)
async def test_an_entry_made_from_a_private_text_replaces_for_all_its_readers(
    ways: SimpleNamespace, action: str, comes_back: bool
) -> None:
    """What becomes of the text is the same for whoever can't read that text."""
    ada = ways.member("ada")
    old = await decision(ways, "ada", "ledger")
    capture = await private_text(ada, "canary")
    new = await promoted(ada, capture, supersedes=old)
    for name in ("ada", "grace"):
        assert await searched_by(ways, name, old, new) == {(new,)}

    assert (await correct(ada, capture, action))["applied"] is True
    for name in ("ada", "grace"):
        assert await searched_by(ways, name, old, new) == {(old,) if comes_back else ()}, name


async def test_an_entry_comes_back_when_the_new_one_cannot_be_proven_any_more(
    ways: SimpleNamespace,
) -> None:
    """What a private text became is served for as long as its author may read that text."""
    old = await decision(ways, "grace", "ledger")
    capture = await private_text(ways.member("ada"), "canary")
    new = await promoted(ways.member("ada"), capture, supersedes=old)
    assert await searched_by(ways, "grace", old, new) == {(new,)}

    await ways.auth.execute_query(
        "DELETE organization_members WHERE organization_id = $org AND user_id = $user;",
        org=ways.id,
        user=ways.ada,
    )
    assert await searched_by(ways, "grace", old, new) == {(old,)}


@pytest.mark.parametrize("notes", ["private", "deleted", "out of date"])
async def test_an_entry_made_from_a_summary_replaces_as_far_as_its_notes_reach(
    ways: SimpleNamespace, notes: str
) -> None:
    from tests.test_scope_backfill_store import capture

    shared = ("project", ways.shared)
    note = await capture(ways, ways.ada, *(("private",) if notes == "private" else shared))
    summary = await made_of(ways, note)
    old = await decision(ways, "ada", "ledger")
    new = await decision(ways, "ada", "canary", raw_memory_id=summary)
    await link(ways, new, old, RelationshipType.SUPERSEDES)
    if notes != "private":
        action = "delete" if notes == "deleted" else "mark_stale"
        assert (await correct(ways.member("ada"), note, action))["applied"] is True

    expected = {
        "private": {"ada": (new,), "grace": (old,)},
        "deleted": {"ada": (old,), "grace": (old,)},
        "out of date": {"ada": (), "grace": ()},
    }[notes]
    for name, theirs in expected.items():
        assert await searched_by(ways, name, old, new) == {theirs}, name
