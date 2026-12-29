"""A text that an entry no longer has is not recalled beside the entry.

A saved memory is stored twice, as its text and as the entry made from it.
Whoever has the newer entry gets no old text in its place, whether the newer one
replaced the old entry or was saved under the same title. Runs on the embedded
engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.api.routes import session as session_routes
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.retrieval import _search_lifecycle
from sibyl_core.services import (
    content_client,
    content_raw_persistence,
    graph_write_authority,
)
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.source_observations import (
    SourceUnavailableError,
    load_source_observation,
)
from sibyl_core.services.surreal_content import get_raw_memory
from tests.test_cli_remember_store import sibyl
from tests.test_every_read_agrees_store import add, link, read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import stored_ids, world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

OLD, NEW = "heliotrope", "vermilion"
OLD_TEXT = f"After the storm drill the gate opens with {OLD}."
NEW_TEXT = f"The gate opens with {NEW}."
# Only the old text has these words, so an answer finds it by itself.
ASKED_FOR_THE_OLD = "storm drill"

type Save = Callable[..., Awaitable[str]]


@pytest.fixture(params=["mcp", "cli"])
def save(
    request: pytest.FixtureRequest,
    ways: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> Save:
    """Save a memory as somebody, and get the ID of its entry."""
    for variable in ("SIBYL_API_URL", "SIBYL_AUTH_TOKEN", "SIBYL_CONTEXT"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    ways.between_the_requests = AsyncMock()
    ways.app.include_router(session_routes.router, prefix="/api")

    async def over_mcp(
        name: str, title: str, text: str, project: str, replaces: str, kind: str, scope: str
    ) -> None:
        related = {"related_to": [f"supersedes:{replaces}"]} if replaces else {}
        said = {"title": title, "content": text, "kind": kind, "project": project}
        said |= {"memory_scope": scope}
        status, answer = await ways.member(name).use("remember", {**said, **related})
        assert status == 200, answer

    async def with_the_cli(
        name: str, title: str, text: str, project: str, replaces: str, kind: str, scope: str
    ) -> None:
        shown_to = ("--scope-key", project) if scope == "project" else ()
        place = ("--project", project, "--scope", scope, *shown_to)
        related = ("--related-to", f"supersedes:{replaces}") if replaces else ()
        said = ("remember", title, text, "--kind", kind, "--wait-searchable")
        done = await sibyl(ways, monkeypatch, getattr(ways, name), *said, *place, *related)
        assert done.exit_code == 0, (done.output, done.exception)

    async def saved(
        name: str,
        title: str,
        text: str,
        *,
        project: str | None = None,
        replaces: str = "",
        kind: str = "decision",
        scope: str = "project",
    ) -> str:
        way = over_mcp if request.param == "mcp" else with_the_cli
        await way(name, title, text, project or ways.shared, replaces, kind, scope)
        *_, entry = await named(ways, title, getattr(ways, name))
        return entry

    return saved


async def named(ways: SimpleNamespace, title: str, author: str) -> list[str]:
    rows = await ways.graph.client.execute_query(
        "SELECT uuid, created_at FROM entity WHERE name = $title "
        "AND attributes.principal_id = $author ORDER BY created_at;",
        title=title,
        author=author,
    )
    return [str(row["uuid"]) for row in rows]


async def said(ways: SimpleNamespace, name: str, question: str) -> dict[str, set[str]]:
    """Which of the two texts each answer to a question has, anywhere in it."""
    goal = {"goal": question, "limit": 50, "include_related": False}
    words = {"query": question, "limit": 50}
    place = {"memory_scope": "project", "scope_key": ways.shared}
    texts = {"types": ["raw_memory"], **place}
    caller = ways.member(name)
    asked = [
        ("pack", "/context/pack", goal),
        ("naive pack", "/context/pack", {**goal, "evidence": {"retrieval_mode": "naive"}}),
        ("search", "/search", words),
    ]
    if name != "vic":
        asked += [
            ("pack of the project", "/context/pack", {**goal, "project": ways.shared}),
            ("search for texts", "/search", {**words, **texts}),
            ("raw recall", "/memory/raw/recall", {**place, **words}),
        ]
    answers = {}
    for way, path, body in asked:
        answer = await caller.ask("POST", path, json=body)
        assert answer.status_code == 200, (way, answer.text)
        answers[way] = answer.text
    if name != "vic":
        bundle = f"/session/bundle?query={question}&project_ids={ways.shared}&memory_limit=20"
        started = await caller.ask("GET", bundle)
        assert started.status_code == 200, started.text
        answers["session start"] = started.text
    everywhere = {"all_projects": True}
    document = {"goal": question, "max_sections": 1}
    for tool, body in (
        ("context", {**goal, **everywhere}),
        ("search", {**words, **everywhere}),
        ("synthesis_plan", document),
        ("synthesis_draft", document),
    ):
        way = f"mcp {tool}"
        status, answers[way] = await caller.use(tool, body)
        assert status == 200, answers[way]
    return {way: {word for word in (OLD, NEW) if word in text} for way, text in answers.items()}


async def ways_to_find(ways: SimpleNamespace, name: str, question: str, word: str) -> set[str]:
    return {way for way, found in (await said(ways, name, question)).items() if word in found}


async def text_of(ways: SimpleNamespace, entry: str) -> str:
    return (await ways.graph.entity_manager.get(entry)).metadata["raw_memory_id"]


async def correct(
    ways: SimpleNamespace, memory: str, action: str, *, by: str = "ada", **more: Any
) -> None:
    body = {"action": action, "reason": "A drill.", **more}
    answer = await ways.member(by).ask("POST", f"/memory/inspect/{memory}/corrections", json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["applied"] is True, answer.text


async def purge(memory: str) -> None:
    """What is left of a deleted memory once its retention has passed."""
    async with content_client.surreal_content_client() as client:
        await client.execute_query("DELETE raw_captures WHERE uuid = $uuid;", uuid=memory)


async def recalled(ways: SimpleNamespace, name: str, **when: Any) -> str:
    place = {"memory_scope": "project", "scope_key": ways.shared}
    body = {"query": ASKED_FOR_THE_OLD, **place, **when}
    found = await ways.member(name).ask("POST", "/memory/raw/recall", json=body)
    assert found.status_code == 200, found.text
    return found.text


async def test_a_text_leaves_with_the_entry_that_was_replaced(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    old = await save("ada", title, OLD_TEXT)
    for name in ("ada", "grace"):
        assert {"pack", "mcp context"} <= await ways_to_find(ways, name, ASKED_FOR_THE_OLD, OLD)

    await save("ada", f"Newer {title}", NEW_TEXT, replaces=old)

    for name in ("ada", "grace"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()
        assert {"pack", "mcp context"} <= await ways_to_find(ways, name, title, NEW)


@pytest.mark.parametrize("cut", ["event", "passage"])
async def test_what_was_drawn_from_an_entry_leaves_with_it(
    ways: SimpleNamespace, save: Save, cut: str
) -> None:
    title = f"Gate {uuid4().hex}"
    lamp = "lamp from Zephyr Hardware"
    aside = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))
    text = BOUGHT.format(OLD) if cut == "event" else f"{aside}\n\n{BOUGHT.format(OLD)}"
    kind = "episode" if cut == "event" else "decision"
    old = await save("ada", title, text, kind=kind)
    pieces = await ways.graph.client.execute_query(
        "SELECT VALUE uuid FROM entity WHERE entity_type = $cut AND content CONTAINS $word;",
        cut=cut,
        word=OLD,
    )
    assert pieces
    # A name says what the entry said that mentioned it first.
    pieces += [each for each, fact in (await drawn_from(ways, old)).items() if "mentions Z" in fact]
    assert len(pieces) > (cut == "event")

    async def shown(name: str) -> set[str]:
        found = await ways.member(name).ask("POST", "/search", json={"query": lamp, "limit": 50})
        assert found.status_code == 200, found.text
        return {result["id"] for result in found.json()["results"]}

    # A pack shows what is linked to an entry beside it.
    visit = await add(ways, EntityType.EPISODE, "Yearly inventory", metadata=ways.in_project)
    for piece in pieces:
        await link(ways, visit, piece, RelationshipType.RELATED_TO)

    async def beside_the_visit(name: str) -> set[str]:
        goal = {"goal": "Yearly inventory", "limit": 50, "related_limit": 5}
        pack = await ways.member(name).ask("POST", "/context/pack", json=goal)
        assert pack.status_code == 200, pack.text
        items = [item for section in pack.json()["sections"] for item in section["items"]]
        [found] = [item for item in items if item["id"] == visit]
        return {related["id"] for related in found["related"]}

    async def assert_away() -> None:
        for name in ("ada", "grace"):
            assert await ways_to_find(ways, name, lamp, OLD) == set()
            assert not await shown(name) & {old, *pieces}
            assert not await beside_the_visit(name) & {*pieces}

    assert {*pieces} <= await shown("grace")
    assert {*pieces} <= await beside_the_visit("grace")
    newer = await save("ada", f"Newer {title}", "It opens with a key.", replaces=old, kind=kind)
    await assert_away()
    # The title is free again. What takes it over keeps the old entry away by itself.
    assert await save("ada", title, "It opens with a code.", kind=kind) != old
    await assert_away()
    await correct(ways, await text_of(ways, newer), "delete")
    await assert_away()


async def test_a_text_stays_with_those_who_cannot_open_what_replaced_its_entry(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    old = await save("ada", title, OLD_TEXT)
    before = await said(ways, "ada", ASKED_FOR_THE_OLD)
    assert all(before[way] == {OLD} for way in ("search for texts", "raw recall", "session start"))

    # Ada isn't in the project of the entry that replaces hers.
    newer = await save("grace", f"Newer {title}", NEW_TEXT, project=ways.secret)
    await link(ways, newer, old, RelationshipType.SUPERSEDES)

    assert await said(ways, "ada", ASKED_FOR_THE_OLD) == before
    assert await ways_to_find(ways, "ada", title, NEW) == set()
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()

    # An entry that is gone replaces nothing, so everybody needs the old one again.
    await ways.graph.entity_manager.delete(newer)
    assert {
        "pack",
        "mcp context",
        "search for texts",
        "raw recall",
        "session start",
    } <= await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)


@pytest.mark.parametrize(
    ("action", "comes_back"),
    [("delete", True), ("mark_wrong", True), ("mark_stale", False), ("hide", False)],
)
async def test_a_text_comes_back_when_its_entry_does(
    ways: SimpleNamespace, save: Save, action: str, comes_back: bool
) -> None:
    title = f"Gate {uuid4().hex}"
    old = await save("ada", title, OLD_TEXT)
    before = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    newer = await save("ada", f"Newer {title}", NEW_TEXT, replaces=old)
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()

    await correct(ways, await text_of(ways, newer), action)

    after = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    assert after == (before if comes_back else set())


async def test_the_first_text_of_a_title_does_not_come_back(
    ways: SimpleNamespace, save: Save
) -> None:
    """Neither while the entry has another text, nor after it was deleted."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    assert await save("ada", title, NEW_TEXT) == entry
    assert await text_of(ways, entry) != first

    for name in ("ada", "grace"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()
        assert {"pack", "mcp context"} <= await ways_to_find(ways, name, title, NEW)
    # Nobody outside the project gets either.
    assert set().union(*(await said(ways, "vic", title)).values()) == set()

    gone = await ways.member("grace").ask("DELETE", f"/entities/{entry}")
    assert gone.status_code == 204, gone.text
    for name in ("ada", "grace"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()

    # The text is still stored as it was, for the history of the memory.
    kept = await get_raw_memory(organization_id=ways.id, memory_id=first)
    assert kept.raw_content == OLD_TEXT


async def test_a_title_that_somebody_else_saves_leaves_both_texts(
    ways: SimpleNamespace, save: Save
) -> None:
    """Theirs is an entry of its own, and the first one says what it said."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    # A pack may show only one of two entries with the same title.
    asked_for_texts = {"search", "search for texts", "raw recall", "session start"}
    assert asked_for_texts <= await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD)
    assert await save("grace", title, NEW_TEXT) != entry
    assert asked_for_texts <= await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD)


async def test_taking_back_the_new_text_or_its_deletion_leaves_the_first_one_out(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    await save("ada", title, NEW_TEXT)
    second = await text_of(ways, entry)

    await correct(ways, second, "delete")
    assert set().union(*(await said(ways, "ada", title)).values()) == set()
    assert await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD) == set()
    await correct(ways, second, "restore")
    assert {"pack", "mcp context"} <= await ways_to_find(ways, "ada", title, NEW)
    # The first text can still be corrected, which doesn't make it the entry's again.
    await correct(ways, first, "revise", revised_content=f"{OLD_TEXT} So it was.")
    for question in (ASKED_FOR_THE_OLD, title):
        assert await ways_to_find(ways, "ada", question, OLD) == set()


@pytest.mark.parametrize(
    "action", ["mark_stale", "mark_wrong", "delete", "supersede", "mark_duplicate"]
)
async def test_a_correction_of_the_new_text_does_not_bring_back_the_first(
    ways: SimpleNamespace, save: Save, action: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    before = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    assert {"pack", "raw recall", "mcp context", "mcp synthesis_draft"} <= before
    await save("ada", title, NEW_TEXT)
    second = await text_of(ways, entry)
    other = await text_of(ways, await save("ada", f"Key {title}", "The key hangs on a hook."))
    named_too = {
        "supersede": {"replacement_source_id": other},
        "mark_duplicate": {"duplicate_of_source_id": other},
    }

    await correct(ways, second, action, **named_too.get(action, {}))

    for name in ("grace", "ada"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()


@pytest.mark.parametrize("action", ["delete", "redact"])
async def test_deleting_a_memory_takes_its_earlier_texts_along(
    ways: SimpleNamespace, save: Save, action: str
) -> None:
    """Whoever deletes it sees one entry, and may mean what an earlier text said."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    then = datetime.now(UTC).isoformat()
    made = {"project_id": ways.shared, "raw_source_ids": [first], "source_bindings": {first: 1}}
    summary = await add(ways, EntityType.EPISODE, "What the drill showed", metadata=made)
    for text in (NEW_TEXT, f"{NEW_TEXT} Since May."):
        await save("ada", title, text)
    last = await text_of(ways, entry)

    async def shown(name: str) -> dict[str, bool]:
        caller = ways.member(name)
        # Only the owner and the admins of the organization may inspect.
        inspected = await ways.member("owen").ask("GET", f"/memory/inspect/{first}")
        capture = await caller.ask("GET", f"/entities/captures/{first}")
        assert (inspected.status_code, capture.status_code) == (200, 200)
        search = {"query": ASKED_FOR_THE_OLD, "types": ["raw_memory"], "as_of": then}
        place = {"memory_scope": "project", "scope_key": ways.shared}
        found = await caller.ask("POST", "/search", json={**search, **place})
        about = await caller.ask("POST", "/search", json={"query": "What the drill showed"})
        drawn = await caller.ask("GET", "/graph/map")
        assert drawn.status_code == 200, drawn.text
        return {
            "map": summary in drawn.text,
            "summary": summary in about.text,
            "recall": OLD in await recalled(ways, name, as_of=then),
            "search": OLD in found.text,
            "inspect": OLD in inspected.text,
            "capture": OLD in capture.text,
        }

    everywhere = dict.fromkeys(("map", "recall", "search", "inspect", "capture", "summary"), True)
    for name in ("ada", "grace"):
        assert await shown(name) == everywhere
    await correct(ways, last, action)
    for name in ("ada", "grace"):
        assert await shown(name) == dict.fromkeys(everywhere, False)
    # Nor does anything take it as a source, such as a document or a copy for others.
    source = SourceIdentity(ways.id, SourceKind.RAW_CAPTURE, first)
    reader = SourceReadAuthority(principal_id=ways.ada, projects=frozenset({ways.shared}))
    with pytest.raises(SourceUnavailableError):
        await load_source_observation(source, reader, organization_id=ways.id)
    await correct(ways, last, "restore")
    for name in ("ada", "grace"):
        assert await shown(name) == everywhere
    await load_source_observation(source, reader, organization_id=ways.id)
    # The store forgets a deleted memory after a while, and brings nothing back by that.
    await correct(ways, last, action)
    await purge(last)
    assert await shown("ada") == dict.fromkeys(everywhere, False)


async def test_deleting_a_memory_leaves_what_somebody_else_wrote_before_it(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    then = datetime.now(UTC).isoformat()
    # Nobody gets the title of somebody else's entry. This is what one looks like
    # whose text was written by another person than the entry says.
    await ways.graph.client.execute_query(
        "UPDATE entity SET created_by = $who, attributes.principal_id = $who WHERE uuid = $entry;",
        who=ways.grace,
        entry=entry,
    )
    assert await save("grace", title, f"{NEW_TEXT} Soon.") == entry
    await save("grace", title, NEW_TEXT)
    last = await text_of(ways, entry)

    async def hers() -> list[bool]:
        capture = await ways.member("ada").ask("GET", f"/entities/captures/{first}")
        return [OLD in await recalled(ways, "ada", as_of=then), OLD in capture.text]

    await correct(ways, last, "delete", by="grace")

    assert await hers() == [True, True]
    assert await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD) == set()
    await purge(last)
    assert await hers() == [True, True]
    assert await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD) == set()


async def test_a_private_text_stays_with_its_author_when_the_shared_one_is_deleted(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT, scope="private")
    first = await text_of(ways, entry)
    then = datetime.now(UTC).isoformat()
    hers = {"memory_scope": "private", "scope_key": None}
    made = {"principal_id": ways.ada, "raw_source_ids": [first], "source_bindings": {first: 1}}
    summary = await add(
        ways,
        EntityType.EPISODE,
        "What the drill showed",
        created_by=ways.ada,
        metadata={**hers, **made},
    )
    assert OLD in await recalled(ways, "ada", **hers)
    assert await opens(ways, "ada", summary)

    assert await save("ada", title, NEW_TEXT) == entry

    # She can read the new text, so that is what recall has for her.
    assert OLD not in await recalled(ways, "ada", **hers)
    await correct(ways, await text_of(ways, entry), "delete", by="grace")
    assert OLD in await recalled(ways, "ada", **hers, as_of=then)
    assert await opens(ways, "ada", summary)
    capture = await ways.member("ada").ask("GET", f"/entities/captures/{first}")
    assert OLD in capture.text


async def test_a_text_stays_with_its_project_when_the_entry_moved_to_another(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    asked_for_texts = {"search for texts", "raw recall", "session start"}
    assert asked_for_texts <= await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD)
    # Ada isn't in the project that it moves to.
    to = {"metadata": {"project_id": ways.secret}}
    moved = await ways.member("grace").ask("PATCH", f"/entities/{entry}", json=to)
    assert moved.status_code == 200, moved.text

    assert await save("grace", title, NEW_TEXT, project=ways.secret) == entry

    assert await ways_to_find(ways, "ada", title, NEW) == set()
    assert asked_for_texts <= await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD)


