import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.retrieval.dedup import DuplicatePair
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema


def _load_consolidation_module():
    consolidation_spec = importlib.util.spec_from_file_location(
        "test_jobs_consolidation_module",
        Path(__file__).resolve().parents[1] / "src" / "sibyl" / "jobs" / "consolidation.py",
    )
    assert consolidation_spec is not None
    assert consolidation_spec.loader is not None

    consolidation_module = importlib.util.module_from_spec(consolidation_spec)
    consolidation_spec.loader.exec_module(consolidation_module)
    return consolidation_module


consolidation_module = _load_consolidation_module()


def _pair(
    entity1_id: str,
    entity2_id: str,
    suggested_keep: str,
) -> DuplicatePair:
    return DuplicatePair(
        entity1_id=entity1_id,
        entity2_id=entity2_id,
        similarity=0.97,
        entity1_name=entity1_id,
        entity2_name=entity2_id,
        entity_type="pattern",
        suggested_keep=suggested_keep,
    )


@pytest.mark.asyncio
async def test_consolidate_org_wires_config_and_respects_merge_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sibyl_core.retrieval.dedup as dedup_module

    client = MagicMock()
    entity_manager = MagicMock()
    graph_runtime = SimpleNamespace(client=client, entity_manager=entity_manager)
    config = object()
    deduplicator = MagicMock()
    deduplicator.find_duplicates = AsyncMock(
        return_value=[
            _pair("keep-1", "remove-1", suggested_keep="keep-1"),
            _pair("remove-2", "keep-2", suggested_keep="keep-2"),
            _pair("keep-3", "remove-3", suggested_keep="keep-3"),
        ]
    )
    deduplicator.merge_entities = AsyncMock(side_effect=[True, False])

    get_graph_runtime = AsyncMock(return_value=graph_runtime)
    dedup_config_cls = MagicMock(return_value=config)
    deduplicator_cls = MagicMock(return_value=deduplicator)

    monkeypatch.setattr(consolidation_module, "_get_graph_runtime", get_graph_runtime)
    monkeypatch.setattr(dedup_module, "DedupConfig", dedup_config_cls)
    monkeypatch.setattr(dedup_module, "EntityDeduplicator", deduplicator_cls)

    result = await consolidation_module.consolidate_org(
        {},
        group_id="org-123",
        similarity_threshold=0.91,
        max_merges_per_run=2,
    )

    assert result == {
        "group_id": "org-123",
        "duplicates_found": 3,
        "merges_completed": 1,
        "merges_failed": 1,
        "merges_skipped": 1,
    }
    get_graph_runtime.assert_awaited_once_with("org-123")
    dedup_config_cls.assert_called_once_with(
        similarity_threshold=0.91,
        same_type_only=True,
        min_name_overlap=0.3,
    )
    deduplicator_cls.assert_called_once_with(
        client=client,
        entity_manager=entity_manager,
        config=config,
    )
    deduplicator.find_duplicates.assert_awaited_once_with(
        entity_types=[
            entity_type.value for entity_type in consolidation_module._CONSOLIDATION_ENTITY_TYPES
        ]
    )
    assert deduplicator.merge_entities.await_args_list == [
        call(keep_id="keep-1", remove_id="remove-1", merge_metadata=True),
        call(keep_id="keep-2", remove_id="remove-2", merge_metadata=True),
    ]


@pytest.mark.asyncio
async def test_consolidate_org_returns_zeroes_when_no_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sibyl_core.retrieval.dedup as dedup_module

    deduplicator = MagicMock()
    deduplicator.find_duplicates = AsyncMock(return_value=[])
    deduplicator.merge_entities = AsyncMock()

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=MagicMock(),
            )
        ),
    )
    monkeypatch.setattr(dedup_module, "DedupConfig", MagicMock(return_value=object()))
    monkeypatch.setattr(dedup_module, "EntityDeduplicator", MagicMock(return_value=deduplicator))

    result = await consolidation_module.consolidate_org({}, group_id="org-123")

    assert result == {
        "group_id": "org-123",
        "duplicates_found": 0,
        "merges_completed": 0,
        "merges_failed": 0,
        "merges_skipped": 0,
    }
    deduplicator.find_duplicates.assert_awaited_once_with(
        entity_types=[
            entity_type.value for entity_type in consolidation_module._CONSOLIDATION_ENTITY_TYPES
        ]
    )
    deduplicator.merge_entities.assert_not_awaited()


