"""Who may replace an entry, and from whom a replacement takes it away.

Replacing an entry takes it out of recall, as a correction does, so it asks for
the same right, by whatever way the request comes in. Those who can't open the
new entry keep the old one, and so does everybody once the new one is gone. Runs
on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.routes import memory as memory_routes
from sibyl.jobs import queue
from sibyl.mcp_tools import context as mcp_context
from sibyl_core.models.entities import EntityType, RelationshipType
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


async def test_a_refused_text_can_be_sent_again(ways: SimpleNamespace) -> None:
    """A refusal keeps no claim on the request, so the answer stays the same."""
    theirs = await decision(ways, "grace", "ledger")
    body = {
        "title": "Quasarwombat again",
        "raw_content": "Quasarwombat again",
        "memory_scope": "project",
        "scope_key": ways.shared,
        "metadata": {"remember_kind": "decision", **ways.in_project},
        "provenance": {"related_to": [f"supersedes:{theirs}"]},
    }
    path = "/memory/raw?replay_interrupted=false"
    sent = {"json": body, "headers": {"Idempotency-Key": f"text-{uuid4()}"}}
    refused = [await call(ways, "POST", path, user=ways.ada, **sent) for _ in range(2)]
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
        answers.add(tuple(row for row in rows if f'"id": "{row}"' in found))
    return answers


@pytest.mark.parametrize(
    ("audience", "for_ada", "for_grace"),
    [
        ({}, "new", "new"),
        ({"memory_scope": "private"}, "new", "old"),
        ({"project_id": "secret"}, "old", "new"),
        ({"raw_memory_id": "private"}, "new", "old"),
    ],
    ids=["for the same readers", "for one reader", "in another project", "from a private capture"],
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


async def test_a_pack_lists_the_related_entry_that_a_reader_still_needs(
    ways: SimpleNamespace,
) -> None:
    anchor = await decision(ways, "ada", "anchor")
    fields = {"created_by": ways.ada, "metadata": ways.in_project}
    old = await add(ways, EntityType.DECISION, "Ledger", **fields)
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
