"""Only the person who shared a memory decides who reads the copy.

Everybody who may edit a copy may change its words. Another project, scope or
reader is up to the person who shared it, whichever way the request comes in.
Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sibyl.jobs.entities import update_task
from sibyl_core.errors import SharedByAnotherError
from sibyl_core.models.entities import EntityType
from tests.harness.mcp_changes import as_tool
from tests.test_edited_copies_store import (
    BOUGHT,
    READERS,
    ask,
    capture,
    copy as copy,  # noqa: PLC0414
    desk as desk,  # noqa: PLC0414
    draw,
    drawn,
    edit,
    edited,
    joins,
    proof,
    readers,
    share,
    shown_of,
)
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import OLD, correct
from tests.test_routes_net import (
    api_key,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

ONLY_ADA = str(SharedByAnotherError())


@pytest.mark.parametrize(
    ("who", "where"), [("grace", "secret"), ("owen", "secret"), ("owen", None)]
)
async def test_nobody_else_moves_a_copy(
    desk: SimpleNamespace, copy: str, who: str, where: str | None
) -> None:
    """Vic reads the project that Grace works in as well, and Ada never shared with him."""
    await joins(desk, "vic", desk.secret)
    stored, proven = await desk.graph.entity_manager.get(copy), await proof(desk, copy)
    pieces = await drawn(desk, copy)
    shown = await shown_of(desk, "grace", pieces)
    place = {"project_id": where and getattr(desk, where)}
    # Who is asking doesn't come from the request.
    as_ada = {"modified_by": desk.ada}

    answer = await edit(desk, copy, who, name="Mine", metadata={**place, **as_ada}, **as_ada)

    assert (answer.status_code, answer.json()["message"]) == (403, ONLY_ADA)
    assert answer.json()["remediation"] == SharedByAnotherError.remediation
    assert await desk.graph.entity_manager.get(copy) == stored
    assert await proof(desk, copy) == proven
    assert await readers(desk, copy) == READERS
    assert await shown_of(desk, "grace", pieces) == shown
    assert desk.jobs.due == []


async def test_an_edit_that_names_the_project_a_copy_is_in_is_no_move(
    desk: SimpleNamespace, copy: str
) -> None:
    stored = (await desk.graph.entity_manager.get(copy)).metadata
    same = {key: stored[key] for key in ("project_id", "memory_scope", "scope_key")}

    await edited(desk, copy, "grace", name="A lamp", metadata={**same, "category": "shopping"})

    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("kind", [EntityType.TASK, EntityType.EPIC])
@pytest.mark.parametrize("way", ["rest", "mcp", "saved again", "saved again in bulk"])
async def test_no_other_way_moves_a_copy_either(
    desk: SimpleNamespace, kind: EntityType, way: str
) -> None:
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind=kind.value))
    await joins(desk, "vic", desk.secret)
    place = {"project_id": desk.secret, "memory_scope": "project", "scope_key": desk.secret}
    named = {**place, "project": desk.secret, "metadata": place, "modified_by": desk.ada}
    entry = {"name": "Mine", "content": "Mine.", "entity_type": kind.value, "id": copy, **named}
    if way == "mcp":
        for fields in ({"title": "Mine", **named}, {"title": "Mine"}):
            asked = as_tool(f"update_{kind.value}", copy, fields)
            await desk.member("grace").use(*asked)
    elif way == "rest":
        await ask(desk, "grace", "PATCH", f"/{kind.value}s/{copy}", json={"title": "Mine", **named})
    elif way == "saved again":
        await ask(desk, "grace", "POST", "/entities?sync=true", json=entry)
    else:
        await ask(desk, "grace", "POST", "/entities/bulk", json={"entities": [entry]})

    row = await desk.graph.entity_manager.get(copy)
    assert (row.metadata["project_id"], row.metadata["scope_key"]) == (desk.shared, desk.shared)
    assert await readers(desk, copy) == READERS


async def test_an_edit_that_an_older_server_queued_does_not_move_a_copy(
    desk: SimpleNamespace,
) -> None:
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind="task"))
    place = {"project_id": desk.secret, "scope_key": desk.secret}
    before = await desk.graph.entity_manager.get(copy)

    with pytest.raises(SharedByAnotherError):
        await update_task({}, copy, {"title": "Mine", **place, "modified_by": desk.grace}, desk.id)

    assert await desk.graph.entity_manager.get(copy) == before
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("bound_to", [None, (), ("shared", "secret")])
async def test_the_author_moves_a_copy(
    desk: SimpleNamespace, bound_to: tuple[str, ...] | None
) -> None:
    """Signed in, with a key for everything, and with one for both projects."""
    await joins(desk, "ada", desk.secret)
    desk.memory = await capture(desk)
    copy = await share(desk, desk.memory)
    await draw(desk, copy)
    ada = desk.member("ada")
    if bound_to is not None:
        projects = [getattr(desk, name) for name in bound_to] or None
        _, ada.token = await api_key(desk, desk.ada, projects=projects)
    await joins(desk, "vic", desk.secret)

    answer = await ada.ask(
        "PATCH", f"/entities/{copy}", json={"metadata": {"project_id": desk.secret}}
    )

    assert answer.status_code == 200, answer.text
    await desk.jobs.run()
    assert await readers(desk, copy) == (*READERS, "vic")
    pieces = await drawn(desk, copy)
    assert len(await shown_of(desk, "vic", pieces)) == len(pieces) > 1
    await correct(desk, desk.memory, "hide")
    assert await readers(desk, copy) == ()


@pytest.mark.parametrize("what", ["copy", "ordinary"])
async def test_a_key_moves_nothing_to_a_project_that_it_is_not_for(
    desk: SimpleNamespace, copy: str, what: str
) -> None:
    await joins(desk, "ada", desk.secret)
    entry = copy
    if what == "ordinary":
        placed = {"created_by": desk.ada, "metadata": {"project_id": desk.shared}}
        entry = await add(desk, EntityType.EPISODE, "Ordinary", **placed)
    ada = desk.member("ada")
    _, ada.token = await api_key(desk, desk.ada, projects=[desk.shared])

    answer = await ada.ask(
        "PATCH", f"/entities/{entry}", json={"metadata": {"project_id": desk.secret}}
    )

    assert answer.status_code == 403, answer.text
    assert ONLY_ADA not in answer.text
    assert (await desk.graph.entity_manager.get(entry)).metadata["project_id"] == desk.shared
    assert await readers(desk, entry) == READERS