@pytest.mark.asyncio
async def test_consolidate_org_counts_merge_exceptions_as_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sibyl_core.retrieval.dedup as dedup_module

    deduplicator = MagicMock()
    deduplicator.find_duplicates = AsyncMock(
        return_value=[_pair("keep-1", "remove-1", suggested_keep="keep-1")]
    )
    deduplicator.merge_entities = AsyncMock(side_effect=RuntimeError("boom"))

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=MagicMock(),
            )
        ),
    )
    monkeypatch.setattr(dedup_module, "DedupConfig", MagicMock(return_value=object()))
    monkeypatch.setattr(dedup_module, "EntityDeduplicator", MagicMock(return_value=deduplicator))

    result = await consolidation_module.consolidate_org({}, group_id="org-123")

    assert result == {
        "group_id": "org-123",
        "duplicates_found": 1,
        "merges_completed": 0,
        "merges_failed": 1,
        "merges_skipped": 0,
    }
    deduplicator.find_duplicates.assert_awaited_once_with(
        entity_types=[
            entity_type.value for entity_type in consolidation_module._CONSOLIDATION_ENTITY_TYPES
        ]
    )
    deduplicator.merge_entities.assert_awaited_once_with(
        keep_id="keep-1",
        remove_id="remove-1",
        merge_metadata=True,
    )


@pytest.mark.asyncio
async def test_priority_decay_archives_only_old_unarchived_episodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)

    async def list_by_type(
        entity_type: EntityType,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[Entity]:
        del entity_type, limit, include_archived
        if offset != 0:
            return []
        return [
            Entity(
                id="episode-old",
                entity_type=EntityType.EPISODE,
                name="Old episode",
                created_at=now - timedelta(days=200),
            ),
            Entity(
                id="episode-archived",
                entity_type=EntityType.EPISODE,
                name="Archived episode",
                created_at=now - timedelta(days=220),
                metadata={"status": "archived"},
            ),
            Entity(
                id="episode-fresh",
                entity_type=EntityType.EPISODE,
                name="Fresh episode",
                created_at=now - timedelta(days=20),
            ),
        ]

    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock(side_effect=list_by_type)
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=10,
        entity_types=(EntityType.EPISODE,),
    )

    assert result == {
        "group_id": "org-123",
        "candidates_found": 1,
        "archived": 1,
        "min_age_days": 180,
    }
    assert entity_manager.list_by_type.await_args_list == [
        call(EntityType.EPISODE, limit=200, offset=0, include_archived=False),
    ]
    entity_manager.update.assert_awaited_once()
    assert entity_manager.update.await_args.args[0] == "episode-old"
    assert entity_manager.update.await_args.args[1]["status"] == "archived"
    assert "archived_at" in entity_manager.update.await_args.args[1]


@pytest.mark.asyncio
async def test_priority_decay_defaults_to_derived_memory_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    called_types: list[EntityType] = []

    def entity(entity_id: str, entity_type: EntityType) -> Entity:
        return Entity(
            id=entity_id,
            entity_type=entity_type,
            name=entity_id,
            created_at=now - timedelta(days=240),
            metadata={"importance": 0.10},
        )

    async def list_by_type(
        entity_type: EntityType,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[Entity]:
        del limit, include_archived
        called_types.append(entity_type)
        if offset != 0:
            return []
        if entity_type is EntityType.CLAIM:
            return [entity("claim-derived", EntityType.CLAIM)]
        if entity_type is EntityType.IDEA:
            return [entity("idea-derived", EntityType.IDEA)]
        return []

    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock(side_effect=list_by_type)
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=10,
    )

    assert result["candidates_found"] == 2
    assert result["archived"] == 2
    assert set(consolidation_module._PRIORITY_DECAY_ENTITY_TYPES) <= set(called_types)
    assert EntityType.SOURCE not in called_types
    assert EntityType.DOCUMENT not in called_types
    assert EntityType.SESSION not in called_types
    assert EntityType.TASK not in called_types
    assert EntityType.PROJECT not in called_types
    assert sorted(await_call.args[0] for await_call in entity_manager.update.await_args_list) == [
        "claim-derived",
        "idea-derived",
    ]