async def test_what_was_made_from_a_text_stays_without_it(
    ways: SimpleNamespace, save: Save
) -> None:
    """A second save corrects nothing, so nobody loses a summary or a copy of the first."""
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    revision = (await get_raw_memory(organization_id=ways.id, memory_id=first)).revision
    made = {"project_id": ways.shared, "raw_source_ids": [first], "source_bindings": {first: 1}}
    summary = await add(ways, EntityType.EPISODE, "What the storm drill showed", metadata=made)

    await save("ada", title, NEW_TEXT)

    pack = await ways.member("ada").ask(
        "POST", "/context/pack", json={"goal": "What the storm drill showed", "limit": 50}
    )
    assert summary in json.dumps(pack.json()["sections"])
    kept = await get_raw_memory(organization_id=ways.id, memory_id=first)
    assert (kept.revision, kept.metadata.get("lifecycle_state")) == (revision, None)


BOUGHT = "I bought a {} lamp from Zephyr Hardware yesterday."


async def drawn_from(ways: SimpleNamespace, entry: str) -> dict[str, str]:
    """What an entry's links say, by the ID of the fact or the name that each leads to."""
    links = await ways.graph.relationship_manager.get_for_entity(entry, direction="outgoing")
    return {
        link.target_id: str(link.metadata["fact"])
        for link in links
        if link.metadata.get("auto_projected")
    }


