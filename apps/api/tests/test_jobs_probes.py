"""The probe replay job, against rows shaped the way the graph actually returns them.

Every assertion here exists because a hand-shaped double let the job look
correct while addressing columns that do not exist. The rows below carry the
real column names: the model's metadata is the `attributes` column, the logical
id is `uuid`, and `normalize_records` moves the Surreal record id out of `id`
into `record_id`, so a job reading `id` gets nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sibyl.jobs import probes
from sibyl.jobs.probes import replay_memory_probes, replay_memory_probes_all_orgs
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.projection.passages import passage_entity_id
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema

_GROUP = "org-probe-replay"
_PARENT = "episode_probe_parent"


def _candidate_row(*, probes: list[str], uuid: str = _PARENT) -> dict[str, Any]:
    return {
        "record_id": f"entity:{uuid}",
        "uuid": uuid,
        "created_at": datetime.now(UTC),
        "attributes": {
            "memory_probes": probes,
            "memory_scope": "private",
            "principal_id": "user-1",
        },
    }


def _passage_row(*, index: int, parent: str = _PARENT) -> dict[str, Any]:
    return {
        "record_id": f"entity:passage-{index}",
        "uuid": passage_entity_id(parent, index),
        "parent_entity_id": parent,
    }


class _RecordingClient:
    def __init__(
        self,
        candidates: list[dict[str, Any]],
        passages: list[dict[str, Any]],
        *,
        matches: bool = True,
    ) -> None:
        self._candidates = candidates
        self._passages = passages
        self._matches = matches
        self.queries: list[tuple[str, dict[str, Any]]] = []

    @property
    def receipts(self) -> list[dict[str, Any]]:
        return [params for query, params in self.queries if "UPDATE" in query]

    async def execute_query(self, query: str, **params: Any) -> Any:
        # Named for the method the graph runtime's client actually exposes. The
        # low-level protocol also has `query`, and a double offering that name
        # would let a job calling it pass here and fail live.
        self.queries.append((query, dict(params)))
        if "UPDATE" in query:
            return [{"uuid": params["uuid"]}] if self._matches else []
        return self._passages if "parent_entity_id IN" in query else self._candidates


def _runtime(client: Any) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(client=client)


def _rehearsal(*, retrievable: int, total: int) -> dict[str, Any]:
    return {"total": total, "retrievable": retrievable, "probes": [], "truncated": False}


@pytest.mark.asyncio
async def test_replay_reads_the_columns_the_graph_actually_has() -> None:
    client = _RecordingClient([_candidate_row(probes=["why"])], [_passage_row(index=0)])
    rehearse = AsyncMock(return_value=_rehearsal(retrievable=1, total=1))

    with (
        patch(
            "sibyl.jobs.probes._get_graph_runtime",
            AsyncMock(return_value=_runtime(client)),
        ),
        patch("sibyl.jobs.probes.rehearse_memory_probes", rehearse),
    ):
        summary = await replay_memory_probes({}, group_id=_GROUP)

    assert summary["memories"] == 1
    assert summary["probes_total"] == 1
    assert summary["probes_retrievable"] == 1
    assert summary["failures"] == 0

    candidate_query = client.queries[0][0]
    assert "attributes.memory_probes" in candidate_query
    assert "metadata.memory_probes" not in candidate_query
    # 3.x rejects ORDER BY on a field absent from a non-star projection.
    assert "created_at" in candidate_query.split("FROM")[0]


@pytest.mark.asyncio
async def test_replay_addresses_the_memory_by_its_logical_id() -> None:
    """The record id is not what the receipt write or a search result speaks."""
    client = _RecordingClient([_candidate_row(probes=["why"])], [_passage_row(index=0)])
    rehearse = AsyncMock(return_value=_rehearsal(retrievable=1, total=1))

    with (
        patch(
            "sibyl.jobs.probes._get_graph_runtime",
            AsyncMock(return_value=_runtime(client)),
        ),
        patch("sibyl.jobs.probes.rehearse_memory_probes", rehearse),
    ):
        await replay_memory_probes({}, group_id=_GROUP)

    assert rehearse.await_args.kwargs["entity_id"] == _PARENT
    assert rehearse.await_args.kwargs["passage_ids"] == (passage_entity_id(_PARENT, 0),)
    assert rehearse.await_args.kwargs["surface"] == "replay"
    [written] = client.receipts
    assert written["uuid"] == _PARENT
    assert written["receipt"]["retrievable"] == 1


@pytest.mark.asyncio
async def test_a_receipt_that_matched_no_row_is_counted_as_a_failure() -> None:
    """An update that matches nothing does not raise, so silence has to be caught."""
    client = _RecordingClient([_candidate_row(probes=["why"])], [], matches=False)

    with (
        patch(
            "sibyl.jobs.probes._get_graph_runtime",
            AsyncMock(return_value=_runtime(client)),
        ),
        patch(
            "sibyl.jobs.probes.rehearse_memory_probes",
            AsyncMock(return_value=_rehearsal(retrievable=0, total=1)),
        ),
    ):
        summary = await replay_memory_probes({}, group_id=_GROUP)

    assert summary["failures"] == 1


@pytest.mark.asyncio
async def test_a_memory_without_probes_is_not_replayed() -> None:
    client = _RecordingClient([_candidate_row(probes=[])], [])

    with (
        patch(
            "sibyl.jobs.probes._get_graph_runtime",
            AsyncMock(return_value=_runtime(client)),
        ),
        patch("sibyl.jobs.probes.rehearse_memory_probes", AsyncMock()) as rehearse,
    ):
        summary = await replay_memory_probes({}, group_id=_GROUP)

    assert summary["memories"] == 0
    rehearse.assert_not_awaited()
    assert client.receipts == []


@pytest.mark.asyncio
async def test_a_failing_passage_lookup_still_replays_against_the_parent() -> None:
    class _HalfBrokenClient(_RecordingClient):
        async def execute_query(self, query: str, **params: Any) -> Any:
            if "parent_entity_id IN" in query:
                msg = "index unavailable"
                raise RuntimeError(msg)
            return await super().execute_query(query, **params)

    client = _HalfBrokenClient([_candidate_row(probes=["why"])], [])
    rehearse = AsyncMock(return_value=_rehearsal(retrievable=1, total=1))

    with (
        patch(
            "sibyl.jobs.probes._get_graph_runtime",
            AsyncMock(return_value=_runtime(client)),
        ),
        patch("sibyl.jobs.probes.rehearse_memory_probes", rehearse),
    ):
        summary = await replay_memory_probes({}, group_id=_GROUP)

    assert summary["memories"] == 1
    assert rehearse.await_args.kwargs["passage_ids"] == ()


@pytest.mark.asyncio
async def test_all_orgs_reports_a_self_retrievable_percentage() -> None:
    with (
        patch("sibyl.jobs.probes._list_organization_ids", AsyncMock(return_value=["a", "b"])),
        patch(
            "sibyl.jobs.probes.replay_memory_probes",
            AsyncMock(
                side_effect=[
                    {"probes_total": 4, "probes_retrievable": 3},
                    {"probes_total": 4, "probes_retrievable": 1},
                ]
            ),
        ),
    ):
        summary = await replay_memory_probes_all_orgs({})

    assert summary["orgs_succeeded"] == 2
    assert summary["probes_total"] == 8
    assert summary["self_retrievable_pct"] == 50.0


@pytest.mark.asyncio
async def test_one_orgs_failure_does_not_stop_the_walk() -> None:
    with (
        patch("sibyl.jobs.probes._list_organization_ids", AsyncMock(return_value=["a", "b"])),
        patch(
            "sibyl.jobs.probes.replay_memory_probes",
            AsyncMock(
                side_effect=[
                    RuntimeError("graph down"),
                    {"probes_total": 1, "probes_retrievable": 1},
                ]
            ),
        ),
    ):
        summary = await replay_memory_probes_all_orgs({})

    assert summary["orgs_failed"] == 1
    assert summary["orgs_succeeded"] == 1
    assert summary["self_retrievable_pct"] == 100.0


@pytest.fixture
async def probe_graph(monkeypatch):
    """A real graph whose rehearsals only record which memory was asked about."""
    client = SurrealGraphClient(group_id=_GROUP, url="memory://")
    await prepare_graph_schema(client)
    manager = EntityManager(client, group_id=_GROUP)
    asked: list[str] = []

    async def rehearse(*, entity_id: str, **_kwargs: object) -> dict[str, Any]:
        asked.append(entity_id)
        return {
            **_rehearsal(retrievable=1, total=1),
            "checked_at": datetime.now(UTC).isoformat(),
        }

    monkeypatch.setattr(probes, "rehearse_memory_probes", rehearse)
    monkeypatch.setattr(probes, "_get_graph_runtime", AsyncMock(return_value=_runtime(client)))
    yield manager, asked
    await client.close()


async def _write_memory(manager: EntityManager, name: str, *, age: timedelta) -> None:
    written_at = datetime.now(UTC) - age
    await manager.create_direct(
        Entity(
            id=name,
            entity_type=EntityType.EPISODE,
            name=name,
            organization_id=_GROUP,
            metadata={"memory_probes": [f"where is {name}"], "status": "open"},
            created_at=written_at,
            updated_at=written_at,
        )
    )


@pytest.mark.asyncio
async def test_every_probed_memory_gets_its_turn(probe_graph) -> None:
    manager, asked = probe_graph
    names = ["today", "yesterday", "last-week", "last-year"]
    for name, days in zip(names, (0, 1, 8, 400), strict=True):
        await _write_memory(manager, name, age=timedelta(days=days))

    for _ in range(3):
        await replay_memory_probes({}, group_id=_GROUP, max_memories=2)

    assert asked[:4] == names, "new memories first, then the ones behind them"
    assert set(asked[4:]) == {"today", "yesterday"}, "then the ones asked longest ago"


@pytest.mark.asyncio
async def test_a_retired_memory_is_not_asked_and_does_not_hold_the_line(probe_graph) -> None:
    manager, asked = probe_graph
    await _write_memory(manager, "retired", age=timedelta(days=1))
    await _write_memory(manager, "current", age=timedelta(days=2))
    await manager.write_bookkeeping("retired", {"lifecycle_state": "archived"})

    first, second = [
        await replay_memory_probes({}, group_id=_GROUP, max_memories=1) for _ in range(2)
    ]

    assert asked == ["current"]
    assert (first["memories"], first["probes_total"]) == (0, 0), "nobody should find it"
    assert (second["memories"], second["probes_retrievable"]) == (1, 1)


@pytest.mark.asyncio
async def test_a_replay_leaves_the_memory_as_it_was(probe_graph, monkeypatch) -> None:
    """The verdict describes a memory. It is not an edit, and it must not undo one."""
    manager, _asked = probe_graph
    await _write_memory(manager, "old-note", age=timedelta(days=30))
    before = await manager.get("old-note")
    rehearse = probes.rehearse_memory_probes

    async def rehearse_while_someone_edits(**kwargs: Any) -> dict[str, Any]:
        await manager.write_bookkeeping("old-note", {"status": "closed"})
        return await rehearse(**kwargs)

    monkeypatch.setattr(probes, "rehearse_memory_probes", rehearse_while_someone_edits)
    summary = await replay_memory_probes({}, group_id=_GROUP)

    after = await manager.get("old-note")
    assert summary["failures"] == 0
    assert after.metadata["probe_last_replay"]["retrievable"] == 1
    assert after.metadata["status"] == "closed"
    assert after.revision == before.revision
