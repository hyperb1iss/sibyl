"""An edit of an entry is an edit of the memory that it was made from.

A saved memory is stored twice, as its text and as the entry made from it. Runs
on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.routes import entity_mutations
from sibyl.core_runtime_ports import ApiQueuePort
from sibyl.jobs import queue
from sibyl.jobs.entities import project_memory_batch
from sibyl.locks import LockAcquisitionError
from sibyl_core.memory_pipeline.lifecycle import RECONCILE_PENDING_KEY
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import memory_correction, memory_lifecycle, memory_lineage
from sibyl_core.services.content_models import RawMemory
from sibyl_core.services.surreal_content import get_raw_memory, save_raw_memory
from tests.test_corrected_memory_store import shared
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import (
    ASKED_FOR_THE_OLD,
    BOUGHT,
    NEW,
    NEW_TEXT,
    OLD,
    OLD_TEXT,
    Save,
    correct,
    drawn_from,
    opens,
    save as save,  # noqa: PLC0414
    text_of,
    ways_to_find,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

over_mcp = pytest.mark.parametrize("save", ["mcp"], indirect=True)
LAMP = "lamp from Zephyr Hardware"


class RunsAtOnce:
    """A queue that has drawn the facts of a text before anybody goes on."""

    async def enqueue_memory_projection(
        self, sources: list[dict[str, Any]], group_id: str, **options: Any
    ) -> str:
        done = await project_memory_batch({}, sources, group_id, **options)
        assert not done["errors"], done
        return "a job"

    async def enqueue_create_entity(self, *_arguments: Any, **_named: Any) -> str:
        raise ConnectionError("a save draws its own facts then")

    def __getattr__(self, name: str) -> Any:
        async def enqueue(*_arguments: Any, **_named: Any) -> str:
            return "a job"

        return enqueue


@pytest.fixture(autouse=True)
def jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sibyl_core.runtime_ports._queue_port", ApiQueuePort())
    monkeypatch.setattr(queue, "get_queue", RunsAtOnce)


async def edit(ways: SimpleNamespace, entry: str, *, by: str = "ada", **fields: Any) -> Any:
    answer = await ways.member(by).ask("PATCH", f"/entities/{entry}", json=fields)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def memory_of(ways: SimpleNamespace, entry: str) -> RawMemory:
    memory = await get_raw_memory(organization_id=ways.id, memory_id=await text_of(ways, entry))
    assert memory is not None
    return memory


async def words_of(ways: SimpleNamespace, entry: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """The title and the text that an entry has, and those of its memory."""
    row, memory = await ways.graph.entity_manager.get(entry), await memory_of(ways, entry)
    return (row.name, row.content), (memory.title, memory.raw_content)


def history(memory: RawMemory) -> list[tuple[str, str]]:
    earlier = memory.metadata.get("content_revisions") or []
    return [(each["title"], each["content"]) for each in earlier]


async def fails(*_arguments: Any, **_named: Any) -> list[Any]:
    raise ConnectionError("the graph is away")


def once_before(
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    change: Callable[[], Awaitable[None]],
    *,
    on: Any = entity_mutations,
) -> list[str]:
    """Make a change right before an edit takes a step for the first time."""
    take, placed = getattr(on, step), []

    async def change_first(*arguments: Any, **named: Any) -> Any:
        if not placed:
            placed.append(step)
            await change()
        return await take(*arguments, **named)

    monkeypatch.setattr(on, step, change_first)
    return placed


async def test_an_edited_text_takes_the_place_of_the_old_one_everywhere(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    memory = await text_of(ways, entry)
    assert {"raw recall", "pack", "mcp context"} <= await ways_to_find(ways, "grace", LAMP, OLD)
    facts = await drawn_from(ways, entry)
    assert len(facts) > 1

    answer = await edit(ways, entry, content=BOUGHT.format(NEW), tags=["shopping"])

    assert (answer["content"], answer["tags"]) == (BOUGHT.format(NEW), ["shopping"])
    assert answer["warnings"] is None
    for name in ("ada", "grace"):
        for question in (LAMP, title):
            assert await ways_to_find(ways, name, question, OLD) == set()
        assert {"raw recall", "pack", "mcp context"} <= await ways_to_find(ways, name, LAMP, NEW)
        for each in facts:
            assert OLD not in (await opens(ways, name, each) or "")
    assert await text_of(ways, entry) == memory
    assert await words_of(ways, entry) == ((title, BOUGHT.format(NEW)),) * 2
    assert history(await memory_of(ways, entry)) == [(title, BOUGHT.format(OLD))]


@over_mcp
async def test_an_edited_title_takes_the_place_of_the_old_one_everywhere(
    ways: SimpleNamespace, save: Save
) -> None:
    place, text = f"Gate {uuid4().hex}", "It opens at noon."
    entry = await save("ada", f"{place} {OLD}", text)
    assert {"raw recall", "pack"} <= await ways_to_find(ways, "grace", place, OLD)

    await edit(ways, entry, name=f"{place} {NEW}")

    for name in ("ada", "grace"):
        assert await ways_to_find(ways, name, place, OLD) == set()
        assert {"raw recall", "pack"} <= await ways_to_find(ways, name, place, NEW)
    assert await words_of(ways, entry) == ((f"{place} {NEW}", text),) * 2
    assert history(await memory_of(ways, entry)) == [(f"{place} {OLD}", text)]


@over_mcp
async def test_an_edit_that_leaves_title_and_text_alone_corrects_nothing(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    before = await memory_of(ways, entry)
    made = {"project_id": ways.shared, "raw_source_ids": [before.id]}
    made |= {"source_bindings": {before.id: before.revision}}
    summary = await add(ways, EntityType.EPISODE, f"About {title}", metadata=made)

    await edit(ways, entry, name=title, content=f"{OLD_TEXT}\n", tags=["gate"], category="doors")

    after = await memory_of(ways, entry)
    assert (after.revision, history(after)) == (before.revision, [])
    assert await opens(ways, "grace", summary)
    assert (await ways.graph.entity_manager.get(entry)).metadata["tags"] == ["gate"]


@over_mcp
async def test_only_who_may_correct_a_memory_changes_it_with_an_edit(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    before = await memory_of(ways, entry)

    answer = await edit(ways, entry, content=NEW_TEXT)

    [warning] = answer["warnings"]
    assert f"raw_memory:{before.id}" in warning
    assert "Its author or a maintainer of its project" in warning
    assert await words_of(ways, entry) == ((title, NEW_TEXT), (title, OLD_TEXT))
    assert (await memory_of(ways, entry)).revision == before.revision
    # Grace may, and then both have her words. Those that only the entry had are kept.
    assert (await edit(ways, entry, by="grace", content="It has no lock."))["warnings"] is None
    assert await words_of(ways, entry) == ((title, "It has no lock."),) * 2
    assert history(await memory_of(ways, entry)) == [(title, OLD_TEXT), (title, NEW_TEXT)]
    for name in ("ada", "grace"):
        for word in (OLD, NEW):
            assert await ways_to_find(ways, name, title, word) == set()


@over_mcp
@pytest.mark.parametrize("blank", ["name", "content"])
async def test_a_memory_keeps_its_words_when_its_entry_loses_them(
    ways: SimpleNamespace, save: Save, blank: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    before = await memory_of(ways, entry)

    [warning] = (await edit(ways, entry, **{blank: " "}))["warnings"]

    assert f"raw_memory:{before.id}" in warning
    assert "can't be without either" in warning
    after = await memory_of(ways, entry)
    assert (after.revision, after.title, after.raw_content) == (before.revision, title, OLD_TEXT)
    # A whole edit brings the two together again.
    assert (await edit(ways, entry, name=title, content=NEW_TEXT))["warnings"] is None
    assert await words_of(ways, entry) == ((title, NEW_TEXT),) * 2


@over_mcp
@pytest.mark.parametrize("description", [None, "All about the gate."], ids=["bare", "described"])
@pytest.mark.parametrize("at_once", [True, False], ids=["at once", "one by one"])
async def test_an_emptied_text_and_a_new_title_stay_with_the_entry(
    ways: SimpleNamespace, save: Save, at_once: bool, description: str | None
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    if description:
        await edit(ways, entry, description=description)
    before = await memory_of(ways, entry)

    # An empty text is read as the description or the title, and is still none.
    emptied, renamed = {"content": " "}, {"name": f"Newer {title}"}
    for fields in [emptied | renamed] if at_once else [emptied, renamed]:
        [warning] = (await edit(ways, entry, **fields))["warnings"]
        assert "can't be without either" in warning

    after = await memory_of(ways, entry)
    assert (after.revision, after.title, after.raw_content) == (before.revision, title, OLD_TEXT)
    assert (await ways.graph.entity_manager.get(entry)).name == f"Newer {title}"
    assert (await edit(ways, entry, content=NEW_TEXT))["warnings"] is None
    assert await words_of(ways, entry) == ((f"Newer {title}", NEW_TEXT),) * 2


@over_mcp
@pytest.mark.parametrize("whose", ["both", "entry", "memory"])
async def test_a_text_that_repeats_the_title_is_a_text(
    ways: SimpleNamespace, save: Save, whose: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT if whose == "entry" else title)
    # Earlier versions left the memory as it was when somebody edited its entry.
    text = "" if whose == "memory" else title
    await ways.graph.entity_manager.update(entry, {"content": text, "description": text})

    assert (await edit(ways, entry, name=f"Newer {title}"))["warnings"] is None

    assert await words_of(ways, entry) == ((f"Newer {title}", title),) * 2


@over_mcp
@pytest.mark.parametrize("part", ["name", "content"])
async def test_an_edit_says_that_a_shared_copy_is_hidden_now(
    ways: SimpleNamespace, save: Save, part: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT, scope="private")
    memory = await text_of(ways, entry)
    [copy] = (await shared(ways.member("ada"), memory))["promoted_ids"]
    assert await opens(ways, "grace", copy)
    words = {"name": f"Newer {title}", "content": NEW_TEXT}[part]

    answer = await edit(ways, entry, **{part: words, "tags": ["gate"]})

    assert await opens(ways, "grace", copy) is None
    [warning] = answer["warnings"]
    assert "Copies of the memory that were promoted or shared" in warning
    assert f"sibyl admin memory share {memory} " in warning
    assert (answer[part], answer["tags"]) == (words, ["gate"])
    # It is said once, by the edit that hid the copy.
    assert (await edit(ways, entry, tags=["door"]))["warnings"] is None
    [again] = (await shared(ways.member("ada"), memory))["promoted_ids"]
    assert words in (await opens(ways, "grace", again) or "")


@over_mcp
@pytest.mark.parametrize("at_once", [True, False], ids=["at once", "moved before"])
async def test_words_for_another_project_stay_out_of_a_memory_of_the_old_one(
    ways: SimpleNamespace, save: Save, at_once: bool
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    before = await memory_of(ways, entry)
    # Ada isn't in the project that it moves to.
    move = {"metadata": {"project_id": ways.secret}}
    if not at_once:
        await edit(ways, entry, by="grace", **move)

    answer = await edit(ways, entry, by="grace", content=NEW_TEXT, **(move if at_once else {}))

    [warning] = answer["warnings"]
    assert f"raw_memory:{before.id}" in warning
    assert await ways_to_find(ways, "ada", title, NEW) == set()
    assert await ways_to_find(ways, "grace", title, NEW)
    after = await memory_of(ways, entry)
    assert (after.revision, after.raw_content) == (before.revision, OLD_TEXT)


@over_mcp
async def test_words_from_another_project_stay_out_of_the_history_of_a_memory(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("grace", title, OLD_TEXT)
    memory = await text_of(ways, entry)
    # Ada isn't in this project.
    there = "It opens with saffron."
    await edit(ways, entry, by="grace", content=there, metadata={"project_id": ways.secret})

    back = {"content": NEW_TEXT, "metadata": {"project_id": ways.shared}}
    [warning] = (await edit(ways, entry, by="grace", **back))["warnings"]

    assert "other readers" in warning
    assert NEW in (await opens(ways, "ada", entry) or "")
    history_of_it = await ways.member("ada").ask("GET", f"/memory/blame/{memory}")
    assert history_of_it.status_code == 200, history_of_it.text
    assert "saffron" not in history_of_it.text


@over_mcp
async def test_an_entry_that_more_people_can_open_than_its_memory_is_edited_alone(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    everybody = {"memory_scope": "organization", "scope_key": None, "project_id": None}
    await ways.graph.entity_manager.update(entry, {"metadata": everybody})
    before = await memory_of(ways, entry)

    # Outside a project, that takes the owner of the organization.
    [warning] = (await edit(ways, entry, by="owen", content=NEW_TEXT))["warnings"]

    assert "other readers" in warning
    assert await words_of(ways, entry) == ((title, NEW_TEXT), (title, OLD_TEXT))
    assert (await memory_of(ways, entry)).revision == before.revision


async def test_words_for_a_project_stay_out_of_the_memory_of_a_team(ways: SimpleNamespace) -> None:
    title = f"Gate {uuid4().hex}"
    team = {"memory_scope": "team", "scope_key": ways.everybodys_team}
    ada = ways.member("ada")
    text = {"title": title, "raw_content": OLD_TEXT, "project_id": ways.shared, **team}
    saved = await ada.ask("POST", "/memory/raw", json=text)
    assert saved.status_code == 200, saved.text
    made = {"raw_memory_id": saved.json()["id"], "capture_mode": "remember", **team}
    made |= {"project_id": ways.shared}
    body = {"name": title, "content": OLD_TEXT, "entity_type": "decision", "metadata": made}
    answer = await ada.ask("POST", "/entities?sync=true", json=body)
    assert answer.status_code == 201, answer.text
    entry = answer.json()["id"]

    # Vic is in the team, and not in the project that the entry belongs to.
    async def recalled_by_vic() -> str:
        body = {"query": title, **team}
        found = await ways.member("vic").ask("POST", "/memory/raw/recall", json=body)
        assert found.status_code == 200, found.text
        return found.text

    assert (await ways.member("vic").ask("GET", f"/entities/{entry}")).status_code == 403
    assert OLD in await recalled_by_vic()

    [warning] = (await edit(ways, entry, content=NEW_TEXT))["warnings"]

    assert "other readers" in warning
    assert OLD in await recalled_by_vic()
    assert NEW not in await recalled_by_vic()


@over_mcp
async def test_the_same_edit_again_finishes_one_that_stopped_halfway(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    body = {"content": NEW_TEXT, "tags": ["gate"]}

    with monkeypatch.context() as broken:
        broken.setattr(memory_lineage, "follow_revised_text", fails)
        answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)
    assert answer.status_code == 503, answer.text
    assert "Send the same edit again" in answer.text
    for name in ("ada", "grace"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()
        assert "raw recall" in await ways_to_find(ways, name, title, NEW)

    assert (await edit(ways, entry, **body))["tags"] == ["gate"]

    assert await words_of(ways, entry) == ((title, NEW_TEXT),) * 2
    assert history(await memory_of(ways, entry)) == [(title, OLD_TEXT)]
    assert {"raw recall", "pack", "search"} <= await ways_to_find(ways, "grace", title, NEW)


@over_mcp
async def test_an_edit_that_stops_halfway_says_that_a_shared_copy_is_hidden(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await save("ada", f"Gate {uuid4().hex}", OLD_TEXT, scope="private")
    memory = await text_of(ways, entry)
    await shared(ways.member("ada"), memory)

    monkeypatch.setattr(memory_lineage, "follow_revised_text", fails)
    body = {"content": NEW_TEXT}
    answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)

    assert answer.status_code == 503, answer.text
    assert "Send the same edit again" in answer.text
    assert "Copies of the memory that were promoted or shared" in answer.text
    assert f"sibyl admin memory share {memory} --scope <scope>" in answer.text
    # The entry itself follows with the next try, so nobody has to share it.
    assert "a text or readers of its own" not in answer.text


@over_mcp
@pytest.mark.parametrize("behind", [True, False], ids=["behind its memory", "up to date"])
@pytest.mark.parametrize("scope", ["private", "project"])
async def test_an_edit_by_somebody_who_cannot_open_the_entry_is_answered_like_any_other(
    ways: SimpleNamespace,
    save: Save,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    behind: bool,
) -> None:
    title = f"Gate {uuid4().hex}"
    # Ada works in the shared project, and not in the other one.
    place = {"scope": scope, "project": ways.shared if scope == "private" else ways.secret}
    entry = await save("grace", title, OLD_TEXT, **place)
    # Somebody else's private entry is answered like none, and one of a project
    # that she isn't in is refused for that, like every entry of it.
    like, status = "decision_0123456789ab", 404
    if scope == "project":
        like, status = await save("grace", f"Up to date {title}", OLD_TEXT, **place), 403
    if behind:
        with monkeypatch.context() as broken:
            broken.setattr(memory_lineage, "follow_revised_text", fails)
            memory = await text_of(ways, entry)
            await correct(ways, memory, "revise", by="grace", revised_content=NEW_TEXT)
        row, now = await words_of(ways, entry)
        assert (row, now) == ((title, OLD_TEXT), (title, NEW_TEXT))
    before = await memory_of(ways, entry)

    look, looks = entity_mutations._update_entity, []

    async def counted(entity_id: str, *arguments: Any, **named: Any) -> Any:
        looks.append(entity_id)
        return await look(entity_id, *arguments, **named)

    monkeypatch.setattr(entity_mutations, "_update_entity", counted)
    asked = {"name": "My gate", "content": "It opens for me.", "tags": ["mine"]}
    refused, expected = [
        await ways.member("ada").ask("PATCH", f"/entities/{each}", json=asked)
        for each in (entry, like)
    ]
    assert (refused.status_code, expected.status_code) == (status, status), refused.text
    assert refused.text.replace(entry, like) == expected.text
    # Only an entry that has just caught up with its memory is looked at again.
    assert looks == [entry] * (2 if behind else 1) + [like]

    # The entry has what its memory says, and nothing of what she sent.
    after = await memory_of(ways, entry)
    assert (after.revision, after.raw_content) == (before.revision, before.raw_content)
    assert await words_of(ways, entry) == ((title, after.raw_content),) * 2
    assert not (await ways.graph.entity_manager.get(entry)).metadata.get("tags")


@over_mcp
async def test_a_correction_with_the_text_that_a_memory_has_is_refused(
    ways: SimpleNamespace, save: Save
) -> None:
    entry = await save("ada", f"Gate {uuid4().hex}", OLD_TEXT)
    before = await memory_of(ways, entry)

    body = {"action": "revise", "reason": "A drill.", "revised_content": OLD_TEXT}
    path = f"/memory/inspect/{before.id}/corrections"
    answer = await ways.member("ada").ask("POST", path, json=body)

    assert "unchanged_revised_content" in answer.text
    after = await memory_of(ways, entry)
    assert (after.revision, history(after)) == (before.revision, [])


@over_mcp
@pytest.mark.parametrize("action", ["delete", "redact"])
async def test_the_words_before_an_edit_leave_with_their_memory(
    ways: SimpleNamespace, save: Save, action: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", f"{title} {OLD}", OLD_TEXT)
    memory = await text_of(ways, entry)
    await edit(ways, entry, name=title, content=NEW_TEXT)

    async def shown(name: str) -> str:
        places = (f"/memory/inspect/{memory}", f"/memory/blame/{memory}", f"/entities/{entry}")
        texts = [(await ways.member(name).ask("GET", path)).text for path in places]
        listed = await ways.member(name).ask("GET", "/entities/captures")
        return "\n".join([*texts, listed.text])

    for name in ("ada", "grace"):
        assert OLD in await shown(name)

    await correct(ways, memory, action)

    for name in ("ada", "grace"):
        for word in (OLD, NEW):
            assert word not in await shown(name)
            for question in (ASKED_FOR_THE_OLD, title):
                assert await ways_to_find(ways, name, question, word) == set()


@over_mcp
@pytest.mark.parametrize("edits", [2, 4])
async def test_edits_of_one_entry_at_the_same_time_all_land(
    ways: SimpleNamespace, save: Save, edits: int
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    texts = [f"It opens with key {number}." for number in range(edits)]
    ada = ways.member("ada")

    answers = await asyncio.gather(
        *(ada.ask("PATCH", f"/entities/{entry}", json={"content": text}) for text in texts)
    )

    assert [answer.status_code for answer in answers] == [200] * edits, answers[0].text
    assert [answer.json()["content"] for answer in answers] == texts
    row, now = await words_of(ways, entry)
    assert row == now
    # Every text was there once, and one of them is there now.
    before = history(await memory_of(ways, entry))
    assert sorted([*before, now]) == sorted((title, text) for text in (OLD_TEXT, *texts))


@over_mcp
@pytest.mark.parametrize(
    ("lock", "status", "says"),
    [
        (LockAcquisitionError("an entry", "an organization"), 409, "entity_locked"),
        (None, 409, "entity_locked"),
        (ConnectionError("the locks are away"), 500, "Failed to update entity"),
    ],
    ids=["busy", "not given", "away"],
)
async def test_an_edit_without_the_lock_changes_nothing(
    ways: SimpleNamespace,
    save: Save,
    monkeypatch: pytest.MonkeyPatch,
    lock: Exception | None,
    status: int,
    says: str,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)

    @asynccontextmanager
    async def refused(*_arguments: Any, **_named: Any) -> AsyncIterator[None]:
        if lock:
            raise lock
        yield None

    monkeypatch.setattr("sibyl.locks.entity_lock", refused)
    body = {"content": NEW_TEXT}
    answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)

    assert (answer.status_code, says in answer.text) == (status, True), answer.text
    assert await words_of(ways, entry) == ((title, OLD_TEXT),) * 2


@over_mcp
async def test_a_title_and_a_text_that_cross_both_land(ways: SimpleNamespace, save: Save) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)

    await asyncio.gather(
        edit(ways, entry, name=f"Newer {title}"), edit(ways, entry, content=NEW_TEXT)
    )

    assert await words_of(ways, entry) == ((f"Newer {title}", NEW_TEXT),) * 2
    assert len(history(await memory_of(ways, entry))) == 2


@over_mcp
@pytest.mark.parametrize("look", [1, 2], ids=["before the memory", "before the rest"])
@pytest.mark.parametrize("other", ["save", "correction"])
async def test_an_edit_that_crosses_another_change_leaves_one_text(
    ways: SimpleNamespace,
    save: Save,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
    look: int,
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    first = await text_of(ways, entry)
    decide = entity_mutations._require_edit_access
    looks = 0

    async def decide_and_wait(*arguments: Any, **named: Any) -> Any:
        nonlocal looks
        decided = await decide(*arguments, **named)
        looks += 1
        if looks == look and other == "save":
            await save("ada", title, "It opens with a code.")
        elif looks == look:
            await correct(ways, first, "revise", revised_content="It opens with a code.")
        return decided

    monkeypatch.setattr(entity_mutations, "_require_edit_access", decide_and_wait)

    await edit(ways, entry, content=NEW_TEXT, tags=["gate"])

    assert looks > look
    assert (await text_of(ways, entry) == first) == (other == "correction")
    assert await words_of(ways, entry) == ((title, NEW_TEXT),) * 2
    for name in ("ada", "grace"):
        for question in (ASKED_FOR_THE_OLD, title):
            assert await ways_to_find(ways, name, question, OLD) == set()
        recall = await ways.member(name).ask(
            "POST",
            "/memory/raw/recall",
            json={"query": title, "memory_scope": "project", "scope_key": ways.shared},
        )
        assert NEW in recall.text
        assert "a code" not in recall.text


CODE = "It opens with a code."


@over_mcp
@pytest.mark.parametrize("step", ["get_raw_memory", "apply_memory_correction"])
@pytest.mark.parametrize("field", ["name", "content"])
async def test_an_edit_keeps_a_correction_that_was_made_since_the_entry_was_read(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, field: str, step: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    memory = await text_of(ways, entry)

    async def change() -> None:
        await correct(ways, memory, "revise", revised_content=CODE)

    placed = once_before(monkeypatch, step, change)
    await edit(ways, entry, **{field: {"name": f"Newer {title}", "content": NEW_TEXT}[field]})

    assert placed == [step]
    now = {"name": (f"Newer {title}", CODE), "content": (title, NEW_TEXT)}[field]
    assert await words_of(ways, entry) == (now, now)
    assert history(await memory_of(ways, entry)) == [(title, OLD_TEXT), (title, CODE)]


@over_mcp
@pytest.mark.parametrize("step", ["get_raw_memory", "apply_memory_correction"])
@pytest.mark.parametrize("action", ["redact", "delete"])
async def test_an_edit_leaves_a_memory_alone_that_was_taken_back_since_the_entry_was_read(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, action: str, step: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    memory = await text_of(ways, entry)

    async def change() -> None:
        await correct(ways, memory, action)

    placed = once_before(monkeypatch, step, change)
    body = {"name": f"Newer {title}"}
    answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)

    assert (placed, answer.status_code) == ([step], 404), answer.text
    after = await memory_of(ways, entry)
    assert (after.title, history(after)) == (title, [])


@over_mcp
@pytest.mark.parametrize("finished", [True, False], ids=["finished", "still running"])
async def test_an_edit_is_let_through_when_a_correction_has_just_closed_its_entry(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, finished: bool
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    memory = await text_of(ways, entry)
    stored, edited = asyncio.Event(), asyncio.Event()
    corrections: list[asyncio.Task[None]] = []

    async def change() -> None:
        made = correct(ways, memory, "revise", revised_content=CODE)
        corrections.append(asyncio.create_task(made))
        await (corrections[0] if finished else stored.wait())

    async def wait() -> None:
        stored.set()
        await edited.wait()

    # Between these two the memory has its new text, and the entry the old one.
    if not finished:
        once_before(monkeypatch, "_project_correction_to_graph", wait, on=memory_correction)
    # The row was read by then, and the question who may edit it comes next.
    placed = once_before(monkeypatch, "require_entity_access", change, on=entity_mutations.policy)
    await edit(ways, entry, name=f"Newer {title}")
    edited.set()
    await corrections[0]

    assert placed == ["require_entity_access"]
    assert await words_of(ways, entry) == ((f"Newer {title}", CODE),) * 2


async def made_from(ways: SimpleNamespace, entry: str) -> list[Entity]:
    """The passages, facts and names of an entry, whoever may open them."""
    rows = await ways.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE attributes.projection_kind IS NOT NONE "
        "AND (attributes.parent_entity_id = $entry OR attributes.source_entity_id = $entry);",
        entry=entry,
    )
    return [await ways.graph.entity_manager.get(row["uuid"]) for row in rows]


def held_back_with(row: Entity, memory: str) -> bool:
    return row.metadata.get("correction_blockers", {}).get(memory, {}).get("blocking") is True


async def make(ways: SimpleNamespace, kind: EntityType, entry: str, *memories: str) -> str:
    """A passage or a name of an entry that names these memories itself."""
    link = "parent_entity_id" if kind is EntityType.PASSAGE else "source_entity_id"
    place = {"project_id": ways.shared, "projection_kind": kind.value, link: entry}
    bound = {"source_bindings": dict.fromkeys(memories, 1)}
    return await add(ways, kind, f"{kind.value} {uuid4().hex}", metadata={**place, **bound})


@over_mcp
@pytest.mark.parametrize("parts", [1, 8], ids=["short", "long"])
@pytest.mark.parametrize("change", ["edit", "correction"])
async def test_an_entry_that_a_save_takes_over_from_a_memory_being_revised_stays_open(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, change: str, parts: int
) -> None:
    title = f"Gate {uuid4().hex}"
    more = "We meet there at noon. " * (40 if parts > 1 else 0)
    old, saved, new = (
        "\n\n".join(f"{BOUGHT.format(word)} {more}{part}." for part in range(parts))
        for word in (OLD, "copper", NEW)
    )
    entry = await save("ada", title, old, kind="episode")
    memory = await text_of(ways, entry)
    other = await text_of(ways, await save("ada", f"About {title}", CODE))
    unclear = [await make(ways, EntityType.TOPIC, entry, *named) for named in ((memory, other), ())]

    async def save_again() -> None:
        await save("ada", title, saved, kind="episode")

    # The correction knows by then which entries the memory has.
    placed = once_before(
        monkeypatch, "propagate_source_correction", save_again, on=memory_lifecycle
    )
    if change == "edit":
        await edit(ways, entry, content=new)
    else:
        await correct(ways, memory, "revise", revised_content=new)

    assert placed
    assert await text_of(ways, entry) != memory
    word, text = (NEW, new) if change == "edit" else ("copper", saved)
    assert await words_of(ways, entry) == ((title, text),) * 2
    rows = {row.id: row for row in await made_from(ways, entry)}
    kinds = {row.entity_type for row in rows.values() if word in row.content}
    assert (EntityType.PASSAGE in kinds) is (parts > 1)
    assert len(kinds - {EntityType.PASSAGE}) > 1
    for name in ("ada", "grace"):
        assert await opens(ways, name, entry)
        for row in rows.values():
            assert bool(await opens(ways, name, row.id)) is (word in row.content), row
    assert all(held_back_with(rows[each], memory) for each in unclear)
    assert any(OLD in row.content for row in rows.values())
    assert all(held_back_with(row, memory) for row in rows.values() if OLD in row.content)


@over_mcp
@pytest.mark.parametrize("of", ["its entry", "a summary", "a copy"])
async def test_what_was_made_from_an_entry_is_held_back_with_each_memory_that_the_entry_names(
    ways: SimpleNamespace, save: Save, of: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    memory = await text_of(ways, entry)
    other = await text_of(ways, await save("ada", f"About {title}", CODE))
    if of != "its entry":
        # A summary names what it was made from. A copy can be listed by its memory only.
        listed = await memory_of(ways, entry)
        named = {"raw_source_ids": [memory]} if of == "a summary" else {}
        place = {"project_id": ways.shared, "source_bindings": {other: 1}, **named}
        entry = await add(ways, EntityType.EPISODE, f"All about {title}", metadata=place)
        if of == "a copy":
            metadata = {**listed.metadata, "promoted_ids": [entry]}
            await save_raw_memory(replace(listed, metadata=metadata))
    passage, name = [
        await make(ways, kind, entry, other) for kind in (EntityType.PASSAGE, EntityType.TOPIC)
    ]
    of_the_passage = await make(ways, EntityType.TOPIC, passage, other)

    await correct(ways, memory, "redact")

    for each in (entry, passage, name, of_the_passage):
        row = await ways.graph.entity_manager.get(each)
        assert held_back_with(row, memory), row


@over_mcp
@pytest.mark.parametrize("finishes", [True, False], ids=["finishes", "never finishes"])
async def test_an_edit_waits_a_moment_for_a_save_that_is_at_work_on_its_entry(
    ways: SimpleNamespace, save: Save, monkeypatch: pytest.MonkeyPatch, finishes: bool
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, OLD_TEXT)
    mark = ways.graph.entity_manager.update
    # A save opens its entry last, once everything that belongs to it is there.
    await mark(entry, {"metadata": {RECONCILE_PENDING_KEY: True}})
    waited = []

    async def wait(seconds: float) -> None:
        waited.append(seconds)
        if finishes:
            await mark(entry, {"metadata": {RECONCILE_PENDING_KEY: False}})

    monkeypatch.setattr(entity_mutations, "asyncio", SimpleNamespace(sleep=wait))
    body = {"content": NEW_TEXT}
    answer = await ways.member("ada").ask("PATCH", f"/entities/{entry}", json=body)

    assert (answer.status_code, len(waited)) == ((200, 1) if finishes else (404, 4)), answer.text
    now = (title, NEW_TEXT if finishes else OLD_TEXT)
    assert await words_of(ways, entry) == (now, now)


@over_mcp
async def test_a_revised_text_gets_its_own_facts(ways: SimpleNamespace, save: Save) -> None:
    entry = await save("ada", f"Gate {uuid4().hex}", BOUGHT.format(OLD), kind="episode")
    before = await drawn_from(ways, entry)
    assert len(before) > 1

    text = BOUGHT.format(NEW)
    await correct(ways, await text_of(ways, entry), "revise", revised_content=text)

    now = await drawn_from(ways, entry)
    assert text in now.values()
    assert OLD not in str(now)
    # Both texts name the shop, so its name is there, with what the new one says of it.
    assert before.keys() & now.keys()
    for each in now:
        assert NEW in (await opens(ways, "grace", each) or "")
    for each in before.keys() - now.keys():
        assert await opens(ways, "grace", each) is None
    assert await ways_to_find(ways, "grace", LAMP, OLD) == set()


@over_mcp
async def test_a_name_that_left_with_a_revised_text_comes_back_with_another_memory(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    [shop] = [
        each for each, fact in (await drawn_from(ways, entry)).items() if "mentions Z" in fact
    ]
    revised = {"revised_content": "The gate opens with a key."}
    await correct(ways, await text_of(ways, entry), "revise", **revised)
    assert await opens(ways, "grace", shop) is None

    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")

    assert shop in await drawn_from(ways, other)
    opened = await opens(ways, "ada", shop) or ""
    assert NEW in opened
    assert OLD not in opened


@over_mcp
@pytest.mark.parametrize("action", ["delete", "redact"])
async def test_the_facts_of_a_memory_that_is_gone_stay_away(
    ways: SimpleNamespace, save: Save, action: str
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    facts = await drawn_from(ways, entry)
    late = [(await ways.graph.entity_manager.get(entry)).model_dump(mode="json")]
    await correct(ways, await text_of(ways, entry), action)

    async def with_the_old_words() -> list[str]:
        texts = {each: await opens(ways, "ada", each) or "" for each in facts}
        texts |= {f"{each} for grace": await opens(ways, "grace", each) or "" for each in facts}
        return [each for each, text in texts.items() if OLD in text]

    # A job that was queued before the correction comes after it.
    await RunsAtOnce().enqueue_memory_projection(late, ways.id)
    assert await with_the_old_words() == []

    # The other memory names the shop too, and only that comes back with it.
    other = await save("grace", f"Shop {title}", BOUGHT.format(NEW), kind="episode")

    [shop] = facts.keys() & (await drawn_from(ways, other)).keys()
    assert NEW in (await opens(ways, "ada", shop) or "")
    assert await with_the_old_words() == []
    for each in facts.keys() - {shop}:
        assert await opens(ways, "ada", each) is None
    await RunsAtOnce().enqueue_memory_projection(late, ways.id)
    assert await with_the_old_words() == []
    for name in ("ada", "grace"):
        assert await ways_to_find(ways, name, LAMP, OLD) == set()


@over_mcp
async def test_a_name_comes_back_only_for_the_readers_of_the_memory_that_says_it(
    ways: SimpleNamespace, save: Save
) -> None:
    title = f"Gate {uuid4().hex}"
    entry = await save("ada", title, BOUGHT.format(OLD), kind="episode")
    facts = await drawn_from(ways, entry)
    revised = {"revised_content": "The gate opens with a key."}
    await correct(ways, await text_of(ways, entry), "revise", **revised)

    # Ada isn't in the project of this one.
    text = BOUGHT.format(NEW)
    other = await save("grace", f"Shop {title}", text, kind="episode", project=ways.secret)

    now = await drawn_from(ways, other)
    assert now
    assert not facts.keys() & now.keys()
    for each in facts:
        assert await opens(ways, "ada", each) is None
    for each in now:
        assert (await ways.member("ada").ask("GET", f"/entities/{each}")).status_code == 403
        assert NEW in (await opens(ways, "grace", each) or "")