@pytest.mark.asyncio
async def test_priority_decay_returns_without_scan_for_zero_or_negative_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock()
    entity_manager.update = AsyncMock()

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=-5,
        entity_types=(EntityType.EPISODE,),
    )

    assert result == {
        "group_id": "org-123",
        "candidates_found": 0,
        "archived": 0,
        "min_age_days": 180,
    }
    entity_manager.list_by_type.assert_not_awaited()
    entity_manager.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_priority_decay_respects_archive_cap_across_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)

    def episode(entity_id: str, age_days: int) -> Entity:
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name=entity_id,
            created_at=now - timedelta(days=age_days),
        )

    entity_manager = AsyncMock()
    first_page = [
        episode("episode-1", 240),
        episode("episode-2", 220),
        *(episode(f"episode-filler-{index}", 181) for index in range(198)),
    ]
    entity_manager.list_by_type = AsyncMock(
        side_effect=[
            first_page,
            [episode("episode-3", 200)],
        ]
    )
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=3,
        entity_types=(EntityType.EPISODE,),
    )

    assert result["candidates_found"] == 3
    assert result["archived"] == 3
    assert entity_manager.list_by_type.await_args_list == [
        call(EntityType.EPISODE, limit=200, offset=0, include_archived=False),
        call(EntityType.EPISODE, limit=200, offset=200, include_archived=False),
    ]
    assert [await_call.args[0] for await_call in entity_manager.update.await_args_list] == [
        "episode-1",
        "episode-2",
        "episode-3",
    ]


@pytest.mark.asyncio
async def test_priority_decay_scores_importance_recency_and_supersession(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)

    def episode(entity_id: str, metadata: dict[str, object]) -> Entity:
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name=entity_id,
            created_at=now - timedelta(days=240),
            updated_at=now - timedelta(days=240),
            metadata=metadata,
        )

    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock(
        side_effect=[
            [
                episode("low-importance", {"importance": 0.15}),
                episode("important", {"importance": 0.98}),
                episode(
                    "recently-used",
                    {
                        "importance": 0.40,
                        "last_recalled_at": (now - timedelta(days=3)).isoformat(),
                        "retrieval_count": 1,
                    },
                ),
                episode("superseded", {"importance": 0.95, "lifecycle_state": "superseded"}),
                episode("pinned", {"importance": 0.05, "retention": "pinned"}),
            ],
            [],
        ]
    )
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=10,
        decay_threshold=0.35,
        recency_half_life_days=180,
        entity_types=(EntityType.EPISODE,),
    )

    assert result["candidates_found"] == 2
    assert result["archived"] == 2
    assert [await_call.args[0] for await_call in entity_manager.update.await_args_list] == [
        "low-importance",
        "superseded",
    ]
    low_updates = entity_manager.update.await_args_list[0].args[1]
    superseded_updates = entity_manager.update.await_args_list[1].args[1]
    assert low_updates["decay_reason"] == "low_priority_decay_score"
    assert superseded_updates["decay_reason"] == "superseded_or_stale"
    assert low_updates["decay_score"] < low_updates["decay_threshold"]
    assert superseded_updates["decay_score"] < superseded_updates["decay_threshold"]


@pytest.mark.asyncio
async def test_priority_decay_protects_cited_twin_before_age_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)

    def episode(entity_id: str, metadata: dict[str, object]) -> Entity:
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name=entity_id,
            created_at=now - timedelta(days=240),
            updated_at=now - timedelta(days=240),
            metadata={"importance": 0.10, **metadata},
        )

    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock(
        side_effect=[
            [
                episode("uncited", {}),
                episode(
                    "cited",
                    {
                        "last_used_at": (now - timedelta(days=1)).isoformat(),
                        "citation_count": 1,
                    },
                ),
                episode(
                    "recalled",
                    {
                        "last_recalled_at": (now - timedelta(days=10)).isoformat(),
                        "retrieval_count": 3,
                    },
                ),
            ],
            [],
        ]
    )
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=10,
        decay_threshold=0.35,
        recency_half_life_days=180,
        entity_types=(EntityType.EPISODE,),
    )

    assert result["candidates_found"] == 1
    assert result["archived"] == 1
    entity_manager.update.assert_awaited_once()
    assert entity_manager.update.await_args.args[0] == "uncited"


