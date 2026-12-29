"""Shared scheduler registration and organization failure isolation."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl.jobs import lifecycle_repair
from sibyl.jobs.worker import WorkerSettings, get_schedule_specs
from sibyl_core.config import settings as core_settings
from sibyl_core.projection.repair import LifecycleRepairResult
from sibyl_core.services.content_raw_embedding_repair import RawEmbeddingRepairResult
from sibyl_core.services.embedding_sweep import (
    LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE,
    SWEEP_CURRENT,
    SWEEP_PROVIDER_FAILING,
    EmbeddingSchemaPendingError,
    EmbeddingSweepResult,
)
from sibyl_core.services.embedding_verdicts import LegacyVerdicts
from sibyl_core.services.lifecycle_probe import ContentWork, PlaneFacts

_NOTHING_CURRENT = ContentWork(planes={}, validation_pending=frozenset())
_CURRENT = PlaneFacts(current=True)

_NO_EMBEDDING_WORK = {
    "embedding_checked": 0,
    "embedding_reembedded": 0,
    "embedding_adopted": 0,
    "embedding_pending": 0,
    "embedding_skipped": 0,
    "embedding_rejected": 0,
    "embedding_failed": 0,
    "embedding_unverified": 0,
    "embedding_deferred": 0,
    "embedding_schema_pending": 0,
}


class _Runtime:
    client = object()


@pytest.fixture(autouse=True)
def quiet_embedding_sweeps(monkeypatch):
    """Keep what has its own tests out of tests about the other repairs."""
    for repair in ("finish_corrections", "reopen_edited_copies"):
        monkeypatch.setattr(
            lifecycle_repair, repair, AsyncMock(return_value=LifecycleRepairResult())
        )
    monkeypatch.setattr(
        lifecycle_repair,
        "document_chunk_sweep_inputs",
        AsyncMock(return_value=({"provider": "fake"}, True, AsyncMock())),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "settle_legacy_verdicts",
        AsyncMock(return_value=LegacyVerdicts(graph={}, document_chunks={})),
    )
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: None)
    monkeypatch.setattr(lifecycle_repair, "record_configured_embedding_models", AsyncMock())
    monkeypatch.setattr(lifecycle_repair, "_content_schema_ready", AsyncMock(return_value=True))
    # Every organization owes work unless a test says otherwise.
    monkeypatch.setattr(
        lifecycle_repair, "probe_content_work", AsyncMock(return_value=_NOTHING_CURRENT)
    )

    @asynccontextmanager
    async def content_session():
        yield object()

    monkeypatch.setattr(lifecycle_repair.content_client, "surreal_content_client", content_session)
    monkeypatch.setattr(
        lifecycle_repair, "read_published_organizations", AsyncMock(return_value=set())
    )
    monkeypatch.setattr(lifecycle_repair, "read_evidence_wait", AsyncMock(return_value={}))
    monkeypatch.setattr(lifecycle_repair, "record_evidence_wait", AsyncMock())
    monkeypatch.setattr(
        lifecycle_repair,
        "sweep_document_chunk_embeddings",
        AsyncMock(return_value=EmbeddingSweepResult(plane="document_chunks", status=SWEEP_CURRENT)),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "sweep_graph_embeddings",
        AsyncMock(return_value=EmbeddingSweepResult(plane="graph", status=SWEEP_CURRENT)),
    )


async def test_scheduled_repair_continues_after_org_failure(monkeypatch):
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["a", "b"]))
    entered = []
    closed = []
    runtime = _Runtime()

    @asynccontextmanager
    async def background(group_id):
        entered.append(group_id)
        if group_id == "a":
            raise ConnectionError("unavailable")
        try:
            yield runtime
        finally:
            closed.append(group_id)

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    repair = AsyncMock(return_value=LifecycleRepairResult(checked=3, recovered=2, pending=1))
    monkeypatch.setattr(lifecycle_repair, "repair_graph_lifecycle", repair)
    raw_repair = AsyncMock(return_value=LifecycleRepairResult(checked=1, recovered=1))
    monkeypatch.setattr(lifecycle_repair, "repair_raw_source_lifecycle", raw_repair)
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_promoted_embeddings",
        AsyncMock(return_value=LifecycleRepairResult()),
    )
    embedding_repair = AsyncMock(
        return_value=RawEmbeddingRepairResult(
            checked=2, recovered=1, failed=1, refused=1, deferred=1
        )
    )
    monkeypatch.setattr(lifecycle_repair, "repair_raw_capture_embeddings", embedding_repair)
    result = await lifecycle_repair.repair_lifecycle_all_orgs({})
    assert result == {
        "organizations": 2,
        "failed_organizations": 1,
        "checked": 9,
        "recovered": 6,
        "pending": 1,
        "failed": 2,
        "refused": 2,
        "deferred": 2,
        **_NO_EMBEDDING_WORK,
    }
    repair.assert_awaited_once_with(runtime)
    # The verdicts settle in organization order ahead of the passes, on the
    # same warm lease; each pass then holds one runtime for its graph repairs
    # and sweeps. An organization whose graph cannot be reached fails once.
    assert entered == ["a", "b", "a", "b"]
    assert closed == ["b", "b"]
    assert raw_repair.await_count == 2
    assert embedding_repair.await_count == 2
    assert {call.args for call in embedding_repair.await_args_list} == {("a",), ("b",)}


def test_repair_uses_shared_local_and_redis_schedule():
    specs = [spec for spec in get_schedule_specs() if spec.name == "repair_lifecycle_all_orgs"]
    assert len(specs) == 1
    assert specs[0].function is lifecycle_repair.repair_lifecycle_all_orgs
    assert specs[0].schedule_label == "* * * * *"
    assert lifecycle_repair.repair_lifecycle_all_orgs in WorkerSettings.functions


async def test_repair_resolves_current_memberships_with_one_auth_context(monkeypatch):
    from types import SimpleNamespace

    context = SimpleNamespace(user_id="owner", organization_id="org", org_role="member")
    resolve = AsyncMock(return_value=context)
    projects = AsyncMock(return_value={"project"})
    teams = AsyncMock(return_value={"team"})
    delegated = AsyncMock(return_value={"delegated"})
    monkeypatch.setattr(lifecycle_repair, "resolve_auth_context", resolve)
    monkeypatch.setattr(lifecycle_repair, "list_accessible_project_graph_ids", projects)
    monkeypatch.setattr(lifecycle_repair, "list_accessible_team_scope_keys", teams)
    monkeypatch.setattr(lifecycle_repair, "list_accessible_delegated_scope_keys", delegated)
    authority = await lifecycle_repair.resolve_source_authority("org", "owner")
    assert authority.projects == {"project"}
    assert authority.teams == {"team"}
    assert authority.delegations == {"delegated"}
    assert authority.scope_keys is None
    resolve.assert_awaited_once_with(claims={"sub": "owner", "org": "org"})
    for reader in (projects, teams, delegated):
        reader.assert_awaited_once_with(context)


async def test_repair_rejects_revoked_org_membership_before_reading_grants(monkeypatch):
    from types import SimpleNamespace

    context = SimpleNamespace(user_id="owner", organization_id="org", org_role=None)
    projects = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "resolve_auth_context", AsyncMock(return_value=context))
    monkeypatch.setattr(lifecycle_repair, "list_accessible_project_graph_ids", projects)
    assert await lifecycle_repair.resolve_source_authority("org", "owner") is None
    projects.assert_not_awaited()


async def test_repair_rejects_deleted_user(monkeypatch):
    from sibyl.persistence.auth_common import UserNotFoundError

    monkeypatch.setattr(
        lifecycle_repair, "resolve_auth_context", AsyncMock(side_effect=UserNotFoundError("gone"))
    )
    assert await lifecycle_repair.resolve_source_authority("org", "owner") is None


def _record(order: list[str], name: str, result=None):
    async def run(*_args, **_kwargs):
        order.append(name)
        return result

    return run


def _quiet_repairs(monkeypatch, order: list[str]) -> None:
    @asynccontextmanager
    async def background(_group_id):
        yield _Runtime()

    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["org"]))
    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    for name in (
        "repair_graph_lifecycle",
        "repair_promoted_embeddings",
        "repair_raw_source_lifecycle",
        "repair_raw_capture_embeddings",
    ):
        monkeypatch.setattr(lifecycle_repair, name, _record(order, name, LifecycleRepairResult()))


async def test_both_verdicts_settle_together_before_either_sweep(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    provider = object()
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: provider)
    embed_chunks = AsyncMock()
    monkeypatch.setattr(
        lifecycle_repair,
        "document_chunk_sweep_inputs",
        AsyncMock(return_value=({"provider": "content"}, True, embed_chunks)),
    )
    settle = AsyncMock(
        side_effect=lambda *_a, **_k: (
            order.append("verdicts") or LegacyVerdicts(graph={}, document_chunks={})
        )
    )
    monkeypatch.setattr(lifecycle_repair, "settle_legacy_verdicts", settle)
    monkeypatch.setattr(
        lifecycle_repair,
        "sweep_graph_embeddings",
        _record(
            order,
            "graph_sweep",
            EmbeddingSweepResult(
                plane="graph", status="partial", checked=5, recovered=3, pending=2, skipped=1
            ),
        ),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "sweep_document_chunk_embeddings",
        _record(
            order,
            "chunk_sweep",
            EmbeddingSweepResult(
                plane="document_chunks",
                status="completed",
                adopted=4,
                warning=LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE,
            ),
        ),
    )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    settle.assert_awaited_once()
    assert settle.await_args.kwargs["graph_client"] is _Runtime.client
    assert settle.await_args.kwargs["graph_provider"] is provider
    assert settle.await_args.kwargs["chunk_stamp"] == {"provider": "content"}
    assert settle.await_args.kwargs["embed_chunks"] is embed_chunks
    assert order.index("verdicts") < order.index("graph_sweep")
    assert order.index("verdicts") < order.index("chunk_sweep")
    assert {key: value for key, value in result.items() if key.startswith("embedding_")} == {
        "embedding_checked": 5,
        "embedding_reembedded": 3,
        "embedding_adopted": 4,
        "embedding_pending": 2,
        "embedding_skipped": 1,
        "embedding_rejected": 0,
        "embedding_failed": 0,
        "embedding_unverified": 1,
        "embedding_deferred": 0,
        "embedding_schema_pending": 0,
    }


@pytest.mark.parametrize("fails", [None, "drafts", "graph"])
async def test_interrupted_corrections_are_finished_before_what_reads_the_rows(monkeypatch, fails):
    """And when that fails, the repairs and sweeps run as always."""
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    graph = EmbeddingSweepResult(plane="graph", status=SWEEP_CURRENT)
    monkeypatch.setattr(
        lifecycle_repair, "sweep_graph_embeddings", _record(order, "graph_sweep", graph)
    )

    async def finish(_organization_id, runtime=None):
        side = "graph" if runtime else "drafts"
        order.append(side)
        if side == fails:
            raise ConnectionError("unavailable")
        return LifecycleRepairResult(checked=3, recovered=2, pending=1)

    monkeypatch.setattr(lifecycle_repair, "finish_corrections", finish)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert order[0] == "drafts"
    assert order.index("graph") < order.index("graph_sweep")
    assert order.index("graph") < order.index("repair_graph_lifecycle")
    assert {"repair_raw_source_lifecycle", "repair_raw_capture_embeddings"} <= set(order)
    assert result["failed_organizations"] == (1 if fails else 0)
    counted = (0, 0, 0) if fails == "graph" else (3, 2, 1)
    assert (result["checked"], result["recovered"], result["pending"]) == counted


async def test_unproven_verdicts_settle_only_after_every_organization_published(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["c", "d"]))
    calls: list[tuple[str, bool]] = []

    async def settle(organization_id, **kwargs):
        calls.append((organization_id, kwargs["allow_unproven"]))
        deferred = organization_id == "c" and not kwargs["allow_unproven"]
        state = {"legacy_deferred": True} if deferred else {"legacy_decision": "reembed"}
        return LegacyVerdicts(graph=state, document_chunks={"legacy_decision": "none"})

    graph_sweep = AsyncMock(return_value=EmbeddingSweepResult(plane="graph", status=SWEEP_CURRENT))
    monkeypatch.setattr(lifecycle_repair, "settle_legacy_verdicts", settle)
    monkeypatch.setattr(lifecycle_repair, "sweep_graph_embeddings", graph_sweep)
    monkeypatch.setattr(
        lifecycle_repair, "read_published_organizations", AsyncMock(return_value={"c", "d"})
    )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    # "c" had nothing of its own; it is weighed again only after "d" spoke.
    assert calls == [("c", False), ("d", False), ("c", True)]
    assert graph_sweep.await_count == 1
    assert result["embedding_deferred"] == 1
    assert result["failed_organizations"] == 0


async def test_unproven_verdicts_wait_when_an_organization_could_not_publish(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["c", "down"]))
    calls: list[tuple[str, bool]] = []

    limits: list[object] = []

    async def settle(organization_id, **kwargs):
        calls.append((organization_id, kwargs["allow_unproven"]))
        limits.append(kwargs["defer_limit_seconds"])
        if organization_id == "down":
            raise ConnectionError("graph namespace unavailable")
        return LegacyVerdicts(graph={"legacy_deferred": True}, document_chunks=None)

    record_wait = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "settle_legacy_verdicts", settle)
    # "c" published in an earlier pass; "down" never has.
    monkeypatch.setattr(
        lifecycle_repair, "read_published_organizations", AsyncMock(return_value={"c"})
    )
    monkeypatch.setattr(lifecycle_repair, "record_evidence_wait", record_wait)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert calls == [("c", False), ("down", False)]
    # The wait is bounded, and whoever holds it up is named for status.
    assert limits == [core_settings.embedding_sweep_evidence_wait_seconds] * 2
    assert record_wait.await_args.kwargs["waiting_on"] == ["down"]
    assert result["embedding_deferred"] == 1


async def test_a_failing_graph_repair_still_reports_the_verdicts(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["c"]))
    monkeypatch.setattr(
        lifecycle_repair, "repair_graph_lifecycle", AsyncMock(side_effect=RuntimeError("boom"))
    )
    monkeypatch.setattr(
        lifecycle_repair, "read_published_organizations", AsyncMock(return_value={"c"})
    )
    calls: list[bool] = []

    async def settle(_organization_id, **kwargs):
        calls.append(kwargs["allow_unproven"])
        deferred = not kwargs["allow_unproven"]
        state = {"legacy_deferred": True} if deferred else {"legacy_decision": "adopt"}
        return LegacyVerdicts(graph=state, document_chunks=None)

    monkeypatch.setattr(lifecycle_repair, "settle_legacy_verdicts", settle)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert calls == [False, True]
    assert result["failed_organizations"] == 1
    assert "repair_promoted_embeddings" in order


async def test_nothing_touches_embedding_evidence_before_the_content_upgrade(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(lifecycle_repair, "_content_schema_ready", AsyncMock(return_value=False))
    settle = AsyncMock()
    graph_sweep = AsyncMock()
    chunk_sweep = AsyncMock()
    record = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "settle_legacy_verdicts", settle)
    monkeypatch.setattr(lifecycle_repair, "sweep_graph_embeddings", graph_sweep)
    monkeypatch.setattr(lifecycle_repair, "sweep_document_chunk_embeddings", chunk_sweep)
    monkeypatch.setattr(lifecycle_repair, "record_configured_embedding_models", record)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    for mock in (settle, graph_sweep, chunk_sweep, record):
        mock.assert_not_awaited()
    assert "repair_raw_capture_embeddings" not in order
    assert "repair_graph_lifecycle" in order
    assert result["embedding_schema_pending"] == 2
    assert result["failed_organizations"] == 0


async def test_a_graph_namespace_before_its_upgrade_waits_without_failing(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    pending = EmbeddingSchemaPendingError("graph namespace has not upgraded")
    monkeypatch.setattr(
        lifecycle_repair,
        "settle_legacy_verdicts",
        AsyncMock(return_value=LegacyVerdicts(graph=pending, document_chunks=pending)),
    )
    graph_sweep = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "sweep_graph_embeddings", graph_sweep)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    graph_sweep.assert_not_awaited()
    assert result["embedding_schema_pending"] == 2
    assert result["failed_organizations"] == 0


@pytest.mark.parametrize(
    ("statuses", "recorded"),
    [
        ([SWEEP_CURRENT, SWEEP_CURRENT], True),
        ([SWEEP_CURRENT, SWEEP_PROVIDER_FAILING], False),
        ([SWEEP_CURRENT, "refused"], False),
        ([], False),
    ],
)
async def test_the_model_record_follows_only_a_healthy_pass(monkeypatch, statuses, recorded):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    results = iter(
        EmbeddingSweepResult(plane=plane, status="partial", failed=3)
        if status == "refused"
        else EmbeddingSweepResult(plane=plane, status=status)
        for plane, status in zip(("graph", "document_chunks"), statuses, strict=False)
    )
    record = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "record_configured_embedding_models", record)
    if not statuses:
        monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        lifecycle_repair, "sweep_graph_embeddings", AsyncMock(side_effect=lambda _r: next(results))
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "sweep_document_chunk_embeddings",
        AsyncMock(side_effect=lambda *_a, **_k: next(results)),
    )

    await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert record.await_count == (1 if recorded else 0)


async def test_an_unsettled_chunk_verdict_skips_only_the_chunk_sweep(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(
        lifecycle_repair,
        "settle_legacy_verdicts",
        AsyncMock(
            return_value=LegacyVerdicts(
                graph={}, document_chunks=ConnectionError("content store unavailable")
            )
        ),
    )
    graph_sweep = AsyncMock(return_value=EmbeddingSweepResult(plane="graph", status=SWEEP_CURRENT))
    chunk_sweep = AsyncMock()
    monkeypatch.setattr(lifecycle_repair, "sweep_graph_embeddings", graph_sweep)
    monkeypatch.setattr(lifecycle_repair, "sweep_document_chunk_embeddings", chunk_sweep)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    graph_sweep.assert_awaited_once()
    chunk_sweep.assert_not_awaited()
    # Raw repair no longer waits on any verdict: the evidence is a photograph.
    assert "repair_raw_capture_embeddings" in order
    assert "repair_promoted_embeddings" in order
    assert result["failed_organizations"] == 1


async def test_an_unsettled_graph_verdict_skips_only_the_graph_sweep(monkeypatch):
    order: list[str] = []
    _quiet_repairs(monkeypatch, order)
    monkeypatch.setattr(
        lifecycle_repair,
        "settle_legacy_verdicts",
        AsyncMock(side_effect=ConnectionError("content store unavailable")),
    )
    graph_sweep = AsyncMock()
    chunk_sweep = AsyncMock(
        return_value=EmbeddingSweepResult(plane="document_chunks", status=SWEEP_CURRENT)
    )
    monkeypatch.setattr(lifecycle_repair, "sweep_graph_embeddings", graph_sweep)
    monkeypatch.setattr(lifecycle_repair, "sweep_document_chunk_embeddings", chunk_sweep)

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    graph_sweep.assert_not_awaited()
    chunk_sweep.assert_not_awaited()
    assert "repair_graph_lifecycle" in order
    assert result["failed_organizations"] == 1

    monkeypatch.setattr(
        lifecycle_repair,
        "settle_legacy_verdicts",
        AsyncMock(return_value=LegacyVerdicts(graph=RuntimeError("graph"), document_chunks={})),
    )
    await lifecycle_repair.repair_lifecycle_all_orgs({})
    graph_sweep.assert_not_awaited()
    chunk_sweep.assert_awaited_once()


async def test_a_failed_graph_sweep_keeps_the_graph_lifecycle_counts(monkeypatch):
    @asynccontextmanager
    async def background(_group_id):
        yield _Runtime()

    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["org"]))
    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_graph_lifecycle",
        AsyncMock(return_value=LifecycleRepairResult(checked=2, recovered=2)),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_promoted_embeddings",
        AsyncMock(return_value=LifecycleRepairResult()),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_raw_source_lifecycle",
        AsyncMock(return_value=LifecycleRepairResult()),
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_raw_capture_embeddings",
        AsyncMock(return_value=LifecycleRepairResult()),
    )
    monkeypatch.setattr(
        lifecycle_repair, "sweep_graph_embeddings", AsyncMock(side_effect=TimeoutError())
    )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert (result["checked"], result["recovered"], result["failed_organizations"]) == (2, 2, 1)


def _graph_stamp() -> dict[str, Any]:
    return {"provider": "fake", "model": "graph", "dimensions": 3, "stamp_version": 2}


class _ProbeClient:
    """A graph client that answers the idle probe and records every round trip."""

    def __init__(self, group_id: str, *, current: bool) -> None:
        self.group_id = group_id
        self.current = current
        self.batches: list[tuple[str, dict[str, Any]]] = []

    async def execute_query_batch(self, query: str, **params: object) -> object:
        self.batches.append((query, dict(params)))
        results: list[object] = []
        for statement in query.split(";")[:-1]:
            if "FROM type::record($state_key)" in statement:
                state = {"complete_metadata": _graph_stamp(), "complete_age_seconds": 5}
                results.append([state] if self.current else [])
            elif "edited_copies_opened" in statement:
                results.append([True])
            else:
                results.append([])
        return results


_REPAIRS = (
    "repair_graph_lifecycle",
    "repair_promoted_embeddings",
    "repair_raw_source_lifecycle",
    "repair_raw_capture_embeddings",
    "settle_legacy_verdicts",
    "sweep_graph_embeddings",
    "sweep_document_chunk_embeddings",
)


async def test_idle_organization_costs_one_graph_query_per_tick_and_no_repair(monkeypatch):
    provider = SimpleNamespace(metadata=SimpleNamespace(to_dict=_graph_stamp))
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(
        lifecycle_repair.memory_embedding, "configured_embedding_provider", lambda: provider
    )
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["idle"]))
    client = _ProbeClient("idle", current=True)

    @asynccontextmanager
    async def background(_group_id):
        yield SimpleNamespace(client=client)

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    content = ContentWork(
        planes={("idle", "document_chunks"): _CURRENT, ("idle", "raw_captures"): _CURRENT},
        validation_pending=frozenset(),
    )
    probe_content = AsyncMock(return_value=content)
    monkeypatch.setattr(lifecycle_repair, "probe_content_work", probe_content)
    forbidden = {
        name: AsyncMock(side_effect=AssertionError(f"{name} ran for an idle organization"))
        for name in _REPAIRS
    }
    for name, mock in forbidden.items():
        monkeypatch.setattr(lifecycle_repair, name, mock)

    first = await lifecycle_repair.repair_lifecycle_all_orgs({})
    second = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert first == second
    assert first["organizations"] == 1
    assert first["failed_organizations"] == 0
    assert first["checked"] == first["recovered"] == first["pending"] == 0
    assert len(client.batches) == 2, "one graph round trip per tick for an idle organization"
    assert probe_content.await_count == 2, "the content side is read once per tick, not per org"
    for mock in forbidden.values():
        mock.assert_not_awaited()


async def test_an_organization_with_pending_work_still_gets_its_full_pass(monkeypatch):
    provider = SimpleNamespace(metadata=SimpleNamespace(to_dict=_graph_stamp))
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["busy"]))
    client = _ProbeClient("busy", current=False)

    @asynccontextmanager
    async def background(_group_id):
        yield SimpleNamespace(client=client)

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    monkeypatch.setattr(
        lifecycle_repair,
        "probe_content_work",
        AsyncMock(
            return_value=ContentWork(
                planes={("busy", "document_chunks"): _CURRENT},
                validation_pending=frozenset(),
            )
        ),
    )
    repair = AsyncMock(return_value=LifecycleRepairResult(checked=2, recovered=2))
    monkeypatch.setattr(lifecycle_repair, "repair_graph_lifecycle", repair)
    for name in ("repair_promoted_embeddings", "repair_raw_source_lifecycle"):
        monkeypatch.setattr(lifecycle_repair, name, AsyncMock(return_value=LifecycleRepairResult()))
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_raw_capture_embeddings",
        AsyncMock(return_value=RawEmbeddingRepairResult()),
    )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    repair.assert_awaited_once()
    assert (result["checked"], result["recovered"]) == (2, 2)


async def test_organizations_with_work_are_repaired_concurrently(monkeypatch):
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["a", "b"]))

    @asynccontextmanager
    async def background(_group_id):
        yield _Runtime()

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    entered: set[str] = set()
    both_inside = asyncio.Event()

    async def raw_lifecycle(organization_id, **_kwargs):
        entered.add(organization_id)
        if len(entered) == 2:
            both_inside.set()
        # A sequential pass never lets the second organization in while the
        # first waits here, so this times out and the organization fails.
        await asyncio.wait_for(both_inside.wait(), timeout=2)
        return LifecycleRepairResult(checked=1, recovered=1)

    monkeypatch.setattr(lifecycle_repair, "repair_raw_source_lifecycle", raw_lifecycle)
    for name in ("repair_graph_lifecycle", "repair_promoted_embeddings"):
        monkeypatch.setattr(lifecycle_repair, name, AsyncMock(return_value=LifecycleRepairResult()))
    monkeypatch.setattr(
        lifecycle_repair,
        "repair_raw_capture_embeddings",
        AsyncMock(return_value=RawEmbeddingRepairResult()),
    )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert entered == {"a", "b"}
    assert result["failed_organizations"] == 0
    assert (result["checked"], result["recovered"]) == (2, 2)


async def test_an_idle_organization_still_reports_the_verdict_its_planes_hold(monkeypatch):
    """A plane adopted without evidence keeps warning on every tick, skipped or not."""
    provider = SimpleNamespace(metadata=SimpleNamespace(to_dict=_graph_stamp))
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(
        lifecycle_repair.memory_embedding, "configured_embedding_provider", lambda: provider
    )
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["idle"]))

    class _WarningProbeClient(_ProbeClient):
        async def execute_query_batch(self, query, **params):
            self.batches.append((query, dict(params)))
            state = {
                "complete_metadata": _graph_stamp(),
                "complete_age_seconds": 5,
                "legacy_decision": "adopt",
                "legacy_warning": LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE,
            }
            return [[state], [], [], [True], []]

    client = _WarningProbeClient("idle", current=True)

    @asynccontextmanager
    async def background(_group_id):
        yield SimpleNamespace(client=client)

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    chunks = PlaneFacts(
        current=True, legacy_decision="adopt", warning=LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE
    )
    monkeypatch.setattr(
        lifecycle_repair,
        "probe_content_work",
        AsyncMock(
            return_value=ContentWork(
                planes={("idle", "document_chunks"): chunks, ("idle", "raw_captures"): _CURRENT},
                validation_pending=frozenset(),
            )
        ),
    )
    for name in _REPAIRS:
        monkeypatch.setattr(
            lifecycle_repair, name, AsyncMock(side_effect=AssertionError(f"{name} ran"))
        )

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert result["embedding_unverified"] == 2
    assert len(client.batches) == 1


async def test_an_organization_holding_a_deferred_capture_gets_its_full_pass(monkeypatch):
    """A raw plane whose last pass set a capture aside is work, however current its sweep."""
    provider = SimpleNamespace(metadata=SimpleNamespace(to_dict=_graph_stamp))
    monkeypatch.setattr(lifecycle_repair, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=["held"]))
    raw_provider = SimpleNamespace(metadata=SimpleNamespace())
    monkeypatch.setattr(
        lifecycle_repair.content_models,
        "configured_raw_memory_embedding_provider",
        lambda: raw_provider,
    )
    monkeypatch.setattr(
        lifecycle_repair.content_models,
        "raw_memory_embedding_metadata",
        lambda _m: {"model": "raw"},
    )
    client = _ProbeClient("held", current=True)

    @asynccontextmanager
    async def background(_group_id):
        yield SimpleNamespace(client=client)

    monkeypatch.setattr(lifecycle_repair, "background_graph_runtime", background)
    # Exactly what probe_content_work reports for a plane whose receipt names a deferral.
    monkeypatch.setattr(
        lifecycle_repair,
        "probe_content_work",
        AsyncMock(
            return_value=ContentWork(
                planes={
                    ("held", "document_chunks"): _CURRENT,
                    ("held", "raw_captures"): PlaneFacts(current=False),
                },
                validation_pending=frozenset(),
            )
        ),
    )
    raw_repair = AsyncMock(return_value=RawEmbeddingRepairResult(checked=1, deferred=1))
    monkeypatch.setattr(lifecycle_repair, "repair_raw_capture_embeddings", raw_repair)
    for name in (
        "repair_graph_lifecycle",
        "repair_promoted_embeddings",
        "repair_raw_source_lifecycle",
    ):
        monkeypatch.setattr(lifecycle_repair, name, AsyncMock(return_value=LifecycleRepairResult()))

    result = await lifecycle_repair.repair_lifecycle_all_orgs({})

    raw_repair.assert_awaited_once_with("held")
    assert (result["checked"], result["deferred"]) == (1, 1)
    assert client.batches == [], "the graph probe is never asked once the content side owes work"
