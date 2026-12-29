"""A memory is found by its ID or by the name of its source, whole or only the beginning.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest

from sibyl.api.routes import memory as memory_routes
from sibyl_core.services.surreal_content import RawMemory, remember_raw_memory
from tests.test_cli_remember_store import sibyl
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414


async def imported(app: SimpleNamespace, source: str, organization: str | None = None) -> RawMemory:
    return await remember_raw_memory(
        organization_id=organization or app.id,
        principal_id=app.ada,
        source_id=source,
        title=source,
        raw_content="The gate opens at nine.",
        embedding_provider=None,
    )


async def test_a_memory_is_found_by_its_whole_name_or_the_beginning(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.app.include_router(memory_routes.router, prefix="/api")
    source = f"import:{uuid4().hex}"
    memory = await imported(app, source)
    elsewhere = await imported(app, source, organization=str(uuid4()))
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
