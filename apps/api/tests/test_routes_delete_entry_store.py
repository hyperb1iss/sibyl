"""Deleting an entry takes along what was made from it alone.

Names, facts and passages were taken from an entry's text, and a finished task has
lessons. The rows go in one transaction, and leave what else is made from something
that stays. Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a
live server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.event_types import WSEvent
from sibyl.api.routes import entity_mutations
from sibyl.core_runtime_ports import ApiQueuePort
from sibyl.jobs import entities as entity_jobs, queue
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.memory_extraction import ExtractedMemoryEntity
from sibyl_core.projection import memory as projection
from sibyl_core.projection.passages import reproject_entity_passages
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_records import lesson_ids
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.tools.admin import create_backup, restore_backup
from tests.test_deleted_account_purge_store import (
    add_task,
    app as app,  # noqa: PLC0414
    ask,
    live_namespace as live_namespace,  # noqa: PLC0414
    new_word,
    note_over_mcp,
    org as org,  # noqa: PLC0414
    people as people,  # noqa: PLC0414
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)
from tests.test_every_named_entry_store import Jobs
from tests.test_every_read_agrees_store import LearningQueue, add

SENTENCE = "I bought a brass lamp from Harbor Lighting for the hallway last Friday. "
LONG = "\n\n".join([SENTENCE * 8] * 6)
STEPS = "1. Buy the lamp.\n2. Hang the lamp.\n"
EITHER_AUDIENCE = pytest.mark.parametrize("scope", ["private", "project"])


def readers(app: SimpleNamespace, scope: str) -> dict[str, str]:
    """Metadata for an entry that only its writer reads, or the whole project."""
    if scope == "private":
        return {"memory_scope": "private", "project_id": app.shared}
    return {"memory_scope": "project", "scope_key": app.shared, "project_id": app.shared}


async def stored(app: SimpleNamespace) -> dict[str, dict[str, Any]]:
    rows = await app.graph.client.execute_query("SELECT * OMIT name_embedding FROM entity;")
    return {row["uuid"]: row for row in normalize_records(rows)}


async def made_from(app: SimpleNamespace, *entries: str) -> dict[str, str]:
    """The names, facts and passages of these entries, and what each of them is."""
    return {
        uuid: row["attributes"]["category"]
        for uuid, row in (await stored(app)).items()
        if row["attributes"].get("source_entity_id") in entries
    }


async def called(app: SimpleNamespace, name: str) -> str:
    [uuid] = [uuid for uuid, row in (await stored(app)).items() if row["name"] == name]
    return uuid


async def draw(app: SimpleNamespace, entry: str, *names: str) -> None:
    """Take names, facts and passages from an entry, as the jobs do after a save."""
    source = await app.graph.entity_manager.get(entry)
    found = [
        ExtractedMemoryEntity(name=name, summary="A shop.", evidence=source.content[:80])
        for name in names
    ]
    common = {
        "entity_manager": app.graph.entity_manager,
        "relationship_manager": app.graph.relationship_manager,
        "group_id": app.id,
        "generate_embeddings": False,
    }
    await projection.project_memory_entity(source=source, **common)
    await reproject_entity_passages(source=source, **common)
    await projection.project_extracted_memory_entities(
        sources=[source], extractions_by_source_id={entry: found}, **common
    )


async def write(app: SimpleNamespace, who: str, title: str, scope: str = "project") -> str:
    said = {"name": title, "content": f"{title}. {LONG}", "entity_type": "episode"}
    placed = {"metadata": readers(app, scope)}
    return (await ask(app.member(who), "/entities?sync=true", **said, **placed))["id"]


async def finish(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, who: str, word: str, scope: str
) -> str:
    """A task with a note on it and with what it taught, a private one over REST."""
    task = await add_task(app.member(who), word, **readers(app, scope))
    await note_over_mcp(app.member(who), task, word)
    with monkeypatch.context() as patched:
        patched.setattr(queue, "get_queue", LearningQueue)
        done = {"learnings": f"{STEPS}{word}. {LONG}"}
        if scope == "private":
            await ask(app.member(who), f"/tasks/{task}/complete", **done)
        else:
            said = {"action": "complete_task", "entity_id": task, "data": done}
            status, answer = await app.member(who).use("manage", said)
            assert status == 200, answer
    await draw(app, f"episode_{task}", f"Shop {word}")
    return task


async def learning_job(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, task: str, kind: str = "episode"
) -> Callable[[], Awaitable[Any]]:
    """The job that writes down what a task taught, to be run at any time and more than once."""
    given: list[Callable[[], Awaitable[Any]]] = []

    class Waiting:
        def __getattr__(self, name: str) -> Any:
            async def enqueue(*arguments: Any, **named: Any) -> str:
                if name == f"enqueue_create_learning_{kind}":
                    job = getattr(entity_jobs, f"create_learning_{kind}")
                    given.append(partial(job, {}, *arguments, **named))
                return "a job"

            return enqueue

    with monkeypatch.context() as patched:
        patched.setattr(queue, "get_queue", Waiting)
        await ask(app.member("ada"), f"/tasks/{task}/complete", learnings=STEPS)
    [job] = given
    return job


async def delete_only_the_task(app: SimpleNamespace, task: str) -> None:
    """Owen moves the task, and Grace deletes it. She may not delete what it taught."""
    await set_role(app, "grace", app.shared, "project_contributor")
    await set_role(app, "grace", app.secret, "project_maintainer")
    moved = {"metadata": {"project_id": app.secret}}
    await app.member("owen").ask("PATCH", f"/entities/{task}?sync=true", json=moved)
    await delete(app, "grace", task)


async def delete(app: SimpleNamespace, who: str, entry: str) -> None:
    answer = await app.member(who).ask("DELETE", f"/entities/{entry}")
    assert answer.status_code == 204, answer.text


async def set_role(app: SimpleNamespace, who: str, project: str, role: str) -> None:
    [found] = normalize_records(
        await app.auth.execute_query(
            "SELECT uuid FROM projects WHERE graph_project_id = $project;", project=project
        )
    )
    member = {"project_id": found["uuid"], "user_id": getattr(app, who)}
    await app.auth.execute_query(
        "DELETE project_members WHERE project_id = $project_id AND user_id = $user_id;", **member
    )
    record = {"uuid": str(uuid4()), "organization_id": app.id, "role": role, **member}
    await app.auth.execute_query("CREATE project_members CONTENT $record;", record=record)


async def assert_deleted(app: SimpleNamespace, *entries: str) -> None:
    """Neither a row nor a link is there, and a restore can tell that they were deleted."""
    assert (await stored(app)).keys().isdisjoint(entries)
    links = normalize_records(
        await app.graph.client.execute_query("SELECT source_id, target_id FROM relates_to;")
    )
    assert {end for link in links for end in link.values()}.isdisjoint(entries)
    states = normalize_records(
        await app.graph.client.execute_query(
            "SELECT source_id, deleted FROM source_states WHERE source_kind = 'graph_entity';"
        )
    )
    known = {state["source_id"]: state["deleted"] for state in states}
    assert {entry: known.get(entry) for entry in entries} == dict.fromkeys(entries, True)


@EITHER_AUDIENCE
async def test_an_entry_goes_with_what_was_taken_from_it(
    people: SimpleNamespace, scope: str
) -> None:
    app = people
    word = new_word()
    other = await write(app, "grace", f"Hall {word}", scope)
    await draw(app, other, f"Kept {word}")
    kept = (await stored(app)).keys()
    entry = await write(app, "grace", word, scope)
    await draw(app, entry, f"Shop {word}")
    parts = await made_from(app, entry)
    # A server draws facts and plain names only from what several people can read.
    facts = {"memory_fact_projection"} if scope == "project" else set()
    assert set(parts.values()) == {"memory_projection", "passage_projection", *facts}

    await delete(app, "grace", entry)

    await assert_deleted(app, entry, *parts)
    assert (await stored(app)).keys() == kept


async def test_a_name_stays_until_the_last_entry_that_mentions_it_goes(
    people: SimpleNamespace,
) -> None:
    app = people
    name = f"Shop {new_word()}"
    first, second, third = [await write(app, "grace", f"{title} {name}") for title in "ABC"]
    for entry in (first, second, third):
        await draw(app, entry, name)
    shop = await called(app, name)

    await delete(app, "grace", third)
    assert (await stored(app))[shop]["attributes"]["source_entity_id"] == first
    await delete(app, "grace", first)
    assert shop in await stored(app)
    # The job that the delete asked for.
    await draw(app, second, name)
    assert (await stored(app))[shop]["attributes"]["source_entity_id"] == second

    await delete(app, "grace", second)
    await assert_deleted(app, first, second, third, shop)


async def test_a_name_goes_with_the_last_entry_when_no_job_has_drawn_it_again(
    people: SimpleNamespace,
) -> None:
    app = people
    name = f"Shop {new_word()}"
    first, second = [await write(app, "grace", f"{title} {name}") for title in "AB"]
    for entry in (first, second):
        await draw(app, entry, name)
    shop = await called(app, name)

    await delete(app, "grace", first)
    assert (await stored(app))[shop]["attributes"]["source_entity_id"] == first
    await delete(app, "grace", second)

    await assert_deleted(app, first, second, shop)


@pytest.mark.parametrize(("count", "rounds"), [(2, 4), (8, 1)], ids=["two", "eight"])
async def test_entries_that_go_at_the_same_time_take_the_names_they_share(
    people: SimpleNamespace, count: int, rounds: int
) -> None:
    app = people
    for _ in range(rounds):
        kept = (await stored(app)).keys()
        name = f"Shop {new_word()}"
        entries = [await write(app, "grace", f"{title} {name}") for title in "ABCDEFGH"[:count]]
        for entry in entries:
            await draw(app, entry, name)
        made = (await stored(app)).keys() - kept
        assert await called(app, name) in made

        await asyncio.gather(*(delete(app, "grace", entry) for entry in entries))

        await assert_deleted(app, *made)
        assert (await stored(app)).keys() == kept


@pytest.mark.parametrize("what", ["entry", "project"])
async def test_a_delete_is_complete_when_the_look_after_it_fails(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    app = people
    entry = app.shared if what == "project" else await write(app, "grace", new_word())
    delete_at_once = EntityManager._delete_at_once
    said: list[Any] = []

    async def failing(self: EntityManager, *asked: Any) -> dict[str, Any]:
        if said:
            said.append("no answer")
            raise ConnectionError("no answer")
        said.append("deleted")
        return await delete_at_once(self, *asked)

    async def telling(event: WSEvent, data: dict[str, Any], **_: Any) -> None:
        said.append((event, data["id"]))

    async def redrawing(_client: Any, _organization_id: str, left: list[str]) -> bool:
        said.append(left)
        return True

    monkeypatch.setattr(EntityManager, "_delete_at_once", failing)
    monkeypatch.setattr(entity_mutations, "broadcast_event", telling)
    monkeypatch.setattr(entity_mutations, "redraw_shared_names", redrawing)

    await delete(app, "owen", entry)

    assert said == ["deleted", "no answer", (WSEvent.ENTITY_DELETED, entry), [entry]]
    await assert_deleted(app, entry)
    projects = "SELECT uuid FROM projects WHERE graph_project_id = $project;"
    left = normalize_records(await app.auth.execute_query(projects, project=app.shared))
    assert len(left) == (0 if what == "project" else 1)


async def test_a_fact_stays_that_a_second_entry_says_too(people: SimpleNamespace) -> None:
    app = people
    first, second = [await write(app, "grace", new_word()) for _ in range(2)]
    await draw(app, first)
    [fact, *others] = [
        uuid
        for uuid, category in (await made_from(app, first)).items()
        if category == "memory_fact_projection"
    ]
    link = Relationship(
        id=f"rel_{uuid4().hex}",
        source_id=second,
        target_id=fact,
        relationship_type=RelationshipType.MENTIONS,
        metadata={"auto_projected": True},
    )
    await app.graph.relationship_manager.create_direct_bulk([link], generate_embeddings=False)

    await delete(app, "grace", first)

    assert fact in await stored(app)
    await assert_deleted(app, first, *others)


async def test_an_edited_name_goes_with_its_entry(people: SimpleNamespace) -> None:
    """Nobody can open it without the entry."""
    app = people
    name = f"Shop {new_word()}"
    entry = await write(app, "grace", f"A {name}")
    await draw(app, entry, name)
    shop = await called(app, name)
    change = {"description": "It has lamps."}
    edited = await app.member("ada").ask("PATCH", f"/entities/{shop}?sync=true", json=change)
    assert edited.status_code == 200, edited.text

    await delete(app, "grace", entry)

    await assert_deleted(app, entry, shop)


@EITHER_AUDIENCE
async def test_a_task_goes_with_what_it_taught(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    app = people
    kept_task = await finish(app, monkeypatch, "grace", new_word(), scope)
    kept = (await stored(app)).keys()
    assert set(lesson_ids(kept_task)) <= kept
    word = new_word()
    task = await finish(app, monkeypatch, "grace", word, scope)
    made = (await stored(app)).keys() - kept
    assert {task, *lesson_ids(task)} <= made
    assert set((await made_from(app, f"episode_{task}")).values()) >= {
        "memory_projection",
        "passage_projection",
    }

    await delete(app, "grace", task)

    await assert_deleted(app, *made)
    assert (await stored(app)).keys() == kept
    found = {"query": word, "limit": 50, "all_projects": True}
    _status, answer = await app.member("grace").use("search", found)
    assert not [uuid for uuid in made if uuid in answer]


@pytest.mark.parametrize("why", ["edited", "tagged", "linked by an entry", "linked by the server"])
async def test_a_lesson_stays_that_somebody_uses(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    app = people
    task = await finish(app, monkeypatch, "grace", new_word(), "project")
    lesson, procedure = lesson_ids(task)
    ada = app.member("ada")
    if why == "linked by an entry":
        said = {"name": f"Lamps {task}", "content": "Lamps", "entity_type": "decision"}
        placed = {"metadata": readers(app, "project"), "related_to": [lesson]}
        await ask(ada, "/entities?sync=true", **said, **placed)
    elif why == "linked by the server":
        like_it = await add(app, EntityType.DECISION, "Lamps", metadata=readers(app, "project"))
        link = Relationship(
            id=f"rel_{like_it}",
            source_id=like_it,
            target_id=lesson,
            relationship_type=RelationshipType.RELATED_TO,
            metadata={"auto_linked": True},
        )
        await app.graph.relationship_manager.create_direct_bulk([link], generate_embeddings=False)
    else:
        change = {"content": "Hang it higher."} if why == "edited" else {"tags": ["lamps"]}
        edited = await ada.ask("PATCH", f"/entities/{lesson}?sync=true", json=change)
        assert edited.status_code == 200, edited.text
    parts = await made_from(app, lesson)

    await delete(app, "grace", task)

    if why == "linked by the server":
        await assert_deleted(app, task, *lesson_ids(task), *parts)
        return
    await assert_deleted(app, task, procedure)
    assert {lesson, *parts} <= (await stored(app)).keys()


@pytest.mark.parametrize("start", ["the other lesson", "its own name"])
async def test_a_lesson_stays_that_somebody_linked_to(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    app = people
    word = new_word()
    task = await finish(app, monkeypatch, "grace", word, "project")
    lesson, procedure = lesson_ids(task)
    name = await called(app, f"Shop {word}")
    source, target = (lesson, procedure) if start == "the other lesson" else (name, lesson)
    # Ada's link counts as an edit of the row that it starts from.
    link = {"related_to": [target], "expected_revision": (await stored(app))[source]["revision"]}
    await ask(app.member("ada"), f"/entities/{source}/links", **link)
    kept = {source, target, *await made_from(app, source, target)}

    await delete(app, "grace", task)

    await assert_deleted(app, task)
    assert kept <= (await stored(app)).keys()


async def test_a_name_is_drawn_again_when_the_lesson_it_came_from_goes(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    word = new_word()
    task = await finish(app, monkeypatch, "grace", word, "project")
    other = await write(app, "grace", f"Hall {word}")
    await draw(app, other, f"Shop {word}")
    jobs = Jobs()
    monkeypatch.setattr("sibyl_core.runtime_ports._queue_port", ApiQueuePort())
    monkeypatch.setattr(queue, "get_queue", lambda: jobs)

    await delete(app, "grace", task)

    assert await called(app, f"Shop {word}") in await stored(app)
    [asked] = [job for job in jobs.given if job.startswith("enqueue_memory_projection")]
    assert other in asked


async def test_a_lesson_stays_that_the_caller_may_not_delete(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task moved to a project where Grace is a maintainer, and the lesson didn't."""
    app = people
    task = await finish(app, monkeypatch, "ada", new_word(), "project")
    kept = {*lesson_ids(task), *await made_from(app, f"episode_{task}")}
    moved = {"metadata": {"project_id": app.secret}}
    answer = await app.member("owen").ask("PATCH", f"/entities/{task}?sync=true", json=moved)
    assert answer.status_code == 200, answer.text
    await set_role(app, "grace", app.shared, "project_contributor")
    await set_role(app, "grace", app.secret, "project_maintainer")

    await delete(app, "grace", task)

    assert task not in await stored(app)
    assert kept <= (await stored(app)).keys()