async def neighbours(ways: SimpleNamespace, name: str, entry: str) -> str:
    status, answer = await ways.member(name).use("expand_neighbors", {"entity_ids": [entry]})
    assert status == 200, answer
    return answer


async def opens(ways: SimpleNamespace, name: str, entry: str) -> str | None:
    answer = await ways.member(name).ask("GET", f"/entities/{entry}")
    assert answer.status_code in (200, 404), answer.text
    return answer.text if answer.status_code == 200 else None


async def test_a_fact_leaves_with_the_text_that_it_was_drawn_from(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    before = await drawn_from(ways, entry)
    assert len(before) > 1
    assert any(fact == BOUGHT.format(OLD) for fact in before.values())
    assert OLD in await neighbours(ways, "grace", entry)

    assert await save("ada", title, BOUGHT.format(NEW), kind="episode") == entry

    for name in ("ada", "grace"):
        assert await ways_to_find(ways, name, "lamp from Zephyr Hardware", OLD) == set()
        assert OLD not in await neighbours(ways, name, entry)
        for fact in before:
            assert OLD not in (await opens(ways, name, fact) or "")
        assert {"search", "pack", "mcp context", "mcp synthesis_draft"} <= await ways_to_find(
            ways, name, "lamp from Zephyr Hardware", NEW
        )
    # Both texts name the shop, so its name is there, with what the new one says of it.
    now = await drawn_from(ways, entry)
    kept = before.keys() & now.keys()
    assert kept
    for each in kept:
        assert NEW in (await opens(ways, "grace", each) or "")

    await correct(ways, await text_of(ways, entry), "delete")

    assert await ways_to_find(ways, "grace", "lamp from Zephyr Hardware", OLD) == set()
    for fact in before:
        assert await opens(ways, "grace", fact) is None


async def test_a_name_that_another_memory_has_too_says_what_that_one_says(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    [shop] = [
        each for each, fact in (await drawn_from(ways, entry)).items() if "mentions Z" in fact
    ]

    await save("ada", title, "The gate opens with a key.", kind="episode")

    now = await drawn_from(ways, entry)
    assert shop not in now
    assert OLD not in str(now)
    assert await opens(ways, "grace", shop) is None
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    assert shop in await drawn_from(ways, other)
    opened = await opens(ways, "grace", shop) or ""
    assert NEW in opened
    assert OLD not in opened


async def test_a_link_to_the_name_of_another_memory_goes_with_its_text(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    theirs = await drawn_from(ways, other)
    assert theirs.keys() & (await drawn_from(ways, entry)).keys()

    await save("ada", title, "The gate opens with a key.", kind="episode")

    now = await drawn_from(ways, entry)
    assert not theirs.keys() & now.keys()
    assert OLD not in str(now)
    assert await drawn_from(ways, other) == theirs
    assert all([await opens(ways, "ada", each) for each in theirs])


async def test_a_text_that_another_entry_has_too_stays(ways: SimpleNamespace, save: Save) -> None:
    title = f"Gate {uuid4().hex}"
    first = await save("ada", title, OLD_TEXT)
    text = await text_of(ways, first)
    also = await add(
        ways,
        EntityType.PATTERN,
        f"Also {title}",
        created_by=ways.ada,
        metadata={"project_id": ways.shared, "raw_memory_id": text},
    )
    before = await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    assert "search for texts" in before

    await save("ada", f"Newer {title}", NEW_TEXT, replaces=first)
    assert "search for texts" in await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)
    await save("ada", title, NEW_TEXT)
    assert "search for texts" in await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD)

    await save("ada", f"Newest {title}", NEW_TEXT, replaces=also)
    assert await ways_to_find(ways, "grace", ASKED_FOR_THE_OLD, OLD) == set()


async def test_recall_of_an_earlier_time_has_the_text_of_that_time(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    then = datetime.now(UTC)
    await save("ada", title, NEW_TEXT)

    at_the_time = await recalled(ways, "ada", as_of=then.isoformat())
    assert OLD in at_the_time
    capture = await ways.member("ada").ask("GET", f"/entities/captures/{first}")
    for answer in (at_the_time, capture.text):
        assert "text_replaced" not in answer
    assert OLD not in await recalled(ways, "ada")
    # A text that its entry gets back is current again, also after two others.
    second = await text_of(ways, entry)
    await save("ada", title, f"{NEW_TEXT} Since May.")
    third = await text_of(ways, entry)
    await content_raw_persistence.mark_texts_replaced(
        ways.id, {third: first}, current=[first], before=datetime.now(UTC)
    )
    assert OLD in await recalled(ways, "ada")
    for text, follower in ((second, third), (third, first)):
        kept = await get_raw_memory(organization_id=ways.id, memory_id=text)
        assert kept.metadata["text_replaced_by"] == follower
    # Three texts that follow one another in a circle still get an answer.
    await correct(ways, second, "delete")
    assert OLD in await recalled(ways, "ada")


async def test_a_text_that_the_next_save_replaced_stays_away_when_its_own_ends_later(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, "The gate stays open.")
    retire = graph_write_authority._retire_replaced_texts
    waiting = [True]

    async def after_the_next_save(*args: Any) -> None:
        if waiting:
            waiting.clear()
            assert await save("ada", title, NEW_TEXT) == entry
        await retire(*args)

    monkeypatch.setattr(graph_write_authority, "_retire_replaced_texts", after_the_next_save)
    assert await save("ada", title, OLD_TEXT) == entry

    assert not waiting
    assert (await ways.graph.entity_manager.get(entry)).content == NEW_TEXT
    assert await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD) == set()
    assert "raw recall" in await ways_to_find(ways, "ada", title, NEW)


async def test_a_save_stands_when_the_old_text_cannot_be_marked(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    away = AsyncMock(side_effect=RuntimeError("the store is away"))
    monkeypatch.setattr(content_raw_persistence, "mark_texts_replaced", away)
    assert await save("ada", title, NEW_TEXT) == entry
    away.assert_awaited_once()
    assert (await ways.graph.entity_manager.get(entry)).content == NEW_TEXT


async def test_no_client_says_that_a_text_was_replaced(ways: SimpleNamespace) -> None:
    answer = await ways.member("ada").ask(
        "POST",
        "/memory/raw",
        json={
            "title": "Gate",
            "raw_content": OLD_TEXT,
            "memory_scope": "project",
            "scope_key": ways.shared,
            "metadata": {"text_replaced_at": "2020-01-01T00:00:00+00:00", "text_replaced_by": "x"},
        },
    )
    assert answer.status_code in {200, 201}, answer.text
    assert "search for texts" in await ways_to_find(ways, "ada", ASKED_FOR_THE_OLD, OLD)


async def test_recall_answers_while_the_graph_cannot_say_what_was_replaced(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save("ada", f"Gate {uuid4().hex}", OLD_TEXT)
    away = AsyncMock(side_effect=ConnectionError("the graph is away"))
    monkeypatch.setattr(_search_lifecycle, "get_surreal_graph_runtime", away)

    found = json.loads(await recalled(ways, "ada"))

    assert OLD in str(found["memories"])
    assert found["source_degraded"] is True
    assert found["source_failures"] == [
        {"source": "replaced_texts", "error_type": "ConnectionError"}
    ]
    bundle = f"/session/bundle?query={ASKED_FOR_THE_OLD}&project_ids={ways.shared}&memory_limit=20"
    assert OLD in (await ways.member("ada").ask("GET", bundle)).text


async def test_a_pack_asks_once_for_the_entries_of_all_its_texts(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = ways.member("ada")
    for number in range(12):
        said = {"title": f"Drill {number}", "content": f"Storm drill {number}.", "kind": "decision"}
        status, answer = await ada.use("remember", {**said, "project": ways.shared})
        assert status == 200, answer
    assert len(await stored_ids(ways)) >= 12
    asked = []
    execute = type(ways.graph.client).execute_query

    async def counted(self: Any, query: str, *args: Any, **params: Any) -> Any:
        if "idx_entity_raw_memory" in query:
            asked.append(query)
        return await execute(self, query, *args, **params)

    monkeypatch.setattr(type(ways.graph.client), "execute_query", counted)
    pack = await ada.ask("POST", "/context/pack", json={"goal": ASKED_FOR_THE_OLD, "limit": 50})
    assert pack.status_code == 200, pack.text
    assert len(asked) == 1
