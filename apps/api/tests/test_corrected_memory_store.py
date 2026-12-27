"""A corrected memory is found by its new text, by whoever found it before.

Its entry keeps the ID that others have linked to. Runs on the embedded engine
and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.jobs import entities as entity_jobs
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.memory_extraction import ExtractedMemoryEntity
from sibyl_core.projection import project_memory_entity
from sibyl_core.projection.memory import project_extracted_memory_entities
from sibyl_core.projection.passages import possible_passage_ids
from sibyl_core.services import memory_lineage, revised_entries
from sibyl_core.services.surreal_content import get_raw_memory
from tests.test_every_read_agrees_store import link
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    Caller,
    correct,
    found_in,
    promoted,
    read as read,  # noqa: PLC0414
    remember,
    ways as ways,  # noqa: PLC0414
)


async def found(app: SimpleNamespace, name: str, words: str) -> dict[str, str]:
    """What each way to look for some words answers this member."""
    query = {"query": words, "limit": 50}
    goal = {"goal": words, "limit": 50, "include_related": False}
    answers = {}
    for way, path, body in (
        ("search", "/search", query),
        ("plain search", "/search", {**query, "use_enhanced": False}),
        ("search in the project", "/search", {**query, "project": app.shared}),
        ("context", "/context/pack", goal),
        ("context of the project", "/context/pack", {**goal, "project": app.shared}),
    ):
        answer = await call(app, "POST", path, user=getattr(app, name), json=body)
        if name == "vic" and body.get("project"):
            assert answer.status_code == 403, (way, answer.text)
            continue
        assert answer.status_code == 200, (way, answer.text)
        answers[way] = found_in(answer.json())
    return answers


async def assert_found(
    app: SimpleNamespace,
    entry: str,
    *,
    new: str,
    old: str,
    by: tuple[str, ...] = ("ada", "grace"),
) -> None:
    """These members find an entry by the new word, and nobody finds the old one."""
    for name in ("ada", "grace", "vic"):
        reads = name in by
        for way, answer in (await found(app, name, new)).items():
            assert (entry in answer, old in answer) == (reads, False), (name, way, "by the new")
        for way, answer in (await found(app, name, old)).items():
            assert old not in answer.replace(f'"{old}"', "", 1), (name, way, "by the old")
        page = await call(app, "GET", f"/entities/{entry}", user=getattr(app, name))
        assert (page.status_code == 200) is reads, (name, page.text)
        if reads:
            assert (new in page.text, old in page.text) == (True, False), (name, page.text)


async def saved(app: SimpleNamespace, author: str, **fields: Any) -> tuple[str, str, str]:
    """A decision that both members of the project can read, and a word of its text."""
    word = f"heliotrope{uuid4().hex[:8]}"
    placed = {"project": app.shared, "content": f"We deploy on Fridays. The code is {word}."}
    entry, capture = await remember(app.member(author), "ledger", **{**placed, **fields})
    return entry, capture, word


async def private_text(caller: Caller, text: str) -> str:
    body = {"title": "Deploy day", "raw_content": text, "memory_scope": "private"}
    answer = await caller.ask("POST", "/memory/raw", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def private_entry(caller: Caller, capture: str, text: str) -> str:
    """What the command line writes after the text, and sends late if it has to."""
    place = {"memory_scope": "private", "raw_memory_id": capture, "capture_mode": "remember"}
    body = {"name": "Deploy day", "content": text, "entity_type": "decision", "metadata": place}
    answer = await caller.ask("POST", "/entities?sync=true", json=body)
    assert answer.status_code in {200, 201}, answer.text
    return answer.json()["id"]


async def revised(caller: Caller, capture: str, text: str = "It is {word} now.") -> str:
    """Give a memory another text, and return a word of it."""
    word = f"vermilion{uuid4().hex[:8]}"
    answer = await correct(caller, capture, "revise", revised_content=text.format(word=word))
    assert answer["applied"] is True
    assert "partially_applied" not in answer["recall_impact"]
    return word


async def rows_with(app: SimpleNamespace, word: str) -> set[str]:
    """The stored rows of the graph that hold a word, by what they are."""
    found: set[str] = set()
    for query, name in (
        ("SELECT * FROM entity;", "entity_type"),
        ("SELECT * FROM relates_to;", "name"),
    ):
        rows = await app.graph.client.execute_query(query)
        found |= {str(row[name]) for row in rows if word in json.dumps(row, default=str)}
    return found


@pytest.mark.parametrize(("author", "reviser"), [("ada", "ada"), ("ada", "grace")])
async def test_a_revised_memory_is_found_by_its_new_text(
    ways: SimpleNamespace, author: str, reviser: str
) -> None:
    """Whoever revised it, and as often as it is revised."""
    entry, capture, old = await saved(ways, author)
    before = await ways.graph.entity_manager.get(entry)
    for _ in range(2):
        new = await revised(ways.member(reviser), capture)
        await assert_found(ways, entry, new=new, old=old)
        old = new

    now = await ways.graph.entity_manager.get(entry)
    assert (now.name, now.created_by, now.created_at) == (
        before.name,
        before.created_by,
        before.created_at,
    )
    assert new in now.description
    status, told = await ways.member("ada").use(
        "remember",
        {
            "title": "Linked",
            "content": "It follows from the deploy day.",
            "kind": "decision",
            "project": ways.shared,
            "related_to": [entry],
        },
    )
    assert status == 200, told


@pytest.mark.parametrize("action", ["hide", "mark_stale", "mark_wrong", "delete"])
async def test_a_revised_memory_comes_back_when_it_is_restored(
    ways: SimpleNamespace, action: str
) -> None:
    ada = ways.member("ada")
    entry, capture, old = await saved(ways, "ada")
    new = await revised(ada, capture)
    await correct(ada, capture, action)
    await assert_found(ways, entry, new=new, old=old, by=())

    await correct(ada, capture, "restore")

    await assert_found(ways, entry, new=new, old=old)


@pytest.mark.parametrize("later", ["revise", "hide and restore"])
async def test_any_later_correction_brings_back_what_an_older_server_revised(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    ada = ways.member("ada")
    entry, capture, old = await saved(ways, "ada")
    with monkeypatch.context() as older:
        older.setattr(memory_lineage, "follow_revised_text", nothing_followed)
        await revised(ada, capture)
        new = await revised(ada, capture)
    await assert_found(ways, entry, new=new, old=old, by=())

    if later == "revise":
        new = await revised(ada, capture)
    else:
        await correct(ada, capture, "hide")
        await correct(ada, capture, "restore")

    await assert_found(ways, entry, new=new, old=old)


async def nothing_followed(*_: Any, **__: Any) -> list[Any]:
    return []


@pytest.mark.parametrize(
    "retired_by", ["link", "supersede", "hide", "mark_stale", "mark_wrong", "delete", "redact"]
)
async def test_a_retired_memory_does_not_come_back_with_its_new_text(
    ways: SimpleNamespace, retired_by: str
) -> None:
    """Neither one that another entry replaced, nor one that a correction took away."""
    ada = ways.member("ada")
    entry, capture, old = await saved(ways, "ada")
    related = {"related_to": [f"supersedes:{entry}"]} if retired_by == "link" else {}
    _, newer = await remember(ada, "canary", project=ways.shared, **related)
    if retired_by != "link":
        replacement = {"replacement_source_id": newer} if retired_by == "supersede" else {}
        assert (await correct(ada, capture, retired_by, **replacement))["applied"]

    await correct(ada, capture, "revise", revised_content="It is vermilion now.")

    for name in ("ada", "grace"):
        for word in ("vermilion", old):
            for way, answer in (await found(ways, name, word)).items():
                assert entry not in answer, (name, way)


async def test_no_passage_link_or_vector_keeps_the_old_text(ways: SimpleNamespace) -> None:
    ada = ways.member("ada")
    long = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))
    word = f"heliotrope{uuid4().hex[:8]}"
    entry, capture, _ = await saved(ways, "ada", content=f"{long}\n\nThe code is {word}.")
    # Another memory keeps the end of the link in sight.
    shared, _, _ = await saved(ways, "ada")
    await ways.graph.relationship_manager.create(
        Relationship(
            id=uuid4().hex,
            source_id=entry,
            target_id=shared,
            relationship_type=RelationshipType.MENTIONS,
            metadata={"auto_projected": True, "fact": f"It mentions the ledger: {word}"},
        )
    )
    await link(ways, entry, shared, RelationshipType.RELATED_TO)
    await ways.graph.entity_manager.update(
        entry,
        {"embedding": [0.5] * 1024, "embedding_metadata": {"model": "one", "dimensions": 1024}},
    )
    assert await rows_with(ways, word) == {"decision", "passage", "MENTIONS"}

    new = await revised(ada, capture, f"{long}\n\nThe code is {{word}} now.")

    await assert_found(ways, entry, new=new, old=word)
    assert await rows_with(ways, new) == {"decision", "passage"}
    assert await rows_with(ways, word) == set()
    stored = await ways.graph.entity_manager.get(entry)
    assert not stored.embedding
    assert stored.metadata["embedding_metadata"], "the sweep finds a row by this"
    links = await ways.graph.relationship_manager.get_for_entity(entry)
    kinds = {each.relationship_type for each in links}
    assert RelationshipType.RELATED_TO in kinds
    assert RelationshipType.MENTIONS not in kinds


@pytest.mark.parametrize("surface", ["REST", "MCP"])
async def test_a_text_that_is_cut_into_fewer_passages_is_applied(
    ways: SimpleNamespace, surface: str
) -> None:
    """The passages that it doesn't need any more are gone, and that is no failure."""
    ada = ways.member("ada")
    old, new = (f"{word}{uuid4().hex[:8]}" for word in ("heliotrope", "vermilion"))
    long = "\n\n".join(f"Part {n}. " + "We deploy on Fridays. " * 23 for n in range(4))
    entry, capture, _ = await saved(ways, "ada", content=f"{long}\n\nThe code is {old}.")
    assert "passage" in await rows_with(ways, "We deploy on Fridays.")
    shorter = "We deploy on Fridays. " * 30 + f"The code is {new}."

    if surface == "REST":
        answer = await correct(ada, capture, "revise", revised_content=shorter)
        assert "partially_applied" not in answer["recall_impact"], answer
    else:
        body = {"action": "revise", "reason": "Too long.", "revised_content": shorter}
        asked = {"action": "correct_memory", "entity_id": capture, "data": body}
        _, told = await ada.use("manage", asked)
        assert "Memory correction applied: revise" in told

    assert await rows_with(ways, "We deploy on Fridays.") == {"decision"}
    await assert_found(ways, entry, new=new, old=old)


