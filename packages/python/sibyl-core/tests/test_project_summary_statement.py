"""A project summary is one grouped statement, not a walk over every task."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_entity_work_items as work_items
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_entities import EntityManager

GROUP_ID = "org-summary"
PROJECT_ID = "project_hub"
READERS = [
    {"exclude_private_memory": True, "shared_audiences": []},
    {"private_memory_owner": "ada", "shared_audiences": [("team", "core")]},
]


async def everything(rows: Mapping[str, Entity]) -> Mapping[str, Entity]:
    return rows


def _task(uuid: str, status: str, priority: str = "medium") -> dict[str, Any]:
    return {
        "uuid": uuid,
        "entity_type": "task",
        "name": f"Task {uuid}",
        "status": status,
        "priority": priority,
    }


class _SummaryClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def execute_query(self, query: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((query, params))
        if "GROUP BY status" in query and "doing:" in query:
            return [self.payload]
        if "entity_type = $entity_type" in query:
            return []
        return []


@pytest.mark.asyncio
async def test_summary_reads_counts_and_buckets_from_one_statement() -> None:
    client = _SummaryClient(
        {
            "status_counts": [
                {"status": "todo", "n": 500},
                {"status": "done", "n": 390},
                {"status": "Done", "n": 3},
                {"status": "doing", "n": 2},
                {"status": None, "n": 8},
            ],
            "doing": [_task("d1", "doing"), _task("d2", "doing")],
            "blocked": [_task("b1", "blocked")],
            "review": [],
            "recent": [_task("r1", "todo"), _task("r2", "todo"), _task("r3", "todo")],
            "critical": [_task("c1", "todo", "critical")],
            "high": [_task("h1", "todo", "high"), _task("h2", "todo", "high")],
            "flagged": [_task("f1", "todo", "someday")],
        }
    )
    manager = EntityManager(client, group_id=GROUP_ID)  # type: ignore[arg-type]

    summary = await manager.get_project_summary(PROJECT_ID, readable=everything)

    task_statements = [(q, p) for q, p in client.queries if "FROM entity" in q]
    assert len(task_statements) == 2  # the summary RETURN and the epic list
    statement, params = task_statements[0]
    assert "SELECT *" not in statement
    assert "LIMIT $actionable_limit" in statement
    assert "LIMIT $critical_limit" in statement
    assert "START" not in statement
    assert params == {
        "group_id": GROUP_ID,
        "project_id": PROJECT_ID,
        "actionable_limit": 5,
        "critical_limit": 3,
    }
    assert summary["status_counts"] == {"todo": 508, "done": 393, "doing": 2}
    assert summary["total_tasks"] == 903
    assert summary["progress_pct"] == 43.5
    assert [task["id"] for task in summary["actionable_tasks"]] == ["d1", "d2", "b1", "r1", "r2"]
    assert [task["id"] for task in summary["critical_tasks"]] == ["c1", "h1", "h2"]
    assert summary["epics"] == []


@pytest.mark.asyncio
async def test_summary_only_asks_progress_for_the_epics_it_lists() -> None:
    client = _SummaryClient({"status_counts": []})
    manager = EntityManager(client, group_id=GROUP_ID)  # type: ignore[arg-type]
    epic = Entity(
        id="epic_one",
        entity_type=EntityType.EPIC,
        name="Epic one",
        description="",
        organization_id=GROUP_ID,
        metadata={"status": "active"},
    )
    manager.list_epics_for_project = AsyncMock(return_value=[epic])  # type: ignore[method-assign]
    manager._epic_progress_map = AsyncMock(  # type: ignore[method-assign]
        return_value={"epic_one": {"total_tasks": 4, "completed_tasks": 1}}
    )

    summary = await manager.get_project_summary(
        PROJECT_ID,
        readable=everything,
        private_memory_owner="ada",
        shared_audiences=[("team", "core")],
        epic_limit=2,
    )

    manager.list_epics_for_project.assert_awaited_once_with(
        PROJECT_ID,
        limit=2,
        enrich_progress=False,
        exclude_private_memory=False,
        private_memory_owner="ada",
        shared_audiences=[("team", "core")],
    )
    manager._epic_progress_map.assert_awaited_once_with({"epic_one"}, project_id=PROJECT_ID)
    assert summary["epics"] == [
        {
            "id": "epic_one",
            "name": "Epic one",
            "status": "active",
            "progress_pct": 25.0,
            "total_tasks": 4,
        }
    ]
    assert summary["total_tasks"] == 0


@pytest.mark.asyncio
async def test_summary_names_only_the_rows_its_reader_is_answered() -> None:
    """The statement narrows for speed. What it lets through is still asked about."""
    tasks = [_task("hers", "doing", "critical"), _task("theirs", "doing", "critical")]
    client = _SummaryClient(
        {"status_counts": [{"status": "doing", "n": 2}], "doing": tasks, "critical": tasks}
    )
    manager = EntityManager(client, group_id=GROUP_ID)  # type: ignore[arg-type]
    asked: list[set[str]] = []

    async def hers(rows: Mapping[str, Entity]) -> Mapping[str, Entity]:
        asked.append(set(rows))
        return {"hers": rows["hers"]}

    summary = await manager.get_project_summary(PROJECT_ID, readable=hers)

    assert asked == [{"hers", "theirs"}]
    for named in ("actionable_tasks", "critical_tasks"):
        assert [task["id"] for task in summary[named]] == ["hers"]
    assert summary["total_tasks"] == 2


@pytest.mark.asyncio
async def test_a_task_with_a_title_over_the_limit_is_named_like_the_others() -> None:
    too_long = _task("long", "doing") | {"name": "x" * 201}
    client = _SummaryClient({"status_counts": [], "doing": [too_long, _task("d1", "doing")]})
    manager = EntityManager(client, group_id=GROUP_ID)  # type: ignore[arg-type]

    summary = await manager.get_project_summary(PROJECT_ID, readable=everything)

    assert [task["id"] for task in summary["actionable_tasks"]] == ["long", "d1"]


@pytest.fixture(params=["embedded", "live"])
async def graph(request: pytest.FixtureRequest) -> AsyncIterator[SurrealGraphClient]:
    """An embedded store, then a SurrealDB server when
    SIBYL_LIVE_SURREAL_TESTS=1 and SIBYL_SURREAL_URL name one."""
    url = "memory://"
    if request.param == "live":
        url = os.environ.get("SIBYL_SURREAL_URL", "")
        if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1" or (
            not url or is_embedded_surreal_url(url)
        ):
            pytest.skip("live SurrealDB tests are disabled")
    client = SurrealGraphClient(
        group_id=f"summary-plan-{uuid4().hex[:10]}",
        url=url,
        username=os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
        password=os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
        namespace_prefix="verify_",
        database="graph",
    )
    try:
        await prepare_graph_schema(client)
        yield client
    finally:
        if request.param == "live":
            await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", READERS)
async def test_narrowing_to_a_reader_keeps_every_select_on_its_index(
    graph: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, reader: dict[str, Any]
) -> None:
    await graph.execute_query(
        "INSERT INTO entity $rows;",
        rows=[
            {
                "uuid": f"plan-{index:03d}",
                "name": f"row {index}",
                "entity_type": ["task", "epic", "note", "task"][index % 4],
                "group_id": graph.group_id,
                "project_id": PROJECT_ID if index % 3 else "project_other",
                "status": ["todo", "doing", "blocked", "review", "done"][index % 5],
                "priority": ["critical", "high", "medium"][index % 3],
                "attributes": {},
            }
            for index in range(120)
        ],
    )
    selects: dict[str, str] = {}
    sent: list[tuple[str, dict[str, Any]]] = []
    build, execute_query = work_items._project_summary_selects, graph.execute_query

    def building(clauses: Sequence[str]) -> dict[str, str]:
        selects.update(build(clauses))
        return selects

    async def recording(query: str, **params: Any) -> Any:
        sent.append((query, params))
        return await execute_query(query, **params)

    monkeypatch.setattr(work_items, "_project_summary_selects", building)
    monkeypatch.setattr(graph, "execute_query", recording)
    await EntityManager(graph, group_id=graph.group_id).get_project_summary(
        PROJECT_ID, readable=everything, **reader
    )

    statement, params = sent[0]
    for_everyone = build([])
    assert selects.keys() == {"status_counts", *work_items._SUMMARY_BUCKETS}
    for key, select in selects.items():
        assert select in statement
        walks_table, walked_table = [
            "TableScan" in plan or "Iterate Table" in plan
            for plan in [
                json.dumps(await execute_query(f"{asked} EXPLAIN FULL;", **params), default=str)
                for asked in (select, for_everyone[key])
            ]
        ]
        # The embedded planner takes no index for a filter with an OR.
        assert walks_table == walked_table, key
        assert is_embedded_surreal_url(graph._url) or not walks_table, key
