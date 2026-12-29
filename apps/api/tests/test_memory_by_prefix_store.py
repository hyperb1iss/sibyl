"""A memory is found by its ID or by the name of its source, whole or only the beginning.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import pytest

from sibyl.api.routes import resolve as resolve_routes
from sibyl.jobs.lifecycle_repair import resolve_source_authority
from sibyl_core import runtime_ports
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.surreal_content import RawMemory, remember_raw_memory
from tests.test_cli_remember_store import nobodys_home as nobodys_home, sibyl  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414


async def imported(
    app: SimpleNamespace,
    source: str,
    *,
    organization: str | None = None,
    by: str | None = None,
    **readers: Any,
) -> RawMemory:
    return await remember_raw_memory(
        organization_id=organization or app.id,
        principal_id=by or app.ada,
        source_id=source,
        title=source,
        raw_content="The gate opens at nine.",
        embedding_provider=None,
        **readers,
    )


async def found_by(app: SimpleNamespace, user: str, reference: str, **asked: Any) -> list[str]:
    params = {"entity_type": "raw_memory", **asked}
    answer = await call(app, "GET", f"/resolve/{quote(reference, safe='')}", user, params=params)
    assert answer.status_code == 200, answer.text
    assert answer.json()["count"] == len(answer.json()["matches"])
    return [match["id"] for match in answer.json()["matches"]]


async def test_a_memory_is_found_by_its_whole_name_or_the_beginning(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = f"import:{uuid4().hex}"
    memory = await imported(app, source)
    elsewhere = await imported(app, source, organization=app.other_org)
    references = (memory.id, memory.id[:13], source, source[:-4])

    for reference in references:
        assert await found_by(app, app.ada, reference) == [memory.id], reference

        shown = await sibyl(app, monkeypatch, app.ada, "show", reference, "--json")
        assert shown.exit_code == 0, (reference, shown.output)
        assert json.loads(shown.stdout)["id"] == memory.id
        assert elsewhere.id not in shown.output


async def test_a_name_that_others_begin_with_finds_each_of_them_once(app: SimpleNamespace) -> None:
    source = f"import:{uuid4().hex}"
    memories = [await imported(app, name) for name in (source, f"{source}-2", f"{source}-3")]

    found = await found_by(app, app.ada, source)
    assert sorted(found) == sorted(memory.id for memory in memories)


# Two rounds of reading: the first one takes as many as are asked for.
OTHERS = 25


async def test_a_memory_is_found_behind_many_that_others_saved_since(app: SimpleNamespace) -> None:
    source = f"import:{uuid4().hex}"
    first, second = [await imported(app, source) for _ in range(2)]
    others = [await imported(app, source, by=app.grace) for _ in range(OTHERS)]
    last = await imported(app, source)

    assert await found_by(app, app.ada, source) == [last.id, second.id, first.id]
    assert await found_by(app, app.ada, source, limit=2) == [last.id, second.id]
    assert await found_by(app, app.vic, source) == []
    newest_first = [memory.id for memory in reversed(others)]
    for limit in (1, 3, OTHERS - 1, OTHERS, 50):
        assert await found_by(app, app.grace, source, limit=limit) == newest_first[:limit]


async def test_each_memory_of_one_person_is_found_by_its_own_readers(app: SimpleNamespace) -> None:
    """Grace saves them all under one name, and only who may read them differs."""
    source = f"import:{uuid4().hex}"
    closed = await imported(app, source, by=app.grace, memory_scope="project", scope_key=app.secret)
    shared = await imported(app, source, by=app.grace, memory_scope="project", scope_key=app.shared)
    private = await imported(app, source, by=app.grace)
    # Nobody opens one of these by its ID, not even the person who saved it.
    await imported(app, source, by=app.grace, memory_scope="organization")

    assert await found_by(app, app.ada, source) == [shared.id]
    assert await found_by(app, app.grace, source) == [private.id, shared.id, closed.id]


async def test_a_memory_saved_between_two_looks_repeats_none(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = f"import:{uuid4().hex}"
    memories = [await imported(app, source) for _ in range(3)]
    read = resolve_routes.resolve_raw_memory_prefix

    async def read_and_save(**asked: Any) -> list[RawMemory]:
        matches = await read(**asked)
        await imported(app, source, by=app.grace)
        return matches

    monkeypatch.setattr(resolve_routes, "resolve_raw_memory_prefix", read_and_save)
    await imported(app, source, by=app.grace)

    # The first look ends at the second memory of three, and the next one begins there.
    found = await found_by(app, app.ada, source, limit=3)
    assert found == [memory.id for memory in reversed(memories)]


async def test_a_shared_copy_is_found_by_the_beginning_of_its_id(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Where a server that starts puts the lookup of what an author may read.
    monkeypatch.setattr(runtime_ports, "_source_authority_resolver", resolve_source_authority)
    memory = await imported(app, f"import:{uuid4().hex}", by=app.grace)
    body = {
        "source_ids": [memory.id],
        "target_scope": "project",
        "target_scope_key": app.shared,
        "source_scope": "private",
    }
    shared = await call(app, "POST", "/memory/share", app.grace, json=body)
    assert shared.status_code == 200, shared.text
    (copy,) = shared.json()["promoted_ids"]

    for reader, sees in ((app.grace, True), (app.ada, True), (app.vic, False)):
        for reference in (copy, copy[:-4]):
            answer = await call(app, "GET", f"/resolve/{reference}", reader)
            ids = [match["id"] for match in answer.json()["matches"]]
            assert ids == ([copy] if sees else []), reference


async def test_an_entry_is_found_behind_many_in_a_closed_project(app: SimpleNamespace) -> None:
    prefix = f"task_{uuid4().hex[:8]}"

    async def task(name: str, project: str) -> str:
        row = Entity(
            id=f"{prefix}{name}",
            entity_type=EntityType.TASK,
            name=name,
            metadata={"project_id": project},
        )
        return await store(app, row)

    for number in range(OTHERS):
        await task(f"a{number:02}", app.secret)
    open_to_ada = [await task(name, app.shared) for name in ("b", "c")]

    answer = await call(app, "GET", f"/resolve/{prefix}", params={"entity_type": "task"})

    assert [match["id"] for match in answer.json()["matches"]] == open_to_ada