async def test_the_passages_of_a_new_text_have_their_vectors(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As after an edit, so that a search by meaning finds them too."""
    long = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))
    entry, capture, _ = await saved(ways, "ada", content=long)
    monkeypatch.setenv("SIBYL_MOCK_LLM", "1")

    new = await revised(ways.member("ada"), capture, f"{long}\n\nThe code is {{word}} now.")

    passages = await ways.graph.entity_manager.get_many(possible_passage_ids(entry))
    assert any(new in passage.content for passage in passages)
    for passage in passages:
        assert passage.embedding, passage.name
        assert passage.metadata["embedding_metadata"]["model"] == "mock-llm-v1"


async def test_a_new_text_stays_with_the_readers_of_the_memory(ways: SimpleNamespace) -> None:
    """An entry of the same author that more people can open than the memory."""
    ada = ways.member("ada")
    old = f"heliotrope{uuid4().hex[:8]}"
    capture = await private_text(ada, f"The code is {old}.")
    entry = await private_entry(ada, capture, f"The code is {old}.")
    opened = {"memory_scope": "project", "scope_key": ways.shared, "project_id": ways.shared}
    await ways.graph.entity_manager.update(entry, {"metadata": opened})

    answer = await correct(ada, capture, "revise", revised_content="It is vermilion now.")

    assert answer["recall_impact"]["outdated_entity_ids"] == [entry]
    assert answer["recall_impact"]["note"].endswith("target_scope=private")
    assert await rows_with(ways, "vermilion") == set()
    for word in ("vermilion", old):
        assert entry not in (await found(ways, "grace", word))["search in the project"]
    page = await call(ways, "GET", f"/entities/{entry}", user=ways.grace)
    assert page.status_code == 404, page.text


async def test_a_private_entry_that_arrives_after_the_revise_has_the_new_text(
    ways: SimpleNamespace,
) -> None:
    ada = ways.member("ada")
    old = f"heliotrope{uuid4().hex[:8]}"
    capture = await private_text(ada, f"The code is {old}.")
    new = await revised(ada, capture)

    entry = await private_entry(ada, capture, f"The code is {old}.")

    await assert_found(ways, entry, new=new, old=old, by=("ada",))


async def shared(caller: Caller, capture: str, scope: str = "project") -> dict[str, Any]:
    """Share a text as `sibyl admin memory share` does, and return the answer."""
    body = {"source_ids": [capture], "target_scope": scope}
    if scope == "project":
        body |= {"target_scope_key": caller.app.shared, "project_id": caller.app.shared}
    answer = await caller.ask("POST", "/memory/share", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def edited(caller: Caller, entry: str) -> str:
    """Edit an entry itself, and return a word of the edit."""
    word = f"saffron{uuid4().hex[:8]}"
    answer = await caller.ask("PATCH", f"/entities/{entry}", json={"content": f"It is {word}."})
    assert answer.status_code == 200, answer.text
    return word


@pytest.mark.parametrize(
    ("scope", "editor", "readers"),
    [
        ("project", "grace", ("ada", "grace")),
        ("project", "ada", ("ada", "grace")),
        ("private", "ada", ("ada",)),
    ],
)
async def test_an_edited_entry_keeps_its_words(
    ways: SimpleNamespace, scope: str, editor: str, readers: tuple[str, ...]
) -> None:
    """Nothing else has them, so the new text takes somebody who shares the memory."""
    ada = ways.member("ada")
    old = f"heliotrope{uuid4().hex[:8]}"
    if scope == "project":
        entry, capture, old = await saved(ways, "ada")
    else:
        capture = await private_text(ada, f"The code is {old}.")
        entry = await private_entry(ada, capture, f"The code is {old}.")
    words = await edited(ways.member(editor), entry)
    new = f"vermilion{uuid4().hex[:8]}"
    change = {"action": "revise", "revised_content": f"It is {new} now."}

    preview = await ada.ask(
        "POST", f"/memory/inspect/{capture}/corrections/preview", json={"reason": None, **change}
    )
    answer = await correct(ada, capture, **change)

    for impact in (preview.json()["recall_impact"], answer["recall_impact"]):
        assert impact["outdated_entity_ids"] == [entry]
        assert "has a text or readers of its own" in impact["note"]
        assert (
            f"share the memory with its own scope: POST /api/memory/share with source_ids=[{capture}], target_scope={scope}"
            in impact["note"]
        )
        assert "promoted or shared" not in impact["note"]
        assert words not in str(impact)
    assert (await ways.graph.entity_manager.get(entry)).content == f"It is {words}."
    page = await ada.ask("GET", f"/entities/{entry}")
    assert page.status_code == 404, page.text

    again = await shared(ada, capture, scope)

    assert again["applied"], again
    (copy,) = again["promoted_ids"]
    for name in ("ada", "grace", "vic"):
        reads = name in readers
        by_the_new = await found(ways, name, new)
        assert (copy in by_the_new["search"], new in by_the_new["context"]) == (reads, reads), name
        page = await call(ways, "GET", f"/entities/{copy}", user=getattr(ways, name))
        assert (page.status_code == 200) is reads, page.text
    assert (await ways.graph.entity_manager.get(entry)).content == f"It is {words}."


async def test_an_entry_follows_once_the_memory_says_what_it_says(ways: SimpleNamespace) -> None:
    """Whoever takes an edit over into the memory gets the edited entry back."""
    ada = ways.member("ada")
    entry, capture, _ = await saved(ways, "ada")
    words = await edited(ways.member("grace"), entry)
    await correct(ada, capture, "revise", revised_content="It is vermilion now.")

    answer = await correct(ada, capture, "revise", revised_content=f"  It is {words}.\n")

    assert "note" not in answer["recall_impact"]
    for name in ("ada", "grace"):
        assert entry in (await found(ways, name, words))["search"]
        assert entry not in (await found(ways, name, "vermilion"))["search"]


async def test_an_edit_that_lands_during_the_revise_is_kept(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit that was let in before the revise, and that is stored after it."""
    entry, capture, _ = await saved(ways, "ada")
    drop_links = revised_entries._drop_links_from_old_text

    async def after_an_edit(*arguments: Any) -> None:
        monkeypatch.setattr(revised_entries, "_drop_links_from_old_text", drop_links)
        await ways.graph.entity_manager.update(entry, {"content": "It is saffron."})
        await drop_links(*arguments)

    monkeypatch.setattr(revised_entries, "_drop_links_from_old_text", after_an_edit)

    answer = await correct(ways.member("ada"), capture, "revise", revised_content="Vermilion.")

    assert (await ways.graph.entity_manager.get(entry)).content == "It is saffron."
    assert answer["recall_impact"]["outdated_entity_ids"] == [entry]


@pytest.mark.parametrize("other", ["author", "source"])
async def test_an_entry_that_is_not_of_this_memory_alone_waits(
    ways: SimpleNamespace, other: str
) -> None:
    """One that somebody else made from the memory, or that has another source as well."""
    ada = ways.member("ada")
    entry, capture, old = await saved(ways, "ada")
    if other == "author":
        made: dict[str, Any] = {"principal_id": ways.grace}
    else:
        _, source, _ = await saved(ways, "ada")
        made = {"raw_source_ids": [capture, source]}
    await ways.graph.entity_manager.update(entry, {"metadata": made})

    answer = await correct(ada, capture, "revise", revised_content="It is vermilion now.")

    assert answer["recall_impact"]["outdated_entity_ids"] == [entry]
    assert "to the readers that you name" in answer["recall_impact"]["note"]
    assert old in (await ways.graph.entity_manager.get(entry)).content
    await assert_found(ways, entry, new="vermilion", old=old, by=())


async def test_a_late_revise_does_not_bring_back_what_was_hidden_since(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two corrections can reach the entry in either order."""
    ada = ways.member("ada")
    entry, capture, old = await saved(ways, "ada")
    with monkeypatch.context() as slow:
        slow.setattr(memory_lineage, "follow_revised_text", nothing_followed)
        new = await revised(ada, capture)
        as_revised = await get_raw_memory(organization_id=ways.id, memory_id=capture)
        await correct(ada, capture, "hide")

    late = await revised_entries.follow_revised_text(
        ways.graph, memory=as_revised, entity_ids=[entry], reviser=ways.ada
    )

    assert late == []
    await assert_found(ways, entry, new=new, old=old, by=())


async def test_the_next_correction_makes_the_passages_that_failed(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = ways.member("ada")
    long = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))
    entry, capture, _ = await saved(ways, "ada", content=f"{long}\n\nThe code is tamarind.")
    new = f"vermilion{uuid4().hex[:8]}"
    with monkeypatch.context() as failing:
        failing.setattr(revised_entries, "reproject_entity_passages", unavailable)
        text = f"{long}\n\nThe code is {new} now."
        answer = await correct(ada, capture, "revise", revised_content=text)
    assert answer["recall_impact"]["partially_applied"]
    assert await rows_with(ways, new) == {"decision"}

    await correct(ada, capture, "hide")
    await correct(ada, capture, "restore")

    assert await rows_with(ways, new) == {"decision", "passage"}
    await assert_found(ways, entry, new=new, old="tamarind")


async def unavailable(**_: Any) -> None:
    raise RuntimeError("the database is away")


@pytest.mark.parametrize("way", ["promoted", "shared"])
async def test_a_shared_copy_waits_until_it_is_shared_again(
    ways: SimpleNamespace, way: str
) -> None:
    ada = ways.member("ada")
    old = f"heliotrope{uuid4().hex[:8]}"
    capture = await private_text(ada, f"The code is {old}.")
    if way == "promoted":
        await promoted(ada, capture)
    else:
        first = await shared(ada, capture)
        assert first["applied"], first
    assert old in (await found(ways, "grace", old))["search"]

    answer = await correct(ada, capture, "revise", revised_content="It is vermilion now.")

    assert len(answer["recall_impact"]["outdated_entity_ids"]) == 1
    assert await rows_with(ways, "vermilion") == set()
    for word in ("vermilion", old):
        for where, said in (await found(ways, "grace", word)).items():
            assert '"id"' not in said, where

    again = await shared(ada, capture)
    assert again["applied"], again

    assert "vermilion" in (await found(ways, "grace", "vermilion"))["search"]


@pytest.mark.parametrize("taken_away", ["hide", "mark_wrong"])
@pytest.mark.parametrize("last", ["shared", "promoted"])
async def test_a_restored_memory_can_be_shared_again(
    ways: SimpleNamespace, last: str, taken_away: str
) -> None:
    """The answer to the restore asks for it, and the text is the one that has a copy."""
    ada = ways.member("ada")
    capture = await private_text(ada, "The code is heliotrope.")
    await shared(ada, capture)
    await correct(ada, capture, "revise", revised_content="The code is vermilion.")
    await (shared if last == "shared" else promoted)(ada, capture)
    copies = set()

    for _ in range(2):
        await correct(ada, capture, taken_away)
        answer = await correct(ada, capture, "restore")
        assert "to the readers that you name" in answer["recall_impact"]["note"]

        for _ in range(2):
            again = await shared(ada, capture)
            assert again["applied"], again
            copies.update(again["promoted_ids"])

        by_the_new = (await found(ways, "grace", "vermilion"))["search"]
        assert [copy in by_the_new for copy in again["promoted_ids"]] == [True]
        assert "heliotrope" not in by_the_new
    assert len(copies) == 2, "one for each time that it came back"


@pytest.mark.parametrize("way", ["promoted", "shared"])
@pytest.mark.parametrize("taken_away", ["mark_stale", "delete"])
async def test_a_restore_leaves_the_copies_hidden(
    ways: SimpleNamespace, way: str, taken_away: str
) -> None:
    """They have readers of their own, so a person shares the memory with them again."""
    ada = ways.member("ada")
    _, capture, word = await saved(ways, "ada", memory_scope="private")

    async def finds(name: str) -> bool:
        said = {
            way: word in answer.replace(f'"{word}"', "")
            for way, answer in (await found(ways, name, word)).items()
        }
        assert len(set(said.values())) == 1, said
        return said["search"]

    await (shared if way == "shared" else promoted)(ada, capture)
    assert [await finds(name) for name in ("ada", "grace")] == [True, True]

    await correct(ada, capture, taken_away)
    assert [await finds(name) for name in ("ada", "grace")] == [False, False]

    await correct(ada, capture, "restore")
    assert [await finds(name) for name in ("ada", "grace")] == [True, False]

    await shared(ada, capture)
    assert [await finds(name) for name in ("ada", "grace")] == [True, True]


class Waiting:
    """A queue that holds the saves back until the test runs them."""

    def __init__(self) -> None:
        self.saves: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        async def enqueue(*arguments: Any, **named: Any) -> str:
            if name == "enqueue_create_entity":
                self.saves.append((arguments, named))
            return "a job"

        return enqueue


async def test_a_save_that_waited_gets_the_text_it_was_revised_to(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = Waiting()
    monkeypatch.setattr("sibyl_core.tools.add.get_queue_port", lambda: waiting)
    ada = ways.member("ada")
    old = f"heliotrope{uuid4().hex[:8]}"
    text = f"We deploy on Fridays with Redis and Postgres. The code is {old}."
    body = {"title": "Deploy day", "content": text, "kind": "decision", "project": ways.shared}
    status, answer = await ada.use("remember", body)
    assert status == 200, answer
    assert waiting.saves, answer
    ((_, save),) = waiting.saves
    entry, capture = save.pop("entity_id"), save["entity_data"]["metadata"]["raw_memory_id"]
    new = await revised(ada, capture)

    await entity_jobs.create_entity({}, **save)

    await assert_found(ways, entry, new=new, old=old)


async def episode(caller: Caller, text: str) -> tuple[Entity, str]:
    """Save something that facts are drawn from, and return the entry as it is stored."""
    asked = {"title": "Trip", "content": text, "kind": "episode", "project": caller.app.shared}
    status, answer = await caller.use("remember", asked)
    assert status == 200, answer
    entry = re.search(r"episode_\w+", answer)
    assert entry is not None, answer
    row = await caller.app.graph.entity_manager.get(entry.group(0))
    return row, row.metadata["raw_memory_id"]


@pytest.mark.parametrize("revise", ["before the job", "while it writes", "after the model read it"])
async def test_what_a_late_job_draws_from_the_old_text_is_not_shown(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, revise: str
) -> None:
    ada = ways.member("ada")
    graph = ways.graph.entity_manager
    text = "Ada Lovelace moved to Berlin with {word} in March."
    old = f"heliotrope{uuid4().hex[:8]}"
    # Another memory names the same city, so what a link points to stays in sight.
    other, _ = await episode(ada, "Grace Hopper moved to Berlin with nothing in May.")
    read_before, capture = await episode(ada, text.format(word=old))
    new = ""

    async def where_shown(name: str, word: str) -> dict[str, bool]:
        """A context pack names the entry or the memory behind it, whichever ranks first."""
        answers = await found(ways, name, word)
        return {way: read_before.id in said or capture in said for way, said in answers.items()}

    assert all((await where_shown("ada", old)).values())

    if revise == "while it writes":
        links = ways.graph.relationship_manager
        write = links.create_direct_bulk

        async def after_the_revise(*arguments: Any, **named: Any) -> Any:
            nonlocal new
            monkeypatch.setattr(links, "create_direct_bulk", write)
            new = await revised(ada, capture, text)
            return await write(*arguments, **named)

        monkeypatch.setattr(links, "create_direct_bulk", after_the_revise)
    else:
        new = await revised(ada, capture, text)

    asked = {
        "entity_manager": graph,
        "relationship_manager": ways.graph.relationship_manager,
        "group_id": ways.id,
        "generate_embeddings": False,
    }
    if revise == "after the model read it":
        quoted = ExtractedMemoryEntity(name="Berlin", evidence=text.format(word=old))
        drawn = await project_extracted_memory_entities(
            sources=[read_before], extractions_by_source_id={read_before.id: [quoted]}, **asked
        )
    else:
        drawn = await project_memory_entity(source=read_before, **asked)

    assert drawn.relationships, "the job drew nothing"
    assert new
    assert "MENTIONS" not in await rows_with(ways, old)
    for name in ("ada", "grace"):
        assert all((await where_shown(name, new)).values()), name
        for word in (new, old):
            assert old not in str(await found(ways, name, word))
    for entry in (other.id, read_before.id):
        page = await call(ways, "GET", f"/entities/{entry}/related", user=ways.grace)
        assert old not in page.text


async def test_an_entry_in_another_project_waits_for_its_own_word(ways: SimpleNamespace) -> None:
    """Its readers there may not read the memory, so somebody has to decide to show it."""
    grace = ways.member("grace")
    entry, capture, old = await saved(ways, "ada")
    moved = {"scope_key": ways.secret, "project_id": ways.secret}
    await ways.graph.entity_manager.update(entry, {"metadata": moved})
    kind = (await ways.graph.entity_manager.get(entry)).entity_type
    assert kind is EntityType.DECISION

    answer = await correct(grace, capture, "revise", revised_content="It is vermilion now.")

    assert answer["recall_impact"]["outdated_entity_ids"] == [entry]
    assert await rows_with(ways, "vermilion") == set()
    await assert_found(ways, entry, new="vermilion", old=old, by=())
