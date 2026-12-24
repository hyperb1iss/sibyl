"""Write-time probe rehearsal: what the receipt records, and what it cannot hide."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import sibyl_core.tools.add as add_module
from sibyl_core.memory_pipeline import rehearsal
from sibyl_core.memory_pipeline.capture import MemoryCaptureRequest, MemoryCaptureService
from sibyl_core.memory_pipeline.rehearsal import (
    REHEARSAL_STATUS_ABSENT,
    REHEARSAL_STATUS_ERROR,
    REHEARSAL_STATUS_RETRIEVABLE,
    REHEARSAL_STATUS_SKIPPED,
    rehearse_memory_probes,
)
from sibyl_core.memory_pipeline.structure import MemoryStructureError
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph import (
    EntityManager,
    GraphRuntime,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)

_ENTITY = "episode_parent"
_PASSAGE = "passage_child_0"


@dataclass
class _Result:
    id: str


@dataclass
class _Response:
    results: list[_Result]


class _RecordingSearch:
    def __init__(self, *responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> _Response:
        self.calls.append(kwargs)
        ids = self._responses.pop(0) if self._responses else []
        return _Response(results=[_Result(id=value) for value in ids])


class _StoredRow:
    """A graph client that holds one memory, and the questions it was stored with."""

    def __init__(self, questions: list[str]) -> None:
        self.row = {"revision": 1, "attributes": {"memory_probes": questions}}

    async def execute_query(self, _query: str, **_params: Any) -> list[dict[str, Any]]:
        return [self.row]


async def _rehearse(probes: list[str], search: Any, **overrides: Any) -> Any:
    return await rehearse_memory_probes(
        overrides.pop("client", None) or _StoredRow(probes),
        probes=probes,
        organization_id="org-1",
        entity_id=_ENTITY,
        passage_ids=[_PASSAGE],
        principal_id="user-1",
        search_fn=search,
        **overrides,
    )


@pytest.mark.asyncio
async def test_a_probe_that_finds_the_parent_records_its_rank() -> None:
    search = _RecordingSearch(["other_1", _ENTITY])

    receipt = await _rehearse(["why did it break"], search)

    assert receipt["probes"][0]["status"] == REHEARSAL_STATUS_RETRIEVABLE
    assert receipt["probes"][0]["rank"] == 2
    assert receipt["probes"][0]["matched_kind"] == "parent"
    assert receipt["retrievable"] == 1
    assert receipt["total"] == 1


@pytest.mark.asyncio
async def test_a_probe_that_finds_one_of_the_memorys_spans_counts_as_found() -> None:
    """A reader that lands on a span widens to its parent in one lookup."""
    search = _RecordingSearch([_PASSAGE])

    receipt = await _rehearse(["what fixed it"], search)

    assert receipt["probes"][0]["status"] == REHEARSAL_STATUS_RETRIEVABLE
    assert receipt["probes"][0]["matched_kind"] == "passage"
    assert receipt["probes"][0]["matched_id"] == _PASSAGE


@pytest.mark.asyncio
async def test_a_probe_that_finds_nothing_is_recorded_as_absent() -> None:
    """The honest failure. A rehearsal that cannot fail measures nothing."""
    search = _RecordingSearch(["unrelated_1", "unrelated_2"])

    receipt = await _rehearse(["totally unrelated vocabulary"], search)

    assert receipt["probes"][0]["status"] == REHEARSAL_STATUS_ABSENT
    assert receipt["probes"][0]["rank"] is None
    assert receipt["retrievable"] == 0


@pytest.mark.asyncio
async def test_rehearsal_excludes_raw_recall_and_does_not_record_exposure() -> None:
    """Raw recall would match the text just written and pass every probe."""
    search = _RecordingSearch([_ENTITY])

    await _rehearse(["why"], search)

    call = search.calls[0]
    assert call["include_raw_memory"] is False
    assert call["include_documents"] is False
    assert call["record_exposure"] is False
    assert call["organization_id"] == "org-1"
    assert call["principal_id"] == "user-1"


@pytest.mark.asyncio
async def test_a_failing_search_is_recorded_and_never_raised() -> None:
    async def explode(**_kwargs: Any) -> None:
        msg = "retrieval is down"
        raise RuntimeError(msg)

    receipt = await _rehearse(["why"], explode)

    assert receipt["probes"][0]["status"] == REHEARSAL_STATUS_ERROR
    assert receipt["probes"][0]["error_type"] == "RuntimeError"
    assert receipt["retrievable"] == 0


@pytest.mark.asyncio
async def test_an_exhausted_budget_skips_the_rest_and_says_so() -> None:
    search = _RecordingSearch([_ENTITY], [_ENTITY])

    receipt = await _rehearse(["one", "two"], search, budget_seconds=0.0)

    assert receipt["truncated"] is True
    assert [entry["status"] for entry in receipt["probes"]] == [
        REHEARSAL_STATUS_SKIPPED,
        REHEARSAL_STATUS_SKIPPED,
    ]
    assert search.calls == []


@pytest.mark.asyncio
async def test_every_probe_gets_an_entry_in_order() -> None:
    search = _RecordingSearch([_ENTITY], ["nope"], [_PASSAGE])

    receipt = await _rehearse(["a", "b", "c"], search)

    assert [entry["probe"] for entry in receipt["probes"]] == ["a", "b", "c"]
    assert receipt["retrievable"] == 2
    assert receipt["truncated"] is False


@pytest.mark.asyncio
async def test_a_question_the_memory_no_longer_holds_is_not_sent() -> None:
    """Writing a note again can take a question out of it."""
    search = _RecordingSearch([_ENTITY])

    receipt = await _rehearse(["old question"], search, client=_StoredRow(["new question"]))

    assert receipt is None
    assert search.calls == []


# ---------------------------------------------------------------------------
# The synchronous write
# ---------------------------------------------------------------------------


@pytest.fixture
async def written(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """Write a probed memory on a real graph, with only the search replaced.

    ``meanwhile`` runs while the first question is being answered.
    """
    group = f"rehearsed-{uuid4().hex}"
    client = SurrealGraphClient(group_id=group, url="memory://")
    manager = EntityManager(client, group_id=group)
    graph = GraphRuntime(
        client=client,
        entity_manager=manager,
        relationship_manager=RelationshipManager(client, group_id=group),
    )
    monkeypatch.setattr(add_module, "get_graph_runtime", AsyncMock(return_value=graph))
    monkeypatch.setattr(add_module, "_auto_discover_links", AsyncMock(return_value=[]))

    async def write(meanwhile: Any = None) -> Any:
        sent: list[str] = []
        before: list[Any] = []

        async def search(*, query: str, **_kwargs: Any) -> _Response:
            sent.append(query)
            [row] = await manager.list_by_type(EntityType.EPISODE)
            before.append(row)
            if meanwhile and len(sent) == 1:
                await meanwhile(manager, row.id)
            return _Response(results=[_Result(id=row.id)])

        monkeypatch.setattr(rehearsal, "_default_search", search)
        result = await add_module.add(
            "Kiln firing",
            "The kiln fires at cone six.",
            metadata={"organization_id": group, "stage": "draft"},
            probes=["how hot", "how long"],
            sync=True,
            generate_embeddings=False,
            check_conflicts=False,
        )
        assert result.success, result.message
        return SimpleNamespace(result=result, sent=sent, before=before[0], manager=manager)

    try:
        await prepare_graph_schema(client)
        yield write
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_write_keeps_its_receipt_without_counting_as_an_edit(written) -> None:
    write = await written()

    row = await write.manager.get(write.result.id)
    assert write.sent == ["how hot", "how long"]
    assert write.result.probe_rehearsal["retrievable"] == 2
    assert row.metadata["probe_rehearsal"] == write.result.probe_rehearsal
    assert row.revision == write.before.revision


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["deleted", "retired"])
async def test_a_memory_withdrawn_during_its_own_write_is_not_asked_again(written, how) -> None:
    async def withdraw(manager: EntityManager, entity_id: str) -> None:
        if how == "deleted":
            await manager.delete(entity_id)
        else:
            await manager.update(entity_id, {"metadata": {"lifecycle_state": "archived"}})

    write = await written(withdraw)

    assert write.sent == ["how hot"]
    assert write.result.probe_rehearsal is None


@pytest.mark.asyncio
async def test_the_receipt_of_a_write_does_not_undo_an_edit_made_meanwhile(written) -> None:
    async def edit(manager: EntityManager, entity_id: str) -> None:
        await manager.update(
            entity_id, {"content": "It fires at cone ten.", "metadata": {"stage": "final"}}
        )

    write = await written(edit)

    row = await write.manager.get(write.result.id)
    assert (row.content, row.metadata["stage"]) == ("It fires at cone ten.", "final")
    assert "probe_rehearsal" not in row.metadata, "the verdict is about the text before"


# ---------------------------------------------------------------------------
# Capture spine
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_invalid_plan_is_refused_before_the_verbatim_write() -> None:
    """A raw capture left behind by a rejected write turns a retry into a duplicate."""
    raw_writes: list[str] = []

    async def remember_raw(request: MemoryCaptureRequest) -> dict[str, Any]:
        raw_writes.append(request.content)
        return {"id": "raw_1", "source_id": "src"}

    async def create_graph_entity(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"id": "episode_1"}

    service = MemoryCaptureService(
        remember_raw_memory=remember_raw,
        create_graph_entity=create_graph_entity,
    )

    with pytest.raises(MemoryStructureError):
        await service.capture(
            MemoryCaptureRequest(
                title="t",
                content="alpha beta gamma",
                spans=[{"start": 0, "end": 4}, {"start": 9, "end": 16}],
            )
        )

    assert raw_writes == []


def test_spans_address_the_stored_body_not_the_untrimmed_one() -> None:
    request = MemoryCaptureRequest(
        title="t",
        content="  alpha beta  ",
        spans=[{"start": 0, "end": 5}, {"start": 5, "end": 10}],
    )

    assert request.stored_content == "alpha beta"
    assert len(request.structure().spans) == 2