def test_priority_decay_scores_citation_above_exposure_above_untouched() -> None:
    now = datetime.now(UTC)

    def episode(entity_id: str, metadata: dict[str, object]) -> Entity:
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name=entity_id,
            created_at=now - timedelta(days=420),
            metadata={"importance": 0.50, **metadata},
        )

    untouched = episode("untouched", {})
    exposed = episode(
        "exposed",
        {
            "last_recalled_at": (now - timedelta(days=2)).isoformat(),
            "retrieval_count": 1,
        },
    )
    cited = episode(
        "cited",
        {
            "citation_count": 1,
            "last_used_at": (now - timedelta(days=2)).isoformat(),
        },
    )
    legacy_only = episode(
        "legacy-only",
        {"last_accessed_at": (now - timedelta(days=2)).isoformat()},
    )
    legacy_capped = episode(
        "legacy-capped",
        {
            "citation_count": 1,
            "last_accessed_at": (now - timedelta(days=2)).isoformat(),
            "last_used_at": (now - timedelta(days=180)).isoformat(),
        },
    )

    untouched_score = consolidation_module._priority_decay_score(
        untouched,
        now=now,
        recency_half_life_days=180,
    )
    exposed_score = consolidation_module._priority_decay_score(
        exposed,
        now=now,
        recency_half_life_days=180,
    )
    cited_score = consolidation_module._priority_decay_score(
        cited,
        now=now,
        recency_half_life_days=180,
    )
    legacy_only_score = consolidation_module._priority_decay_score(
        legacy_only,
        now=now,
        recency_half_life_days=180,
    )
    legacy_capped_score = consolidation_module._priority_decay_score(
        legacy_capped,
        now=now,
        recency_half_life_days=180,
    )

    assert cited_score > exposed_score > legacy_only_score > untouched_score
    assert consolidation_module._entity_last_seen_at(legacy_capped) == now - timedelta(days=180)
    assert exposed_score > legacy_capped_score > untouched_score


def test_entity_importance_reads_only_canonical_quality_scores() -> None:
    canonical = Entity(
        id="canonical",
        entity_type=EntityType.EPISODE,
        name="canonical",
        metadata={"importance": 0.8, "confidence": 0.4},
    )
    confidence_only = canonical.model_copy(
        update={"id": "confidence-only", "metadata": {"confidence": 0.7}}
    )
    legacy_only = canonical.model_copy(
        update={"id": "legacy-only", "metadata": {"reflection_confidence": 0.9}}
    )

    assert consolidation_module._entity_importance(canonical) == 0.8
    assert consolidation_module._entity_importance(confidence_only) == 0.5
    assert consolidation_module._entity_importance(legacy_only) == 0.5


@pytest.mark.asyncio
async def test_priority_decay_orders_candidates_by_usage_before_age_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)

    def episode(
        entity_id: str,
        age_days: int,
        metadata: dict[str, object],
        *,
        aware_created_at: bool = True,
    ) -> Entity:
        created_at = now - timedelta(days=age_days)
        if not aware_created_at:
            created_at = created_at.replace(tzinfo=None)
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name=entity_id,
            created_at=created_at,
            updated_at=now - timedelta(days=age_days),
            metadata={"importance": 0.10, **metadata},
        )

    entity_manager = AsyncMock()
    entity_manager.list_by_type = AsyncMock(
        side_effect=[
            [
                episode(
                    "retrieved-oldest",
                    800,
                    {
                        "last_used_at": (now - timedelta(days=500)).isoformat(),
                        "retrieval_count": 5,
                    },
                ),
                episode("unused-younger", 240, {}),
                episode("unused-older", 420, {}, aware_created_at=False),
            ],
            [],
        ]
    )
    entity_manager.update = AsyncMock(return_value=object())

    monkeypatch.setattr(
        consolidation_module,
        "_get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                entity_manager=entity_manager,
                relationship_manager=AsyncMock(),
            )
        ),
    )

    result = await consolidation_module.priority_decay(
        {},
        group_id="org-123",
        max_archives_per_run=2,
        decay_threshold=0.80,
        recency_half_life_days=180,
        entity_types=(EntityType.EPISODE,),
    )

    assert result["candidates_found"] == 2
    assert result["archived"] == 2
    assert [await_call.args[0] for await_call in entity_manager.update.await_args_list] == [
        "unused-older",
        "unused-younger",
    ]


@pytest.mark.asyncio
async def test_list_organization_ids_uses_runtime_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl.persistence import organization_runtime

    dispatched = AsyncMock(return_value=["org-1", "org-2"])
    monkeypatch.setattr(organization_runtime, "list_org_ids", dispatched)

    result = await consolidation_module._list_organization_ids()

    dispatched.assert_awaited_once_with()
    assert result == ["org-1", "org-2"]


@pytest.mark.asyncio
async def test_priority_decay_all_orgs_covers_every_org_past_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decayed: list[str] = []

    async def priority_decay(ctx: dict[str, object], group_id: str) -> dict[str, object]:
        del ctx
        decayed.append(group_id)
        if group_id == "org-2":
            raise RuntimeError("boom")
        return {"group_id": group_id, "archived": 0}

    monkeypatch.setattr(
        consolidation_module,
        "_list_organization_ids",
        AsyncMock(return_value=["org-1", "org-2", "org-3"]),
    )
    monkeypatch.setattr(consolidation_module, "priority_decay", priority_decay)

    result = await consolidation_module.priority_decay_all_orgs({})

    assert decayed == ["org-1", "org-2", "org-3"]
    assert result == {
        "orgs_processed": 3,
        "orgs_succeeded": 2,
        "orgs_failed": 1,
    }


