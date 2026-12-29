"""A memory is found by its ID or by the name of its source, whole or only the beginning.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest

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
    app: SimpleNamespace, source: str, *, organization: str | None = None, by: str | None = None
) -> RawMemory:
    return await remember_raw_memory(
        organization_id=organization or app.id,
        principal_id=by or app.ada,
        source_id=source,
        title=source,
        raw_content="The gate opens at nine.",
        embedding_provider=None,
    )


async def test_a_memory_is_found_by_its_whole_name_or_the_beginning(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = f"import:{uuid4().hex}"
    memory = await imported(app, source)
    elsewhere = await imported(app, source, organization=app.other_org)
    references = (memory.id, memory.id[:13], source, source[:-4])

    for reference in references:
        answer = await call(
            app,
            "GET",
            f"/resolve/{quote(reference, safe='')}",
            params={"entity_type": "raw_memory"},
        )
        assert answer.status_code == 200, answer.text
        assert [match["id"] for match in answer.json()["matches"]] == [memory.id], reference

        shown = await sibyl(app, monkeypatch, app.ada, "show", reference, "--json")
        assert shown.exit_code == 0, (reference, shown.output)
        assert json.loads(shown.stdout)["id"] == memory.id
        assert elsewhere.id not in shown.output


async def test_a_name_that_others_begin_with_finds_each_of_them_once(app: SimpleNamespace) -> None:
    source = f"import:{uuid4().hex}"
    memories = [await imported(app, name) for name in (source, f"{source}-2", f"{source}-3")]

    answer = await call(app, "GET", f"/resolve/{source}", params={"entity_type": "raw_memory"})

    found = [match["id"] for match in answer.json()["matches"]]
    assert sorted(found) == sorted(memory.id for memory in memories)


# Two rounds of reading: the first one takes as many as are asked for.
OTHERS = 25


async def test_a_memory_is_found_behind_many_that_others_saved_since(app: SimpleNamespace) -> None:
    source = f"import:{uuid4().hex}"
    first, second = [await imported(app, source) for _ in range(2)]
    for _ in range(OTHERS):
        await imported(app, source, by=app.grace)
    last = await imported(app, source)

    async def found(user: str, **asked: int) -> list[str]:
        params = {"entity_type": "raw_memory", **asked}
        answer = await call(app, "GET", f"/resolve/{source}", user, params=params)
        assert answer.status_code == 200, answer.text
        assert answer.json()["count"] == len(answer.json()["matches"])
        return [match["id"] for match in answer.json()["matches"]]

    assert await found(app.ada) == [last.id, second.id, first.id]
    assert await found(app.ada, limit=2) == [last.id, second.id]
    assert await found(app.vic) == []
    graces = await found(app.grace, limit=50)
    assert len(graces) == len({*graces}) == OTHERS
    assert {*graces}.isdisjoint({first.id, second.id, last.id})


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
