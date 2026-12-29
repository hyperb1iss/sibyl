"""What a search was asked for decides which rows it reads, and not only which it shows.

It reads the best few rows. If those are of another project, or have another
status, and are dropped only afterwards, the search finds nothing although the
project has what was asked for.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.tasks.manager import TaskManager
from sibyl_core.tools.conflicts import find_similar_entities
from sibyl_core.tools.search import search
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

ASKED = "walrus ledger"
# More than any search reads for ten results.
CROWD = 160


async def put(ways: SimpleNamespace, rows: list[dict[str, Any]]) -> None:
    """Many rows at once, as a save would write them."""
    now = datetime.now(UTC)
    common = {"group_id": ways.id, "created_by": ways.ada, "created_at": now, "updated_at": now}
    await ways.graph.client.execute_query(
        "INSERT INTO entity $rows RETURN NONE;", rows=[{**common, **row} for row in rows]
    )


def crowd(
    project: str, kind: str = "decision", size: int = CROWD, **fields: Any
) -> list[dict[str, Any]]:
    """Rows that match better than any other row does.

    With the words in more than half of all rows, the ranking would turn around.
    """
    return [
        {
            "uuid": f"{kind}_{uuid4().hex[:12]}",
            "entity_type": kind,
            "name": f"The walrus ledger, walrus page {number}",
            "content": f"Walrus ledger number {number}.",
            "project_id": project,
            "attributes": {"project_id": project, **fields},
            **fields,
        }
        for number in range(size)
    ]


@pytest.fixture
async def busy(ways: SimpleNamespace) -> SimpleNamespace:
    """An organization with many entries, where few of them are about this."""
    await put(
        ways,
        [
            {
                "uuid": f"note_{uuid4().hex[:12]}",
                "entity_type": "note",
                "name": f"Harbour crane {number}",
                "content": f"The crane lifts container {number} before lunch.",
                "project_id": ways.other,
                "attributes": {"project_id": ways.other},
            }
            for number in range(400)
        ],
    )
    return ways


async def five(ways: SimpleNamespace, kind: EntityType, **metadata: Any) -> set[str]:
    """Entries of the project that mention it in a longer text."""
    return {
        await add(
            ways,
            kind,
            f"Note of week {number}",
            content=f"Billing copies the walrus ledger for the auditors in week {number}, "
            "with some longer remarks on tax, postage, and the price of paper.",
            metadata={"project_id": ways.shared, **metadata},
        )
        for number in range(5)
    }


async def found(ways: SimpleNamespace, **asked: Any) -> set[str]:
    body = {"query": ASKED, "limit": 10, "project": ways.shared, **asked}
    answer = await call(ways, "POST", "/search", user=ways.ada, json=body)
    assert answer.status_code == 200, answer.text
    return {row["id"] for row in answer.json()["results"]}


async def test_a_project_finds_its_entries_beside_better_ones_of_another(
    busy: SimpleNamespace,
) -> None:
    mine = await five(busy, EntityType.DECISION)
    await put(busy, crowd(busy.other))

    assert await found(busy) == mine
    assert await found(busy, types=["decision"]) == mine


async def test_a_status_finds_its_tasks_beside_better_ones_with_another(
    busy: SimpleNamespace,
) -> None:
    mine = await five(busy, EntityType.TASK, status="done")
    await put(busy, crowd(busy.shared, "task", status="todo"))

    assert await found(busy, types=["task"], status="done") == mine


async def test_what_a_task_resembles_is_looked_for_among_what_its_reader_can_open(
    busy: SimpleNamespace,
) -> None:
    reader = ReaderScope(busy.ada, {busy.shared}, None)
    done = await five(busy, EntityType.TASK, status="done")
    patterns = await five(busy, EntityType.PATTERN)
    for kind in ("task", "pattern"):
        await put(busy, crowd(busy.other, kind, 40, status="done"))
    await put(busy, crowd(busy.shared, "task", 40, status="todo"))
    tasks = TaskManager(busy.graph.entity_manager, busy.graph.relationship_manager)
    seed = await tasks._entity_manager.get(min(done))

    alike = await tasks.find_similar_tasks(
        seed.model_copy(update={"title": ASKED, "description": "", "domain": None}),
        [seed.status],
        reader=reader,
    )
    knowledge = await tasks.suggest_task_knowledge(ASKED, "", [], reader=reader)
    warned = await find_similar_entities(
        ASKED,
        "",
        busy.id,
        allowed_memory_scope_keys=None,
        entity_types=["pattern"],
        min_score=0,
        principal_id=busy.ada,
        accessible_projects={busy.shared},
    )

    assert {task.id for task, _score in alike} == done - {seed.id}
    assert {entry for entry, _score in knowledge.patterns} == patterns
    assert {entry for entry, *_ in warned} == patterns


async def test_the_copies_of_a_name_come_after_everything_else(ways: SimpleNamespace) -> None:
    """Each project has a row of its own for a name that its notes mention."""
    projects = [f"project_{number}" for number in range(CROWD)]
    drawn = {"category": "memory_projection"}
    rows = [
        {**row, "entity_type": "topic", "name": "Walrus Ledger", "content": "Walrus Ledger"}
        for project in projects
        for row in crowd(project, size=1, **drawn)
    ]
    for row in rows:
        row.pop("category")
    await put(ways, rows)
    mine = {
        await add(
            ways,
            EntityType.DECISION,
            f"Choice {number}",
            content=f"The ledger of the walrus stays on paper, for reason number {number}.",
            metadata={"project_id": project},
        )
        for number, project in enumerate(projects[:5])
    }

    answer = await search(
        ASKED,
        organization_id=ways.id,
        principal_id=ways.ada,
        accessible_projects=set(projects),
        limit=10,
    )

    names = [result.name for result in answer.results]
    assert len(names) == 10
    assert {result.id for result in answer.results[:6]} >= mine
    # The copies are still there, for somebody who looks through the pages.
    assert names[6:] == ["Walrus Ledger"] * 4
