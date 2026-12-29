"""One title or one name, several rows: which of them a context pack shows.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from sibyl.jobs.entities import project_memory_batch
from sibyl_core.models.context import ContextIntent
from sibyl_core.models.entities import EntityType
from sibyl_core.tools.context import compile_context
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414


async def pack(ways: SimpleNamespace, name: str, goal: str, **fields: object) -> list[dict]:
    asked = {"goal": goal, "limit": 50, "include_related": False, **fields}
    answer = await call(ways, "POST", "/context/pack", user=getattr(ways, name), json=asked)
    assert answer.status_code == 200, answer.text
    return [item for section in answer.json()["sections"] for item in section["items"]]


def ids(items: list[dict]) -> set[str]:
    return {item["id"] for item in items}


@pytest.mark.parametrize("mode", ["native", "naive"])
async def test_a_pack_has_both_memories_that_share_a_title(
    ways: SimpleNamespace, mode: str
) -> None:
    title = f"Quasarwombat standup {uuid4().hex[:8]}"
    fields = {"metadata": {"project_id": ways.shared}}
    by_ada, by_grace, again = [
        await add(ways, EntityType.DECISION, title, created_by=author, content=text, **fields)
        for author, text in [
            (ways.ada, "Ada ships the importer."),
            (ways.grace, "Grace reviews the importer."),
            (ways.grace, "Grace  reviews the importer.\n"),
        ]
    ]

    way = {} if mode == "native" else {"evidence": {"retrieval_mode": "naive"}}
    for name in ("ada", "grace"):
        found = ids(await pack(ways, name, title, **way)) & {by_ada, by_grace, again}
        # The same words under the same title are one memory, whoever stored them.
        assert by_ada in found
        assert len(found) == 2


async def test_a_pack_has_a_saved_entry_once(ways: SimpleNamespace) -> None:
    """The entry stands for the memory behind it, and for the text that it had before."""
    title = f"Quasarwombat retro {uuid4().hex[:8]}"
    ada = ways.member("ada")
    for text in ("The importer took three weeks.", "It took four weeks, with the reviews."):
        asked = {"title": title, "content": text, "kind": "decision", "project": ways.shared}
        status, told = await ada.use("remember", asked)
        assert status == 200, told

    items = [item for item in await pack(ways, "ada", title) if item["name"] == title]

    assert [item["type"] for item in items] == ["decision"]
    assert items[0]["content"] == "It took four weeks, with the reviews."


@pytest.mark.parametrize("mode", ["native", "naive"])
async def test_a_pack_over_many_projects_has_the_memories_beside_the_names(
    ways: SimpleNamespace, mode: str
) -> None:
    """Each project has a row of its own for a name that its notes mention."""
    projects = [f"project_{uuid4().hex[:12]}" for _ in range(8)]
    for project in projects:
        text = f"We moved the Ledger to SurrealDB for {project}. Grace Hopper signed for it."
        fields = {"content": text, "metadata": {"project_id": project}}
        note = await add(ways, EntityType.EPISODE, f"Week of {project}", **fields)
        entry = await ways.graph.entity_manager.get(note)
        drawn = await project_memory_batch({}, [entry.model_dump(mode="json")], ways.id)
        assert not drawn["errors"]
    choices = {
        await add(
            ways,
            EntityType.DECISION,
            f"Choice {number}",
            content=f"The Ledger stays on SurrealDB for reason number {number}.",
            metadata={"project_id": project},
        )
        for number, project in enumerate(projects)
    }

    found = await compile_context(
        "SurrealDB Ledger",
        organization_id=ways.id,
        principal_id=ways.ada,
        accessible_projects=set(projects),
        allowed_memory_scope_keys=None,
        intent=ContextIntent.PLAN,
        limit=12,
        naive_retrieval=mode == "naive",
        record_exposure=False,
    )

    assert choices <= {item.id for item in found.items}
    topics = [item.name for item in found.items if item.type == "topic"]
    assert topics
    assert len(topics) == len(set(topics))