@pytest.mark.asyncio
async def test_nightly_job_archives_by_decay_and_never_deletes_an_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduled 03:00 job, run on a real graph holding a mergeable pair.

    The two plans share a vector, a type and nearly all of their name, so a
    near-duplicate merge would keep one and delete the other's text.
    """
    import sibyl.jobs.consolidation as scheduled_module
    from sibyl.jobs.worker import WorkerSettings, get_schedule_specs

    [spec] = [spec for spec in get_schedule_specs() if spec.name == "priority_decay_all_orgs"]
    assert (spec.hour, spec.minute) == (3, 0)
    assert spec.function in WorkerSettings.functions

    now = datetime.now(UTC)
    vector = [0.2] * EMBEDDING_DIM
    seeded = [
        Entity(
            id="plan-original",
            entity_type=EntityType.PLAN,
            name="Storage migration plan",
            content="The full plan: every step, owner and rollback.",
            embedding=vector,
            created_at=now - timedelta(days=5),
        ),
        Entity(
            id="plan-changes-only",
            entity_type=EntityType.PLAN,
            name="Storage migration plan changes",
            content="Step three now runs before step two.",
            embedding=vector,
            created_at=now - timedelta(days=1),
        ),
        Entity(
            id="episode-stale",
            entity_type=EntityType.EPISODE,
            name="Forgotten episode",
            content="Nobody has read this in a year.",
            created_at=now - timedelta(days=400),
            updated_at=now - timedelta(days=400),
            metadata={"importance": 0.1},
        ),
    ]

    client = SurrealGraphClient(group_id="org-nightly", url="memory://")
    try:
        await prepare_graph_schema(client)
        entity_manager = EntityManager(client, group_id=client.group_id)
        for entity in seeded:
            await entity_manager.create_direct(entity)
        monkeypatch.setattr(
            scheduled_module,
            "_list_organization_ids",
            AsyncMock(return_value=[client.group_id]),
        )
        monkeypatch.setattr(
            scheduled_module,
            "_get_graph_runtime",
            AsyncMock(return_value=SimpleNamespace(client=client, entity_manager=entity_manager)),
        )

        summary = await spec.function({})

        after = {entity.id: await entity_manager.get(entity.id) for entity in seeded}
    finally:
        await client.close()

    assert summary == {"orgs_processed": 1, "orgs_succeeded": 1, "orgs_failed": 0}
    assert {entity_id: entity.content for entity_id, entity in after.items()} == {
        entity.id: entity.content for entity in seeded
    }
    assert [
        entity_id
        for entity_id, entity in after.items()
        if entity.metadata.get("status") == "archived"
    ] == ["episode-stale"]


def test_passages_are_never_consolidated() -> None:
    """Merging near-duplicate spans would corrupt the substrate that produces them.

    Adjacent spans of one body share vocabulary and breadcrumb, so they are
    precisely what a near-duplicate merge collapses. They are also regenerated
    from their parent, so a merge is undone by the next re-projection, and
    retrieval only lets spans stand in for their parent while it holds indices
    exactly range(total) -- merging one away silently drops readers back to fat
    parents.
    """
    consolidation_module = _load_consolidation_module()

    assert EntityType.PASSAGE not in consolidation_module._CONSOLIDATION_ENTITY_TYPES
    assert EntityType.SESSION not in consolidation_module._CONSOLIDATION_ENTITY_TYPES


def test_passages_do_not_decay_on_their_own_schedule() -> None:
    """A derived span is not earned through usage, so usage decay is the wrong lever.

    Passages live and die with the memory they were cut from.
    """
    consolidation_module = _load_consolidation_module()

    assert EntityType.PASSAGE not in consolidation_module._PRIORITY_DECAY_ENTITY_TYPES


def test_every_other_entity_type_still_consolidates() -> None:
    """The exclusion is two named types, not a creeping allowlist."""
    consolidation_module = _load_consolidation_module()

    covered = set(consolidation_module._CONSOLIDATION_ENTITY_TYPES)
    excluded = set(EntityType) - covered

    assert excluded == {EntityType.SESSION, EntityType.PASSAGE}