async def test_nothing_goes_because_a_request_says_what_it_was_made_from(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Grace writes the ids of her entry and her task into rows of Ada's, then deletes both."""
    app = people
    await set_role(app, "grace", app.shared, "project_maintainer")
    adas = await write(app, "ada", new_word())
    shop = f"Shop {new_word()}"
    await draw(app, adas, shop)
    task = await finish(app, monkeypatch, "ada", new_word(), "project")
    bystanders = {adas, task, *lesson_ids(task), *await made_from(app, adas, f"episode_{task}")}
    hers = await write(app, "grace", new_word())
    her_task = await add_task(app.member("grace"), new_word())
    name = await called(app, shop)
    for row in (adas, name, task, *lesson_ids(task)):
        for mine in (hers, her_task):
            planted = {
                "id": f"episode_{her_task}",
                "uuid": f"episode_{her_task}",
                "task_id": mine,
                "source_entity_id": mine,
                "parent_entity_id": mine,
                "projection_kind": "mention",
                "category": "memory_projection",
                "modified_by": None,
            }
            for said in ({"metadata": planted}, planted):
                await app.member("grace").ask("PATCH", f"/entities/{row}?sync=true", json=said)
    said = {"name": "Lamps", "content": "Lamps", "entity_type": "episode"}
    for planted in ({"id": f"episode_{her_task}"}, {"uuid": f"episode_{her_task}"}):
        body = {**said, **planted, "metadata": {**readers(app, "project"), **planted}}
        await app.member("ada").ask("POST", "/entities?sync=true", json=body)
    assert (await stored(app)).keys().isdisjoint(lesson_ids(her_task))
    parts = await made_from(app, hers)
    before = (await stored(app)).keys()
    assert bystanders <= before - parts.keys()

    await delete(app, "grace", hers)
    await delete(app, "grace", her_task)

    assert before - (await stored(app)).keys() == {hers, her_task, *parts}


@pytest.mark.parametrize("when", ["before the rows", "before the links"])
async def test_a_job_draws_nothing_from_an_entry_that_goes_meanwhile(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    app = people
    word = new_word()
    entry = await write(app, "grace", word)
    kept = (await stored(app)).keys() - {entry, *await made_from(app, entry)}
    write_rows = projection._write_projection_entities

    async def deleting_first(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(projection, "_write_projection_entities", write_rows)
        if when == "before the rows":
            await delete(app, "grace", entry)
        written = await write_rows(*arguments, **named)
        if when == "before the links":
            await delete(app, "grace", entry)
        return written

    monkeypatch.setattr(projection, "_write_projection_entities", deleting_first)
    await draw(app, entry, f"Shop {word}")

    assert (await stored(app)).keys() == kept


async def test_a_job_draws_a_name_again_that_goes_while_it_writes(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    word = new_word()
    names = [f"Shop {word}", f"Hall {word}"]
    first, second = [await write(app, "grace", new_word()) for _ in range(2)]
    await draw(app, first, names[0])
    shop = await called(app, names[0])
    write_rows = projection._write_projection_entities

    gone: list[str] = []

    async def deleting_then(manager: Any, rows: list[Any], **named: Any) -> Any:
        written = await write_rows(manager, rows, **named)
        if not gone and names[0] in {row.name for row in rows}:
            # The name was there when the job looked, and goes before its links.
            await delete(app, "grace", first)
            assert shop not in await stored(app)
            gone.append(shop)
        return written

    monkeypatch.setattr(projection, "_write_projection_entities", deleting_then)
    await draw(app, second, *names)

    assert gone == [shop]
    parts = await made_from(app, second)
    assert {await called(app, name) for name in names} <= parts.keys()
    links = await app.graph.client.execute_query(
        "SELECT VALUE target_id FROM relates_to WHERE source_id = $entry AND name = 'MENTIONS';",
        entry=second,
    )
    assert {shop, await called(app, names[1])} <= set(links)


async def test_a_job_that_draws_twice_says_all_that_it_stored(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller queues vectors for the rows that it is told about."""
    app = people
    word = new_word()
    shared = f"We met Harbor{word} Lighting there."
    texts = [shared, f"{shared} Then Wilma{word} Quick came. And Peter{word} Slow left."]
    placed = {"metadata": readers(app, "project")}
    first, second = [
        await add(app, EntityType.EPISODE, title, content=text, **placed)
        for title, text in zip("AB", texts, strict=True)
    ]
    write_rows = projection._write_projection_entities
    rounds: list[int] = []

    async def deleting_then(*arguments: Any, **named: Any) -> Any:
        written = await write_rows(*arguments, **named)
        rounds.append(len(written.created_ids))
        if len(rounds) == 1:
            await delete(app, "grace", first)
        return written

    async def draw_from(entry: str) -> Any:
        return await projection.project_memory_entity(
            source=await app.graph.entity_manager.get(entry),
            entity_manager=app.graph.entity_manager,
            relationship_manager=app.graph.relationship_manager,
            group_id=app.id,
            generate_embeddings=False,
        )

    await draw_from(first)
    monkeypatch.setattr(projection, "_write_projection_entities", deleting_then)
    result = await draw_from(second)

    assert len(rounds) == 2
    assert min(rounds) > 0
    told = [row.id for row in result.created_projected_entities]
    assert sorted(told) == sorted(await made_from(app, second))
    assert result.projected_entities == len(told)


async def test_a_name_that_cannot_be_linked_stays_with_its_entry(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    word = new_word()
    entry = await write(app, "grace", word)

    async def fails(*_arguments: Any, **_named: Any) -> Any:
        raise ConnectionError("the store is away")

    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", fails)
    await draw(app, entry, f"Shop {word}")

    assert await called(app, f"Shop {word}") in await made_from(app, entry)


@pytest.mark.parametrize("then", ["deleted", "deleted with its lessons", "saved again"])
async def test_a_job_learns_nothing_from_a_task_that_goes_meanwhile(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    app = people
    task = await add_task(app.member("grace"), new_word())
    kept = (await stored(app)).keys() - {task}
    monkeypatch.setattr(queue, "get_queue", LearningQueue)
    if then == "deleted with its lessons":
        await ask(app.member("grace"), f"/tasks/{task}/complete", learnings="1. Wait.\n2. Look.")
        assert {*lesson_ids(task)} <= (await stored(app)).keys()
    create = EntityManager.create_direct
    written: list[str] = []

    async def deleting_first(self: EntityManager, entity: Any, **more: Any) -> str:
        if entity.id in lesson_ids(task):
            written.append(entity.id)
            if len(written) == 1:
                await delete(app, "grace", task)
                if then == "saved again":
                    again = Entity(id=task, name="Lamps", entity_type=EntityType.TASK)
                    await create(self, again, generate_embedding=False)
        return await create(self, entity, **more)

    monkeypatch.setattr(EntityManager, "create_direct", deleting_first)

    done = {"learnings": STEPS}
    answer = await app.member("grace").ask("POST", f"/tasks/{task}/complete", json=done)

    assert answer.status_code == 200, answer.text
    assert written
    assert (await stored(app)).keys() - kept == ({task} if then == "saved again" else set())


async def test_a_lesson_goes_with_its_task_when_its_job_failed(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    kept = (await stored(app)).keys() - {task}
    job = await learning_job(app, monkeypatch, task)
    create = EntityManager.create_direct
    lesson = f"episode_{task}"

    async def failing_after(self: EntityManager, entity: Any, **more: Any) -> str:
        assert await create(self, entity, **more) == lesson
        assert lesson in await stored(app)
        await delete(app, "grace", task)
        raise ConnectionError("no answer")

    monkeypatch.setattr(EntityManager, "create_direct", failing_after)
    with pytest.raises(ConnectionError):
        await job()
    await job()

    assert (await stored(app)).keys() == kept


@pytest.mark.parametrize("fails", ["_deletable_notes", "_deletable_lessons"])
async def test_a_delete_succeeds_when_the_last_look_fails(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    look = getattr(entity_mutations, fails)
    looks: list[str] = []
    said: list[object] = []

    async def failing_after_the_commit(*arguments: Any, **named: Any) -> list[Any]:
        looks.append(fails)
        if len(looks) == 2:
            assert task not in await stored(app)
            raise ConnectionError("no answer")
        return await look(*arguments, **named)

    async def telling(event: WSEvent, data: dict[str, Any], **_: Any) -> None:
        said.append((event, data["id"]))

    async def redrawing(_client: Any, _organization_id: str, left: list[str]) -> bool:
        said.append(left)
        return True

    monkeypatch.setattr(entity_mutations, fails, failing_after_the_commit)
    monkeypatch.setattr(entity_mutations, "broadcast_event", telling)
    monkeypatch.setattr(entity_mutations, "redraw_shared_names", redrawing)

    await delete(app, "grace", task)

    assert len(looks) == 2
    assert said == [(WSEvent.ENTITY_DELETED, task), [task]]


async def test_a_lesson_goes_that_a_job_stores_while_its_task_is_deleted(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    kept = (await stored(app)).keys() - {task}
    job = await learning_job(app, monkeypatch, task)
    look = entity_mutations._deletable_lessons
    done: list[Any] = []

    async def storing_after_the_look(*arguments: Any, **named: Any) -> list[str]:
        lessons = await look(*arguments, **named)
        if not done:
            done.append(await job())
            assert done[0]["episode_id"] in await stored(app)
        return lessons

    redrawn: list[str] = []

    async def redrawing(_client: Any, _organization_id: str, left: list[str]) -> bool:
        redrawn.extend(left)
        return True

    monkeypatch.setattr(entity_mutations, "_deletable_lessons", storing_after_the_look)
    monkeypatch.setattr(entity_mutations, "redraw_shared_names", redrawing)

    await delete(app, "grace", task)

    assert redrawn == [task, done[0]["episode_id"]]
    assert (await stored(app)).keys() == kept


@pytest.mark.parametrize("when", ["before the job", "during the job"])
async def test_a_learning_job_leaves_a_lesson_that_the_delete_kept(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    app = people
    task = await finish(app, monkeypatch, "ada", new_word(), "project")
    kept = {*lesson_ids(task), *await made_from(app, f"episode_{task}")}
    create = EntityManager.create_direct
    gone: list[str] = []

    async def moved_and_deleted() -> None:
        if not gone:
            gone.append(task)
            await delete_only_the_task(app, task)

    async def deleting_first(self: EntityManager, entity: Any, **more: Any) -> str:
        if entity.id in lesson_ids(task):
            await moved_and_deleted()
        return await create(self, entity, **more)

    one_at_a_time = asyncio.Lock()

    class OneAtATime(LearningQueue):
        """A job that reads the task between the move and the delete may not go on."""

        def __getattr__(self, name: str) -> Any:
            enqueue = super().__getattr__(name)

            async def in_turn(*arguments: Any, **named: Any) -> str:
                async with one_at_a_time:
                    if "learning" in name and when == "before the job":
                        await moved_and_deleted()
                    return await enqueue(*arguments, **named)

            return in_turn

    monkeypatch.setattr(EntityManager, "create_direct", deleting_first)
    monkeypatch.setattr(queue, "get_queue", OneAtATime)

    await ask(app.member("ada"), f"/tasks/{task}/complete", learnings=STEPS)

    assert gone
    left = await stored(app)
    assert task not in left
    assert kept <= left.keys()


@pytest.mark.parametrize("then", ["writes it too", "fails before it writes"])
async def test_a_learning_job_leaves_a_lesson_of_another_job_that_the_delete_kept(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    job = await learning_job(app, monkeypatch, task)
    create = EntityManager.create_direct
    writes: list[str] = []

    async def after_the_other(self: EntityManager, entity: Any, **more: Any) -> str:
        writes.append(entity.id)
        if len(writes) == 1:
            await job()
            assert entity.id in await stored(app)
            await delete_only_the_task(app, task)
            if then == "fails before it writes":
                raise ConnectionError("no answer")
        return await create(self, entity, **more)

    monkeypatch.setattr(EntityManager, "create_direct", after_the_other)
    with suppress(ConnectionError):
        await job()

    left = await stored(app)
    assert writes == [f"episode_{task}"] * 2
    assert task not in left
    assert writes[0] in left


@pytest.mark.parametrize("other", ["no other job", "another job that replaces it"])
async def test_a_learning_job_leaves_its_own_lesson_that_the_delete_kept(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """The other job writes once the first one ends, or just before that one deletes."""
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    job = await learning_job(app, monkeypatch, task)
    create, delete_many = EntityManager.create_direct, EntityManager.delete_many
    others: list[asyncio.Task[Any]] = []
    waits, goes_on = asyncio.Event(), asyncio.Event()

    async def in_turn(self: EntityManager, entity: Any, **more: Any) -> str:
        if asyncio.current_task() in others:
            waits.set()
            await goes_on.wait()
            return await create(self, entity, **more)
        if other != "no other job":
            others.append(asyncio.create_task(job()))
            await waits.wait()
        lesson = await create(self, entity, **more)
        await delete_only_the_task(app, task)
        return lesson

    async def after_the_other(self: EntityManager, ids: list[str], **more: Any) -> set[str]:
        if more.get("at_revision") == (task, 0) and not goes_on.is_set():
            goes_on.set()
            await asyncio.gather(*others)
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(EntityManager, "create_direct", in_turn)
    monkeypatch.setattr(EntityManager, "delete_many", after_the_other)
    async with asyncio.timeout(60):
        await job()
        goes_on.set()
        await asyncio.gather(*others)

    left = await stored(app)
    assert task not in left
    assert left[f"episode_{task}"]["revision"] == 1


@pytest.mark.parametrize("kind", ["episode", "procedure"])
async def test_two_learning_jobs_store_nothing_for_a_task_that_is_gone(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    app = people
    task = await add_task(app.member("ada"), new_word(), **readers(app, "project"))
    kept = (await stored(app)).keys() - {task}
    job = await learning_job(app, monkeypatch, task, kind)
    create = EntityManager.create_direct
    writes: list[str] = []
    gone = asyncio.Event()

    async def together(self: EntityManager, entity: Any, **more: Any) -> str:
        writes.append(entity.id)
        if len(writes) == 2:
            await delete(app, "grace", task)
            gone.set()
        await gone.wait()
        return await create(self, entity, **more)

    monkeypatch.setattr(EntityManager, "create_direct", together)
    async with asyncio.timeout(60):
        await asyncio.gather(job(), job())

    assert writes == [f"{kind}_{task}"] * 2
    assert (await stored(app)).keys() == kept


@pytest.mark.parametrize("when", ["before the rows", "before the links"])
async def test_a_job_draws_again_only_from_what_is_left(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Two entries in one job share a name, and one of them goes while it writes."""
    app = people
    word = new_word()
    kept = (await stored(app)).keys()
    texts = [f"We met Harbor{word} Lighting. {who}{word} Quick came." for who in ("Wilma", "Peter")]
    goes, stays = [
        await add(app, EntityType.EPISODE, title, content=text, metadata=readers(app, "project"))
        for title, text in zip("AB", texts, strict=True)
    ]
    write_rows = projection._write_projection_entities
    rounds: list[int] = []

    async def deleting_then(*arguments: Any, **named: Any) -> Any:
        rounds.append(len(arguments[1]))
        if len(rounds) == 1 and when == "before the rows":
            await delete(app, "grace", goes)
        written = await write_rows(*arguments, **named)
        if len(rounds) == 1 and when == "before the links":
            await delete(app, "grace", goes)
        return written

    monkeypatch.setattr(projection, "_write_projection_entities", deleting_then)
    result = await projection.project_memory_entities(
        sources=[await app.graph.entity_manager.get(entry) for entry in (goes, stays)],
        entity_manager=app.graph.entity_manager,
        relationship_manager=app.graph.relationship_manager,
        group_id=app.id,
        generate_embeddings=False,
    )

    assert len(rounds) == 2
    assert rounds[1] < rounds[0]
    parts = await made_from(app, stays)
    assert await called(app, f"Harbor{word} Lighting") in parts
    assert (await stored(app)).keys() - kept == {stays, *parts}
    assert {row.id for row in result.created_projected_entities} == parts.keys()


async def two_entries(app: SimpleNamespace) -> list[str]:
    """Two entries that have a name each."""
    return [
        await add(
            app,
            EntityType.EPISODE,
            title,
            content=f"{title}{new_word()} Quick came.",
            metadata=readers(app, "project"),
        )
        for title in ("Wilma", "Peter")
    ]


async def draw_from(app: SimpleNamespace, entries: list[str]) -> set[str]:
    """Run the job that draws names from entries, and say which rows it reports."""
    result = await projection.project_memory_entities(
        sources=[await app.graph.entity_manager.get(entry) for entry in entries],
        entity_manager=app.graph.entity_manager,
        relationship_manager=app.graph.relationship_manager,
        group_id=app.id,
        generate_embeddings=False,
    )
    assert result.projected_entities == len(result.created_projected_entities)
    return {row.id for row in result.created_projected_entities}


@pytest.mark.parametrize("when", ["before it reads again", "before it writes again"])
async def test_nothing_is_left_when_a_second_entry_goes_while_a_job_draws_again(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    app = people
    kept = (await stored(app)).keys()
    entries = await two_entries(app)
    write_rows, look = projection._write_projection_entities, projection._gone_meanwhile
    leaving = list(entries)

    async def deleting_first(*arguments: Any, **named: Any) -> Any:
        await delete(app, "grace", leaving.pop(0))
        return await write_rows(*arguments, **named)

    async def deleting_after(*arguments: Any) -> set[str]:
        gone = await look(*arguments)
        if when == "before it reads again" and leaving:
            await delete(app, "grace", leaving.pop(0))
        return gone

    monkeypatch.setattr(projection, "_write_projection_entities", deleting_first)
    monkeypatch.setattr(projection, "_gone_meanwhile", deleting_after)
    reported = await draw_from(app, entries)

    assert not leaving
    assert (await stored(app)).keys() == kept
    assert reported == set()


async def test_a_job_reports_what_is_stored_when_it_can_take_back_only_a_part(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both entries go before the job writes. Then the second cleanup fails."""
    app = people
    kept = (await stored(app)).keys()
    entries = await two_entries(app)
    write_rows, delete_many = projection._write_projection_entities, EntityManager.delete_many
    cleanups: list[str] = []

    async def deleting_first(*arguments: Any, **named: Any) -> Any:
        for entry in entries:
            await delete(app, "grace", entry)
        monkeypatch.setattr(EntityManager, "delete_many", failing_the_second_time)
        return await write_rows(*arguments, **named)

    async def failing_the_second_time(self: EntityManager, ids: list[str], **more: Any) -> set[str]:
        cleanups.extend(ids)
        if len(cleanups) == 2:
            raise ConnectionError("no answer")
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(projection, "_write_projection_entities", deleting_first)
    reported = await draw_from(app, entries)

    assert sorted(cleanups) == sorted(entries)
    assert reported == (await stored(app)).keys() - kept
    assert len(reported) == 1


async def test_a_restore_brings_none_of_it_back(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = people
    monkeypatch.setattr(queue, "get_queue", Jobs)
    kept = (await stored(app)).keys()
    word = new_word()
    task = await finish(app, monkeypatch, "grace", word, "project")
    entry = await write(app, "grace", word)
    await draw(app, entry, f"Corner {word}")
    made = (await stored(app)).keys() - kept
    backup = await create_backup(organization_id=app.id)
    assert backup.success, backup.message
    await delete(app, "grace", task)
    await delete(app, "grace", entry)

    result = await restore_backup(backup.backup_data, organization_id=app.id, skip_existing=True)

    assert result.success, result.message
    await assert_deleted(app, *made)
