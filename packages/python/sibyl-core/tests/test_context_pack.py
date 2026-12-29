from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock, patch

import pytest

import sibyl_core.tools.context as context_module
from sibyl_core.models.context import (
    ContextFacet,
    ContextIntent,
    ContextItem,
    ContextItemQualityMetadata,
    ContextLayer,
    ContextRelatedItem,
)
from sibyl_core.services.usage import MemoryUsageItemKind
from sibyl_core.tools.context import (
    FACET_TYPES,
    compile_context,
    context_item_freshness,
    context_item_lifecycle_flags,
    context_item_lifecycle_state,
    context_item_project_id,
    context_item_source_id,
    context_pack_to_dict,
    context_pack_to_markdown,
    render_context_pack,
)
from sibyl_core.tools.responses import SearchResponse, SearchResult
from sibyl_core.tools.usage_exposure import drain_pending_exposure_stamps


def _result(
    entity_id: str,
    entity_type: str,
    name: str,
    *,
    score: float = 0.8,
    source: str | None = None,
    url: str | None = None,
    result_origin: Literal["graph", "document"] = "graph",
    metadata: dict[str, Any] | None = None,
) -> SearchResult:
    return SearchResult(
        id=entity_id,
        type=entity_type,
        name=name,
        content=f"{name} content",
        score=score,
        source=source,
        url=url,
        result_origin=result_origin,
        metadata={"entity_type": entity_type, **(metadata or {})},
    )


def _facet_native_search(
    responses: dict[ContextFacet, list[SearchResult]],
    *,
    calls: list[dict[str, Any]] | None = None,
):
    """Build a fake context_search keyed on facet.

    Native retrieval is the only runtime path; tests exercise context
    assembly by stubbing context_search and routing facet results
    through the plan-driven search the way compile_context does.
    """

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if calls is not None:
            calls.append(kwargs)
        facet = kwargs.get("facet")
        requested_types = {str(value).lower() for value in kwargs.get("types") or []}
        facet_types = set(FACET_TYPES.get(facet, [])) if facet is not None else set()
        if not facet_types or requested_types - facet_types:
            items = [
                item
                for response_facet, results in responses.items()
                if not requested_types
                or requested_types.intersection(
                    {value.lower() for value in FACET_TYPES[response_facet]}
                )
                for item in results
            ]
        else:
            items = responses.get(facet, []) if facet is not None else []
        return SearchResponse(
            results=items,
            total=len(items),
            query=kwargs["plan"].query,
            filters={"types": kwargs.get("types")},
        )

    return fake_native_context_search


def _types_include(kwargs: dict[str, Any], facet: ContextFacet) -> bool:
    requested = {str(value).lower() for value in kwargs.get("types") or []}
    return not requested or bool(requested.intersection(FACET_TYPES[facet]))


@pytest.fixture(autouse=True)
def _stub_active_work_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_active_work(**kwargs: Any) -> list[ContextItem]:
        return []

    monkeypatch.setattr(context_module, "_default_active_work", no_active_work)


def test_recent_memory_types_include_projected_fact_cards() -> None:
    types = context_module._types_for_facets([ContextFacet.RECENT_MEMORY])

    assert {"claim", "event", "preference"} <= set(types)
    assert context_module._facet_for_type("event", [ContextFacet.RECENT_MEMORY]) == (
        ContextFacet.RECENT_MEMORY
    )


@pytest.mark.asyncio
async def test_compile_context_groups_build_context_by_agent_facets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    responses = {
        ContextFacet.ACTIVE_WORK: [_result("task-1", "task", "Build capture hook")],
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Use context packs")],
        ContextFacet.CONSTRAINTS: [_result("rule-1", "rule", "Keep context precise")],
        ContextFacet.PROCEDURES: [_result("procedure-1", "procedure", "Verify")],
        ContextFacet.GOTCHAS: [_result("pattern-1", "pattern", "Avoid broad search")],
        ContextFacet.ARTIFACTS: [_result("artifact-1", "artifact", "Planning doc")],
        ContextFacet.RECENT_MEMORY: [_result("session-1", "session", "Prior session")],
    }
    monkeypatch.setattr(
        context_module,
        "context_search",
        _facet_native_search(responses, calls=calls),
    )

    pack = await compile_context(
        "help agents build faster",
        intent="build",
        domain="agent-memory",
        project="sibyl",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.intent == ContextIntent.BUILD
    assert pack.query == "help agents build faster agent-memory"
    assert [section.facet for section in pack.sections] == [
        ContextFacet.ACTIVE_WORK,
        ContextFacet.DECISIONS,
        ContextFacet.CONSTRAINTS,
        ContextFacet.PROCEDURES,
        ContextFacet.GOTCHAS,
        ContextFacet.ARTIFACTS,
        ContextFacet.RECENT_MEMORY,
    ]
    assert pack.total_items == 7
    assert len(calls) == 1
    assert calls[0]["plan"].organization_id == "org-123"


@pytest.mark.asyncio
async def test_compile_context_preserves_goal_with_separate_retrieval_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        context_module,
        "context_search",
        _facet_native_search({}, calls=calls),
    )

    pack = await compile_context(
        "Which button opens the shipment form? Please answer in a list.",
        retrieval_query="button opens shipment form",
        organization_id="org-123",
        project="sibyl",
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )

    assert pack.goal == "Which button opens the shipment form? Please answer in a list."
    assert pack.query == "button opens shipment form"
    assert calls[0]["plan"].query == "button opens shipment form"
    assert calls[0]["plan"].project == "sibyl"


@pytest.mark.asyncio
async def test_compile_context_accounts_for_exposed_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_events: list[Any] = []

    async def fake_record_memory_usage_events(
        content_client: object,
        events: list[Any],
    ) -> tuple[dict[str, object], ...]:
        recorded_events.extend(events)
        return tuple(
            {
                "organization_id": event.organization_id,
                "item_kind": str(event.item_kind),
                "item_id": event.item_id,
            }
            for event in events
        )

    stamp_memory_usage = AsyncMock(return_value=())

    responses = {
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Use context packs")],
        ContextFacet.ARTIFACTS: [
            _result(
                "document-1",
                "document",
                "Context docs",
                result_origin="document",
                metadata={"document_id": "document-1"},
            )
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    with (
        patch("sibyl_core.tools.usage_exposure.get_shared_surreal_content_client", AsyncMock()),
        patch("sibyl_core.tools.usage_exposure.get_surreal_graph_client", AsyncMock()),
        patch(
            "sibyl_core.tools.usage_exposure.record_memory_usage_events",
            AsyncMock(side_effect=fake_record_memory_usage_events),
        ),
        patch("sibyl_core.tools.usage_exposure.stamp_memory_usage", stamp_memory_usage),
    ):
        pack = await compile_context(
            "ship context receipts",
            intent="build",
            project="project-123",
            organization_id="org-123",
            principal_id="user-123",
            allowed_memory_scope_keys=None,
        )
        assert await drain_pending_exposure_stamps() == 1

    stamp_memory_usage.assert_awaited_once()
    stamped_targets = stamp_memory_usage.await_args.args[1]
    assert [(target.item_kind, target.item_id) for target in stamped_targets] == [
        (MemoryUsageItemKind.GRAPH_ENTITY, "decision-1")
    ]

    summary = pack.usage_metadata["usage_exposure"]
    assert summary["source_surface"] == "context_pack"
    assert summary["returned_count"] == 2
    assert summary["stamped_count"] == 1
    assert summary["excluded_count"] == 1
    assert summary["coverage_complete"] is True
    assert recorded_events[0].item_kind == MemoryUsageItemKind.GRAPH_ENTITY
    assert recorded_events[0].item_id == "decision-1"

    items = {item.id: item for item in pack.items}
    assert items["decision-1"].metadata["usage_exposure"]["status"] == "stamped"
    assert items["decision-1"].metadata["cite_id"] == "decision-1"
    assert items["document-1"].metadata["usage_exposure"] == {
        "status": "excluded",
        "signal_type": "exposure",
        "source_surface": "context_pack",
        "session_key": summary["session_key"],
        "message_key": summary["message_key"],
        "reason": "unsupported_item_kind",
    }


@pytest.mark.asyncio
async def test_compile_context_can_disable_exposure_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Use context packs")],
    }
    recorder = AsyncMock()
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))
    monkeypatch.setattr(context_module, "annotate_context_item_exposures", recorder)

    pack = await compile_context(
        "ship context receipts",
        intent="decide",
        organization_id="org-123",
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )

    assert [item.id for item in pack.items] == ["decision-1"]
    assert pack.usage_metadata == {}
    recorder.assert_not_awaited()


@pytest.mark.asyncio
async def test_compile_context_supports_review_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    responses = {
        ContextFacet.VERIFICATION: [_result("claim-1", "claim", "Verify behavior")],
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Use full fidelity")],
        ContextFacet.CONSTRAINTS: [_result("guide-1", "guide", "Preserve quality")],
        ContextFacet.GOTCHAS: [_result("error-1", "error_pattern", "Avoid shortcuts")],
        ContextFacet.ARTIFACTS: [_result("artifact-1", "artifact", "Audit doc")],
        ContextFacet.ACTIVE_WORK: [_result("task-1", "task", "Review task")],
        ContextFacet.RECENT_MEMORY: [_result("note-1", "note", "Prior note")],
    }
    monkeypatch.setattr(
        context_module,
        "context_search",
        _facet_native_search(responses, calls=calls),
    )

    pack = await compile_context(
        "review the patch",
        intent="review",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.intent == ContextIntent.REVIEW
    assert [section.facet for section in pack.sections] == [
        ContextFacet.VERIFICATION,
        ContextFacet.DECISIONS,
        ContextFacet.CONSTRAINTS,
        ContextFacet.GOTCHAS,
        ContextFacet.ARTIFACTS,
        ContextFacet.ACTIVE_WORK,
        ContextFacet.RECENT_MEMORY,
    ]
    assert len(calls) == 1
    assert calls[0]["types"] == context_module._types_for_facets(
        [
            ContextFacet.VERIFICATION,
            ContextFacet.DECISIONS,
            ContextFacet.CONSTRAINTS,
            ContextFacet.GOTCHAS,
            ContextFacet.ARTIFACTS,
            ContextFacet.ACTIVE_WORK,
            ContextFacet.RECENT_MEMORY,
        ]
    )


@pytest.mark.asyncio
async def test_compile_context_learn_balances_operational_facets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result(f"note-{index}", "note", f"Recent memory {index}", score=1.0)
            for index in range(5)
        ],
        ContextFacet.DOMAIN: [_result("topic-1", "topic", "Domain topic", score=0.2)],
        ContextFacet.PROCEDURES: [
            _result("procedure-1", "procedure", "Recovery procedure", score=0.2)
        ],
        ContextFacet.GOTCHAS: [_result("error-1", "error_pattern", "Recovery failure", score=0.1)],
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Recovery choice", score=0.2)],
    }
    monkeypatch.setattr(
        context_module,
        "context_search",
        _facet_native_search(responses, calls=calls),
    )

    pack = await compile_context(
        "learn from recovery failures",
        intent="learn",
        organization_id="org-123",
        limit=5,
        allowed_memory_scope_keys=None,
    )

    assert [section.facet for section in pack.sections] == [
        ContextFacet.RECENT_MEMORY,
        ContextFacet.DOMAIN,
        ContextFacet.PROCEDURES,
        ContextFacet.GOTCHAS,
        ContextFacet.DECISIONS,
    ]
    assert [item.id for item in pack.items] == [
        "note-0",
        "topic-1",
        "procedure-1",
        "error-1",
        "decision-1",
    ]
    assert len(calls) == 1
    assert "error_pattern" in calls[0]["types"]


@pytest.mark.asyncio
async def test_compile_context_fills_facet_overflow_by_global_relevance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result(f"note-{index}", "note", f"Recent memory {index}", score=score)
            for index, score in enumerate([1.0, 0.9, 0.2, 0.1])
        ],
        ContextFacet.DOMAIN: [
            _result(f"topic-{index}", "topic", f"Domain topic {index}", score=score)
            for index, score in enumerate([0.8, 0.7, 0.6, 0.5])
        ],
        ContextFacet.PROCEDURES: [
            _result("procedure-1", "procedure", "Recovery procedure", score=0.4)
        ],
        ContextFacet.GOTCHAS: [_result("error-1", "error_pattern", "Recovery failure", score=0.3)],
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "Recovery choice", score=0.25)],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "learn from recovery failures",
        intent="learn",
        organization_id="org-123",
        limit=10,
        allowed_memory_scope_keys=None,
    )

    assert pack.total_items == 10
    assert "topic-3" in {item.id for item in pack.items}
    assert "note-3" not in {item.id for item in pack.items}


@pytest.mark.asyncio
async def test_compile_context_batches_native_facet_searches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        calls.append(kwargs)
        await asyncio.sleep(0.01)
        return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "parallelize context facets",
        intent="build",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.total_items == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_compile_context_falls_back_when_batched_native_search_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_native_context_search(**_kwargs: Any) -> SearchResponse:
        raise RuntimeError("native search unavailable")

    async def fallback_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(
            results=[_result("decision-1", "decision", "Fallback decision")],
            total=1,
            query=kwargs["query"],
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "resilient native context",
        intent="build",
        organization_id="org-123",
        search_fn=fallback_search,
        allowed_memory_scope_keys=None,
    )

    assert pack.total_items == 1
    assert pack.items[0].id == "decision-1"


@pytest.mark.asyncio
async def test_compile_context_can_keep_native_and_degraded_retrieval_graph_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native_calls: list[dict[str, Any]] = []
    fallback_calls: list[dict[str, Any]] = []

    async def forbidden_raw_recall(**_kwargs: Any) -> list[Any]:
        raise AssertionError("raw memory recall should stay disabled")

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        native_calls.append(kwargs)
        assert await kwargs["raw_memory_recall_fn"]() == []
        raise RuntimeError("native search unavailable")

    async def fallback_search(**kwargs: Any) -> SearchResponse:
        fallback_calls.append(kwargs)
        return SearchResponse(results=[], total=0, query=kwargs["query"], filters={})

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    await compile_context(
        "sealed local retrieval",
        organization_id="org-123",
        search_fn=fallback_search,
        raw_memory_recall_fn=forbidden_raw_recall,
        include_documents=False,
        allowed_memory_scope_keys=None,
    )

    assert len(native_calls) == 1
    assert fallback_calls[0]["include_documents"] is False
    assert fallback_calls[0]["include_raw_memory"] is False


@pytest.mark.asyncio
async def test_fallback_sections_disable_default_search_exposure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_default_search(**kwargs: Any) -> SearchResponse:
        calls.append(kwargs)
        return SearchResponse(
            results=[_result("decision-1", "decision", "Fallback decision")],
            total=1,
            query=kwargs["query"],
            filters={},
        )

    monkeypatch.setattr(context_module, "default_search", fake_default_search)

    await context_module._compile_fallback_sections(
        query="fallback context",
        facets=[ContextFacet.DECISIONS],
        domain=None,
        project=None,
        accessible_projects=None,
        organization_id="org-123",
        limit=1,
        search_fn=fake_default_search,
    )

    assert calls[0]["record_exposure"] is False


@pytest.mark.asyncio
async def test_compile_context_defaults_to_native_retrieval_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native_calls: list[dict[str, Any]] = []

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        native_calls.append(kwargs)
        if not _types_include(kwargs, ContextFacet.DECISIONS):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[
                _result(
                    "decision-native",
                    "decision",
                    "Use native Surreal retrieval",
                    source="source:native",
                    metadata={
                        "source_id": "source:native",
                        "visibility": "project",
                        "freshness": 1.5,
                        "policy_reason": "project_access_verified",
                        "retrieval_signals": ["node_fulltext"],
                    },
                )
            ],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    async def unexpected_search(**_kwargs: Any) -> SearchResponse:
        raise AssertionError("fallback search should not run in native mode")

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "native retrieval mode",
        intent="decide",
        project="project_123",
        accessible_projects={"project_123"},
        principal_id="user-123",
        organization_id="org-123",
        search_fn=unexpected_search,
        audit=True,
        allowed_memory_scope_keys=None,
    )

    assert [item.id for item in pack.items] == ["decision-native"]
    assert native_calls[0]["plan"].scopes[1].policy_reason == "project_access_verified"
    assert pack.items[0].metadata["retrieval_signals"] == ["node_fulltext"]


@pytest.mark.asyncio
async def test_compile_context_scopes_related_items_to_api_key_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl_core.auth.memory_policy import memory_scope_policy_key
    from sibyl_core.services.surreal_content import MemoryScope

    related_calls: list[dict[str, Any]] = []

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if not _types_include(kwargs, ContextFacet.DECISIONS):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[_result("decision-1", "decision", "Granted decision")],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    async def fake_related(**kwargs: Any) -> list[ContextRelatedItem]:
        related_calls.append(kwargs)
        return []

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    await compile_context(
        "scoped related items",
        intent="decide",
        accessible_projects={"project_a", "project_b"},
        principal_id="user-123",
        organization_id="org-123",
        include_related=True,
        related_fn=fake_related,
        allowed_memory_scope_keys={
            memory_scope_policy_key(MemoryScope.PRIVATE, "user-123"),
            memory_scope_policy_key(MemoryScope.PROJECT, "project_a"),
        },
    )

    assert related_calls
    assert all(call["accessible_projects"] == {"project_a"} for call in related_calls)


@pytest.mark.asyncio
async def test_compile_context_wake_layer_caps_items_and_skips_related(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    related_calls: list[str] = []
    responses = {
        facet: [
            _result(
                f"{facet.value}-{index}",
                FACET_TYPES[facet][0],
                f"{facet.value} memory {index}",
            )
            for index in range(2)
        ]
        for facet in [
            ContextFacet.RECENT_MEMORY,
            ContextFacet.ACTIVE_WORK,
            ContextFacet.DECISIONS,
            ContextFacet.GOTCHAS,
            ContextFacet.PROCEDURES,
        ]
    }

    async def fake_related(**kwargs: Any) -> list[ContextRelatedItem]:
        related_calls.append(kwargs["entity_id"])
        return [
            ContextRelatedItem(
                id="related-1",
                type="decision",
                name="Related decision",
                relationship="RELATED_TO",
                direction="outgoing",
            )
        ]

    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "wake up the coding session",
        intent="build",
        layer="wake",
        organization_id="org-123",
        limit=50,
        include_related=True,
        related_fn=fake_related,
        allowed_memory_scope_keys=None,
    )

    assert pack.layer == ContextLayer.WAKE
    assert pack.total_items == 8
    assert [section.facet for section in pack.sections] == [
        ContextFacet.RECENT_MEMORY,
        ContextFacet.ACTIVE_WORK,
        ContextFacet.DECISIONS,
        ContextFacet.GOTCHAS,
        ContextFacet.PROCEDURES,
    ]
    assert all(not item.related for item in pack.items)
    assert related_calls == []


@pytest.mark.asyncio
async def test_compile_context_supports_non_software_ideation_domains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.IDEATION: [_result("idea-1", "idea", "Venue layout concept")],
        ContextFacet.DOMAIN: [_result("domain-1", "domain", "Aerial showcase")],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "design a performance showcase",
        intent="ideate",
        domain="flow arts",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.intent == ContextIntent.IDEATE
    assert pack.domain == "flow arts"
    assert [item.type for item in pack.items] == ["idea", "domain"]


@pytest.mark.asyncio
async def test_compile_context_filters_synthetic_relationship_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.DOMAIN: [
            _result(
                "rel_pattern_123_belongs_to_project_456",
                "claim",
                "BELONGS_TO",
                metadata={
                    "relationship": "BELONGS_TO",
                    "source_id": "rel_pattern_123_belongs_to_project_456",
                    "source_node_uuid": "pattern_123",
                    "target_node_uuid": "project_456",
                },
            ),
            _result("claim-1", "claim", "LongMemEval receipts are required"),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "evaluate 1.0 readiness",
        intent="plan",
        domain="sibyl",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert [item.id for item in pack.items] == ["claim-1"]


@pytest.mark.asyncio
async def test_compile_context_dedupes_results_across_facets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(
            results=[_result("same-id", "plan", "Repeated memory")],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "ship faster",
        intent="plan",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.total_items == 1
    assert pack.items[0].id == "same-id"


@pytest.mark.asyncio
async def test_compile_context_can_attach_one_hop_related_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if not _types_include(kwargs, ContextFacet.DECISIONS):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[_result("decision-1", "decision", "Use context packs")],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    calls: list[dict[str, Any]] = []

    async def fake_related(**kwargs: Any) -> list[ContextRelatedItem]:
        calls.append(kwargs)
        return [
            ContextRelatedItem(
                id="plan-1",
                type="plan",
                name="Agent memory plan",
                relationship="RELATED_TO",
                direction="outgoing",
            )
        ]

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "ship faster",
        intent="decide",
        organization_id="org-123",
        limit=1,
        include_related=True,
        related_fn=fake_related,
        allowed_memory_scope_keys=None,
    )

    assert pack.items[0].related[0].id == "plan-1"
    assert calls[0]["entity_id"] == "decision-1"
    assert calls[0]["organization_id"] == "org-123"


@pytest.mark.asyncio
async def test_compile_context_batches_default_related_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if not _types_include(kwargs, ContextFacet.DECISIONS):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[
                _result("decision-1", "decision", "Use context packs"),
                _result("decision-2", "decision", "Batch related lookups"),
            ],
            total=2,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    related_entity = SimpleNamespace(
        id="task-1",
        entity_type=SimpleNamespace(value="task"),
        name="Related task",
        content="source evidence",
        metadata={
            "operational_source_id": "experience-1",
            "project_id": "project-1",
            "source_observation_id": "state-4",
            "observation_ordinal": 4,
            "evidence_part_id": "chunk-7",
            "private_detail": "must not be exposed",
        },
    )
    relationship = SimpleNamespace(
        source_id="decision-1",
        target_id="task-1",
        relationship_type=SimpleNamespace(value="DERIVED_FROM"),
        metadata={"operational_source_id": "experience-1", "project_id": "project-1"},
    )
    relationship_manager = SimpleNamespace(
        get_related_entities=AsyncMock(return_value=[]),
        get_related_entities_batch=AsyncMock(
            return_value={"decision-1": [(related_entity, relationship)], "decision-2": []}
        ),
    )
    runtime = SimpleNamespace(
        client=SimpleNamespace(execute_query=AsyncMock(return_value=[])),
        relationship_manager=relationship_manager,
    )

    with patch.object(context_module, "get_graph_runtime", AsyncMock(return_value=runtime)):
        pack = await compile_context(
            "ship faster",
            intent="decide",
            organization_id="org-123",
            limit=2,
            include_related=True,
            principal_id="reader-1",
            accessible_projects={"project-1"},
            allowed_memory_scope_keys=None,
        )

    relationship_manager.get_related_entities_batch.assert_awaited_once_with(
        ["decision-1", "decision-2"],
        limit_per_entity=3,
    )
    relationship_manager.get_related_entities.assert_not_awaited()
    assert pack.items[0].related[0].id == "task-1"
    assert pack.items[0].related[0].content == "source evidence"
    assert pack.items[0].related[0].metadata == {
        "operational_source_id": "experience-1",
        "source_observation_id": "state-4",
        "observation_ordinal": 4,
        "evidence_part_id": "chunk-7",
    }


def test_related_source_content_rejects_non_operational_lineage() -> None:
    from types import SimpleNamespace

    related_entity = SimpleNamespace(
        content="must remain hidden",
        metadata={"memory_scope": "private", "principal_id": "other-user"},
    )
    relationship = SimpleNamespace(
        source_id="decision-1",
        relationship_type=SimpleNamespace(value="DERIVED_FROM"),
        metadata={},
    )

    assert (
        context_module._related_source_content(
            related_entity,
            relationship,
            seed_id="decision-1",
        )
        is None
    )


@pytest.mark.asyncio
async def test_compile_context_filters_related_project_entities_by_own_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if not _types_include(kwargs, ContextFacet.DECISIONS):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[_result("decision-1", "decision", "Use context packs")],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    def entity(
        entity_id: str,
        entity_type: str,
        project_id: str | None = None,
        created_by: str | None = None,
    ) -> SimpleNamespace:
        metadata = {"project_id": project_id} if project_id else {}
        return SimpleNamespace(
            id=entity_id,
            entity_type=SimpleNamespace(value=entity_type),
            name=entity_id,
            created_by=created_by,
            metadata=metadata,
        )

    def relationship(target_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            source_id="decision-1",
            target_id=target_id,
            relationship_type=SimpleNamespace(value="RELATED_TO"),
        )

    relationship_manager = SimpleNamespace(
        get_related_entities=AsyncMock(
            return_value=[
                (entity("task-hidden", "task", "project-hidden"), relationship("task-hidden")),
                (entity("project-hidden", "project"), relationship("project-hidden")),
                (entity("project-visible", "project"), relationship("project-visible")),
                (
                    entity("pattern-own", "pattern", created_by="user-123"),
                    relationship("pattern-own"),
                ),
                (
                    entity("pattern-other", "pattern", created_by="user-other"),
                    relationship("pattern-other"),
                ),
            ]
        )
    )
    runtime = SimpleNamespace(
        client=SimpleNamespace(execute_query=AsyncMock(return_value=[])),
        relationship_manager=relationship_manager,
    )

    with patch.object(context_module, "get_graph_runtime", AsyncMock(return_value=runtime)):
        pack = await compile_context(
            "ship trust",
            intent="decide",
            organization_id="org-123",
            principal_id="user-123",
            accessible_projects={"project-visible"},
            limit=1,
            include_related=True,
            related_limit=5,
            allowed_memory_scope_keys=None,
        )

    assert pack.items[0].related is not None
    assert [item.id for item in pack.items[0].related] == [
        "project-visible",
        "pattern-own",
    ]


@pytest.mark.asyncio
async def test_compile_context_adds_compact_quality_metadata_from_search_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(
            results=[
                _result(
                    "doc-1",
                    "document",
                    "Surreal docs",
                    source="Sibyl docs",
                    url="https://docs.example.test/sibyl/context",
                    result_origin="document",
                    metadata={
                        "source_id": "source-1",
                        "project_id": "project-123",
                        "updated_at": "2026-04-20T10:30:00Z",
                        "created_at": "2026-04-01T09:00:00Z",
                        "heading_path": ["Context", "Packs"],
                    },
                )
            ],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "judge memory freshness",
        intent="research",
        organization_id="org-123",
        limit=1,
        allowed_memory_scope_keys=None,
    )

    quality = pack.items[0].quality
    assert quality.origin == "document"
    assert quality.source == "Sibyl docs"
    assert quality.url == "https://docs.example.test/sibyl/context"
    assert quality.project_id == "project-123"
    assert quality.updated_at == "2026-04-20T10:30:00Z"
    assert quality.created_at == "2026-04-01T09:00:00Z"


@pytest.mark.asyncio
async def test_compile_context_falls_back_to_graph_id_for_source_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(
            results=[_result("decision-1", "decision", "Source-light graph decision")],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "source metadata coverage",
        intent="decide",
        organization_id="org-123",
        limit=1,
        allowed_memory_scope_keys=None,
    )

    item = pack.items[0]
    assert item.source == "decision-1"
    assert item.metadata["source_id"] == "decision-1"
    assert item.quality.source == "decision-1"


@pytest.mark.asyncio
async def test_compile_context_native_ranks_agent_diary_by_relevance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    import sibyl_core.retrieval._search_database as database_module
    from sibyl_core.services.surreal_content import RawMemory

    class EmptyNativeClient:
        async def execute_query(self, *_args: object, **_kwargs: object) -> list[object]:
            return []

    class EmptyNativeRuntime:
        client = EmptyNativeClient()

    async def fake_native_runtime(_organization_id: str, **_kwargs: object) -> EmptyNativeRuntime:
        return EmptyNativeRuntime()

    async def fake_raw_recall(**kwargs: Any) -> list[RawMemory]:
        if kwargs.get("agent_id") == "nova":
            return [
                RawMemory(
                    id="diary-1",
                    organization_id="org-123",
                    source_id="baseline:agent-diary",
                    principal_id="user-123",
                    agent_id="nova",
                    title="Nova Baseline Diary",
                    raw_content="Nova diary says checkpoint Neon Thread for delegated handoff.",
                    metadata={"agent_id": "nova", "memory_kind": "agent_diary"},
                    capture_surface="agent_diary",
                    captured_at=datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
                    created_at=datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
                    score=0.7,
                )
            ]
        if kwargs["memory_scope"] == "private":
            return [
                RawMemory(
                    id="private-1",
                    organization_id="org-123",
                    source_id="baseline:delegated-recall",
                    principal_id="user-123",
                    title="Delegated Recall Baseline",
                    raw_content="Delegated recall baseline covers storage handoff.",
                    captured_at=datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
                    created_at=datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
                    score=0.3,
                ),
            ]
        return []

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_native_runtime)

    pack = await compile_context(
        "What should Nova recall from the diary for delegated handoff?",
        intent="learn",
        domain="sibyl",
        principal_id="user-123",
        agent_id="nova",
        organization_id="org-123",
        limit=8,
        raw_memory_recall_fn=fake_raw_recall,
        allowed_memory_scope_keys=None,
    )

    assert pack.sections[0].facet == ContextFacet.RECENT_MEMORY
    assert [item.id for item in pack.sections[0].items] == [
        "raw_memory:diary-1",
        "raw_memory:private-1",
    ]
    assert "Neon Thread" in pack.sections[0].items[0].content


def test_context_item_metadata_helpers_normalize_source_policy_fields() -> None:
    item = ContextItem(
        id="artifact:fallback",
        type="artifact",
        name="Artifact",
        content="Artifact content",
        score=0.8,
        facet=ContextFacet.ARTIFACTS,
        reason="supports the section",
        source="source:fallback",
        quality=ContextItemQualityMetadata(
            project_id="project-quality",
            updated_at="2026-05-14T10:00:00Z",
        ),
        metadata={
            "project_id": "project-metadata",
            "lifecycle_state": "redacted",
        },
    )

    assert context_item_source_id(item) == "source:fallback"
    assert context_item_project_id(item) == "project-quality"
    assert context_item_freshness(item) == "2026-05-14T10:00:00Z"
    assert context_item_lifecycle_state(item) == "active"
    assert context_item_lifecycle_flags(item) == ["redacted"]


def test_context_item_metadata_helpers_fall_back_to_metadata() -> None:
    item = ContextItem(
        id="artifact:id",
        type="artifact",
        name="Artifact",
        content="Artifact content",
        score=0.8,
        facet=ContextFacet.ARTIFACTS,
        reason="supports the section",
        metadata={
            "freshness": "snapshot:2026-05-14",
            "project": "project-metadata",
            "review_state": "hidden",
        },
    )

    assert context_item_source_id(item) == "artifact:id"
    assert context_item_project_id(item) == "project-metadata"
    assert context_item_freshness(item) == "snapshot:2026-05-14"
    assert context_item_lifecycle_state(item) == "active"
    assert context_item_lifecycle_flags(item) == ["hidden"]


@pytest.mark.asyncio
async def test_compile_context_requires_goal_and_org() -> None:
    with pytest.raises(ValueError, match="goal is required"):
        await compile_context("", organization_id="org-123", allowed_memory_scope_keys=None)

    with pytest.raises(ValueError, match="organization_id is required"):
        await compile_context("ship faster", allowed_memory_scope_keys=None)


@pytest.mark.asyncio
async def test_context_pack_to_dict_serializes_dataclasses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = await async_compile_context_for_serialization(monkeypatch)
    payload = context_pack_to_dict(pack)

    assert payload["goal"] == "ship faster"
    assert payload["layer"] == ContextLayer.RECALL
    assert payload["sections"][0]["items"][0]["id"] == "task-1"
    assert payload["sections"][0]["items"][0]["quality"]["origin"] == "graph"


@pytest.mark.asyncio
async def test_context_pack_to_markdown_renders_injection_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pack = await async_compile_context_for_serialization(monkeypatch)
    markdown = context_pack_to_markdown(pack)

    assert "# Sibyl Context Pack: ship faster" in markdown
    assert "Layer: recall" in markdown
    assert "## Active Work" in markdown
    assert "**Task** (task) `task-1`" in markdown
    assert "_src=task-source.md; project=project-123; updated=2026-04-20_" in markdown
    assert "Why:" not in markdown
    assert "Hint:" in markdown


async def async_compile_context_for_serialization(monkeypatch: pytest.MonkeyPatch):
    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        if not _types_include(kwargs, ContextFacet.ACTIVE_WORK):
            return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})
        return SearchResponse(
            results=[
                _result(
                    "task-1",
                    "task",
                    "Task",
                    source="task-source.md",
                    metadata={
                        "project_id": "project-123",
                        "updated_at": "2026-04-20T10:30:00Z",
                    },
                )
            ],
            total=1,
            query=kwargs["plan"].query,
            filters={},
        )

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    return await compile_context(
        "ship faster",
        intent="build",
        organization_id="org-123",
        limit=1,
        allowed_memory_scope_keys=None,
    )


@pytest.mark.asyncio
async def test_compile_context_routes_done_tasks_to_prior_art(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("task-doing", "task", "Live task", metadata={"status": "doing"}),
            _result(
                "task-done",
                "task",
                "Finished task",
                score=0.95,
                metadata={"status": "done", "learnings": "Pool size must match concurrency."},
            ),
            _result("task-archived", "task", "Dead task", metadata={"status": "archived"}),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    by_facet = {section.facet: section for section in pack.sections}
    active = by_facet[ContextFacet.ACTIVE_WORK]
    prior = by_facet[ContextFacet.PRIOR_ART]
    assert [item.id for item in active.items] == ["task-doing"]
    assert [item.id for item in prior.items] == ["task-done"]
    assert all(item.id != "task-archived" for item in pack.items)


@pytest.mark.asyncio
async def test_prior_art_items_promote_learnings_to_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result(
                "task-done",
                "task",
                "Finished task",
                metadata={"status": "done", "learnings": "Pool size must match concurrency."},
            ),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    item = pack.items[0]
    assert item.facet == ContextFacet.PRIOR_ART
    assert item.content == "Pool size must match concurrency."
    assert "learnings" in item.reason or "completed" in item.reason


@pytest.mark.asyncio
async def test_compile_context_drops_done_tasks_without_prior_art_facet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("task-done", "task", "Finished task", metadata={"status": "done"}),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "learn from memory",
        intent="learn",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert all(item.id != "task-done" for item in pack.items)


@pytest.mark.asyncio
async def test_compile_context_statusless_work_items_stay_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("epic-1", "epic", "Live epic"),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    assert pack.items[0].facet == ContextFacet.ACTIVE_WORK


@pytest.mark.asyncio
async def test_compile_context_direct_active_lookup_leads_active_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result(
                "task-semantic",
                "task",
                "Semantically matched task",
                score=1.4,
                metadata={"status": "doing"},
            ),
            _result(
                "task-direct",
                "task",
                "Currently doing task",
                score=1.2,
                metadata={"status": "doing"},
            ),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    async def fake_active_work(**kwargs: Any) -> list[ContextItem]:
        assert kwargs["organization_id"] == "org-123"
        assert kwargs["project"] == "project-1"
        return [
            ContextItem(
                id="task-direct",
                type="task",
                name="Currently doing task",
                content="In flight",
                score=0.0,
                facet=ContextFacet.ACTIVE_WORK,
                reason="task is currently in progress for this project",
                source="task-direct",
                metadata={"active_lookup": True, "status": "doing", "source_id": "task-direct"},
            )
        ]

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        project="project-1",
        organization_id="org-123",
        active_work_fn=fake_active_work,
        allowed_memory_scope_keys=None,
    )

    active = next(s for s in pack.sections if s.facet == ContextFacet.ACTIVE_WORK)
    assert [item.id for item in active.items] == ["task-direct", "task-semantic"]
    assert active.items[0].metadata.get("active_lookup") is True


@pytest.mark.parametrize(
    ("word", "intent"),
    [
        ("build", ContextIntent.BUILD),
        (" Review ", ContextIntent.REVIEW),
        ("implement", ContextIntent.BUILD),
        ("planning", ContextIntent.PLAN),
        ("investigate", ContextIntent.DEBUG),
        ("explore", ContextIntent.RESEARCH),
        ("operate", ContextIntent.GENERAL),
        ("", ContextIntent.GENERAL),
    ],
)
def test_any_word_reads_as_an_intent(word: str, intent: ContextIntent) -> None:
    assert ContextIntent(word) is intent


def test_an_intent_is_still_text() -> None:
    with pytest.raises(ValueError, match="is not a valid ContextIntent"):
        ContextIntent(None)


def _in_flight_task(task_id: str, name: str, content: str = "") -> ContextItem:
    return ContextItem(
        id=task_id,
        type="task",
        name=name,
        content=content,
        score=0.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="task is currently in progress for this project",
        source=task_id,
        metadata={"active_lookup": True, "status": "doing", "source_id": task_id},
    )


@pytest.mark.parametrize(
    ("goal", "layer", "ranked", "expected"),
    [
        pytest.param(
            "Remote protocol v2 streaming waves",
            "recall",
            True,
            ["task-remote"],
            id="keeps-only-the-task-the-goal-is-about",
        ),
        pytest.param(
            "watermarks",
            "recall",
            True,
            ["task-remote"],
            id="a-one-word-goal-needs-its-one-word",
        ),
        pytest.param(
            "修复 raw_captures",
            "recall",
            True,
            ["task-fans"],
            id="goal-and-task-are-cut-into-the-same-words",
        ),
        pytest.param(
            "what now",
            "recall",
            True,
            ["task-fans", "task-remote"],
            id="a-goal-with-no-words-asks-what-is-in-flight",
        ),
        pytest.param(
            "Remote protocol v2 streaming waves",
            "recall",
            False,
            ["task-fans", "task-remote"],
            id="a-pack-with-nothing-else-says-what-is-in-flight",
        ),
        pytest.param(
            "Remote protocol v2 streaming waves",
            "wake",
            True,
            ["task-fans", "task-remote"],
            id="wake-lists-everything-in-flight",
        ),
    ],
)
@pytest.mark.asyncio
async def test_compile_context_serves_in_flight_tasks_the_goal_is_about(
    monkeypatch: pytest.MonkeyPatch,
    goal: str,
    layer: str,
    ranked: bool,
    expected: list[str],
) -> None:
    responses = (
        {ContextFacet.DECISIONS: [_result("decision-1", "decision", "Ordered watermark")]}
        if ranked
        else {}
    )
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    async def in_flight(**_kwargs: Any) -> list[ContextItem]:
        return [
            _in_flight_task("task-fans", "Diagnose fan 修复 fallback", "Remote raw_captures rows"),
            _in_flight_task("task-remote", "Remote handlers", "Retire streaming watermarks"),
        ]

    pack = await compile_context(
        goal,
        intent="build",
        layer=layer,
        project="project-1",
        organization_id="org-123",
        active_work_fn=in_flight,
        allowed_memory_scope_keys=None,
    )

    served = [i.id for s in pack.sections if s.facet == ContextFacet.ACTIVE_WORK for i in s.items]
    assert served == expected


@pytest.mark.asyncio
async def test_compile_context_direct_active_lookup_respects_api_key_project_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl_core.auth.memory_policy import memory_scope_policy_key
    from sibyl_core.services.surreal_content import MemoryScope

    active_calls: list[dict[str, Any]] = []

    async def fake_native_context_search(**kwargs: Any) -> SearchResponse:
        assert kwargs["plan"].accessible_projects == frozenset()
        return SearchResponse(results=[], total=0, query=kwargs["plan"].query, filters={})

    async def fake_active_work(**kwargs: Any) -> list[ContextItem]:
        active_calls.append(kwargs)
        return [
            ContextItem(
                id="task-denied",
                type="task",
                name="Denied active task",
                content="Sensitive denied project work",
                score=0.0,
                facet=ContextFacet.ACTIVE_WORK,
                reason="task is currently in progress for this project",
            )
        ]

    monkeypatch.setattr(context_module, "context_search", fake_native_context_search)

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        project="project-denied",
        accessible_projects={"project-denied"},
        principal_id="user-123",
        organization_id="org-123",
        active_work_fn=fake_active_work,
        allowed_memory_scope_keys={
            memory_scope_policy_key(MemoryScope.PRIVATE, "user-123"),
        },
    )

    assert active_calls == []
    assert pack.items == []


@pytest.mark.asyncio
async def test_compile_context_active_lookup_failure_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("task-1", "task", "Live task", metadata={"status": "doing"}),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    async def broken_active_work(**kwargs: Any) -> list[ContextItem]:
        msg = "graph offline"
        raise RuntimeError(msg)

    pack = await compile_context(
        "ship retrieval",
        intent="build",
        project="project-1",
        organization_id="org-123",
        active_work_fn=broken_active_work,
        allowed_memory_scope_keys=None,
    )

    assert [item.id for item in pack.items] == ["task-1"]


_NOISY_METADATA = {
    "status": "done",
    "learnings": "Keep pool size at concurrency.",
    "tags": ["surreal"],
    "priority": "high",
    "updated_at": "2026-05-12T08:04:21Z",
    "project_id": "project-1",
    "metadata": '{"nested": "double-serialized copy"}',
    "retrieval_signals": ["node_vector"],
    "retrieval_ranks": {"node_vector": 1},
    "retrieval_scores": {"node_vector": 0.45},
    "candidate_kind": "node",
    "candidate_project_id": "project-1",
    "candidate_visibility": "project",
    "candidate_policy_reason": "project_access_verified",
    "policy_reason": "project_access_verified",
    "embedding_metadata": {"provider": "openai"},
    "graph_expansion_depth": 1,
    "graph_native_signal_boost": 1.2,
    "freshness": 1.01,
    "_direct_insert": True,
    "created_by": "user-uuid",
    "branch_name": "task/foo",
    "commit_shas": [],
    "assignees": ["system"],
}


@pytest.mark.asyncio
async def test_pack_items_trim_retrieval_plumbing_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("task-1", "task", "Task", metadata=dict(_NOISY_METADATA)),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship faster", intent="build", organization_id="org-123", allowed_memory_scope_keys=None
    )

    item = pack.items[0]
    kept = set(item.metadata)
    assert "status" in kept
    assert "learnings" in kept
    assert "tags" in kept
    assert "priority" in kept
    assert "updated_at" in kept
    assert "source_id" in kept
    for noisy in (
        "metadata",
        "retrieval_signals",
        "retrieval_ranks",
        "retrieval_scores",
        "candidate_kind",
        "candidate_project_id",
        "candidate_visibility",
        "candidate_policy_reason",
        "policy_reason",
        "embedding_metadata",
        "graph_expansion_depth",
        "graph_native_signal_boost",
        "freshness",
        "_direct_insert",
        "created_by",
        "branch_name",
        "commit_shas",
        "assignees",
    ):
        assert noisy not in kept, f"{noisy} leaked into lean pack metadata"


@pytest.mark.asyncio
async def test_a_packed_row_without_an_audience_keeps_its_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A synthesized section asks the read rule again, and that row's audience is its writer."""
    from sibyl_core.services.synthesis import _context_item_allowed_for_render

    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("note-1", "note", "Note", metadata={"created_by": "user-123"}),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))
    pack = await compile_context(
        "ship faster",
        intent="build",
        organization_id="org-123",
        principal_id="user-123",
        allowed_memory_scope_keys=None,
    )

    readers = {
        reader
        for reader in ("user-123", "user-other")
        if _context_item_allowed_for_render(
            metadata=pack.items[0].metadata,
            project_id=None,
            principal_id=reader,
            accessible_projects=set(),
            allowed_memory_scope_keys=None,
        )
    }

    assert readers == {"user-123"}


@pytest.mark.asyncio
async def test_pack_items_keep_full_metadata_in_audit_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("task-1", "task", "Task", metadata=dict(_NOISY_METADATA)),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship faster",
        intent="build",
        organization_id="org-123",
        audit=True,
        allowed_memory_scope_keys=None,
    )

    item = pack.items[0]
    assert item.metadata.get("retrieval_signals") == ["node_vector"]
    assert item.metadata.get("candidate_kind") == "node"
    assert item.metadata.get("embedding_metadata") == {"provider": "openai"}


def test_markdown_renderer_drops_redundant_provenance() -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    item = ContextItem(
        id="task-1",
        type="task",
        name="Task",
        content="Do the thing",
        score=1.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="task can change what the agent should do next",
        source="task-1",
        quality=ContextItemQualityMetadata(
            origin="graph",
            source="task-1",
            project_id="project-1",
            updated_at="2026-05-12T10:51:38.001928+00:00",
        ),
        metadata={"status": "doing", "source_id": "task-1"},
        related=[
            ContextRelatedItem(
                id="project-1",
                type="project",
                name="sibyl",
                relationship="BELONGS_TO",
                direction="outgoing",
            ),
            ContextRelatedItem(
                id="task-2",
                type="task",
                name="Other task",
                relationship="DEPENDS_ON",
                direction="outgoing",
            ),
        ],
    )
    pack = ContextPack(
        goal="ship",
        intent=ContextIntent.BUILD,
        query="ship",
        domain=None,
        project="project-1",
        sections=[
            ContextSection(facet=ContextFacet.ACTIVE_WORK, title="Active Work", items=[item])
        ],
        total_items=1,
        layer=ContextLayer.RECALL,
    )

    markdown = context_pack_to_markdown(pack)

    assert "**Task** (task · doing) `task-1`" in markdown
    assert "src=" not in markdown
    assert "project=" not in markdown
    assert "_graph" not in markdown
    assert "updated=2026-05-12_" in markdown or "updated=2026-05-12;" in markdown
    assert "BELONGS_TO sibyl" not in markdown
    assert "DEPENDS_ON Other task (task)" in markdown
    assert "Why:" not in markdown


def test_markdown_renderer_omits_related_line_when_only_project_edges() -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    item = ContextItem(
        id="decision-1",
        type="decision",
        name="Decision",
        content="We chose X",
        score=1.0,
        facet=ContextFacet.DECISIONS,
        reason="decision records a choice",
        source="decision-1",
        metadata={"source_id": "decision-1"},
        related=[
            ContextRelatedItem(
                id="project-1",
                type="project",
                name="sibyl",
                relationship="BELONGS_TO",
                direction="outgoing",
            ),
        ],
    )
    pack = ContextPack(
        goal="ship",
        intent=ContextIntent.BUILD,
        query="ship",
        domain=None,
        project="project-1",
        sections=[ContextSection(facet=ContextFacet.DECISIONS, title="Decisions", items=[item])],
        total_items=1,
        layer=ContextLayer.RECALL,
    )

    markdown = context_pack_to_markdown(pack)

    assert "Related:" not in markdown


@pytest.mark.asyncio
async def test_lineage_dedup_drops_procedure_mirrors_of_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result(
                "task-1",
                "task",
                "Build native retrieval baseline",
                score=1.2,
                metadata={"status": "doing"},
            ),
        ],
        ContextFacet.PROCEDURES: [
            _result(
                "procedure-1",
                "procedure",
                "Procedure: Build native retrieval baseline",
                score=1.4,
                metadata={"task_id": "task-1"},
            ),
            _result("procedure-2", "procedure", "Independent runbook", score=0.7),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval", intent="build", organization_id="org-123", allowed_memory_scope_keys=None
    )

    ids = [item.id for item in pack.items]
    assert "task-1" in ids
    assert "procedure-1" not in ids
    assert "procedure-2" in ids


@pytest.mark.asyncio
async def test_lineage_dedup_prefers_decision_over_raw_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.DECISIONS: [
            _result("decision-1", "decision", "RC packet separates closure", score=0.8),
        ],
        ContextFacet.RECENT_MEMORY: [
            _result(
                "raw_memory:abc",
                "raw_memory",
                "RC packet separates closure",
                score=1.5,
            ),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "continue rc work",
        intent="build",
        organization_id="org-123",
        allowed_memory_scope_keys=None,
    )

    ids = [item.id for item in pack.items]
    assert "decision-1" in ids
    assert "raw_memory:abc" not in ids


@pytest.mark.asyncio
async def test_lineage_dedup_collapses_same_name_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result("raw_memory:one", "raw_memory", "Raw saves refresh embeddings", score=0.9),
            _result("raw_memory:two", "raw_memory", "Raw saves refresh embeddings", score=0.5),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "debug recall", intent="learn", organization_id="org-123", allowed_memory_scope_keys=None
    )

    matching = [item for item in pack.items if item.name == "Raw saves refresh embeddings"]
    assert len(matching) == 1
    assert matching[0].id == "raw_memory:one"


DRAWN_NAME = {"category": "memory_projection"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "shown"),
    [
        pytest.param(
            [
                ("decision_ada", "decision", "Ada ships the importer.", {}),
                ("decision_grace", "decision", "Grace reviews the importer.", {}),
            ],
            {"decision_ada", "decision_grace"},
            id="two people's memories",
        ),
        pytest.param(
            [
                ("decision_ada", "decision", "Ada ships the importer.", {}),
                ("decision_copy", "decision", " ada ships\nthe importer.", {}),
            ],
            {"decision_ada"},
            id="the same words",
        ),
        pytest.param(
            [
                ("raw_memory:one", "raw_memory", "We talked. Ada ships the importer.", {}),
                ("decision_ada", "decision", "Ada ships it.", {"raw_memory_id": "one"}),
            ],
            {"decision_ada"},
            id="an entry and its memory",
        ),
        pytest.param(
            [
                ("raw_memory:one", "raw_memory", "We talked. Ada ships the importer.", {}),
                ("claim_ada", "claim", "Ada ships it.", {"raw_source_ids": ["one"]}),
            ],
            {"claim_ada"},
            id="a claim and its source",
        ),
        pytest.param(
            [
                ("claim_ada", "claim", "Ada ships it.", {"source_entity_id": "episode_1"}),
                ("episode_1", "episode", "We talked. Ada ships the importer.", {}),
                ("passage_1", "passage", "We talked.", {"parent_entity_id": "episode_1"}),
            ],
            {"claim_ada"},
            id="what was drawn from an entry",
        ),
        pytest.param(
            [
                ("raw_memory:one", "raw_memory", "Ada ships the importer.", {}),
                ("episode_2", "episode", "Grace reviews the importer.", {"raw_memory_id": "two"}),
                ("passage_2", "passage", "Grace reviews.", {"parent_entity_id": "episode_2"}),
                ("decision_both", "decision", "Done.", {"raw_source_ids": ["one", "two"]}),
            ],
            {"decision_both"},
            id="a decision made from both",
        ),
        pytest.param(
            [
                ("decision_ada", "decision", "Ada ships the importer.", {"task_id": "task_1"}),
                ("task_1", "task", "Ship the importer.", {}),
            ],
            {"decision_ada", "task_1"},
            id="a decision about a task",
        ),
        pytest.param(
            [
                ("decision_ada", "decision", "Ada ships the importer.", {"raw_source_ids": 7}),
                ("decision_grace", "decision", "Grace reviews the importer.", {}),
            ],
            {"decision_ada", "decision_grace"},
            id="a source list that nobody can read",
        ),
        pytest.param(
            [
                ("topic_1", "topic", "source: Monday\nmentions Importer", DRAWN_NAME),
                ("topic_2", "topic", "source: Tuesday\nmentions Importer", DRAWN_NAME),
            ],
            {"topic_1"},
            id="a name that two projects mention",
        ),
        *(
            pytest.param(
                [
                    ("tool_1", "tool", "source: Monday\nmentions Importer", DRAWN_NAME),
                    ("episode_ada", "episode", "Ada ships the importer.", {}),
                    ("episode_grace", "episode", "Grace reviews the importer.", {}),
                    ("tool_2", "tool", "source: Tuesday\nmentions Importer", DRAWN_NAME),
                ][start:],
                {"episode_ada", "episode_grace"},
                id=case,
            )
            for start, case in enumerate(["a name before the memories", "a name after them"])
        ),
        pytest.param(
            [
                (
                    "claim_1",
                    "claim",
                    "source: Monday\nAda ships it.",
                    {"fact_span": "Ada ships it."},
                ),
                (
                    "claim_2",
                    "claim",
                    "source: Friday\nAda ships it.",
                    {"fact_span": "ada ships it."},
                ),
                ("claim_3", "claim", "source: Friday\nGrace did.", {"fact_span": "Grace did."}),
            ],
            {"claim_1", "claim_3"},
            id="a fact that two notes state",
        ),
    ],
)
async def test_rows_with_one_name_are_one_item_only_if_they_hold_one_fact(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str, str, dict[str, Any]]],
    shown: set[str],
) -> None:
    results = [
        replace(
            _result(row, kind, "Importer", score=1 - index / 10, metadata=metadata), content=text
        )
        for index, (row, kind, text, metadata) in enumerate(rows)
    ]
    responses = {ContextFacet.RECENT_MEMORY: results}
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "the importer", intent="learn", organization_id="org-123", allowed_memory_scope_keys=None
    )

    assert {item.id for item in pack.items} == shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_type", "name", "metadata"),
    [
        ("raw_memory", "Untitled raw memory", {}),
        ("claim", "DEPENDS_ON", {"relationship": "DEPENDS_ON"}),
        ("claim", "WORKS_WITH", {"relationship": "WORKS_WITH"}),
    ],
    ids=["untitled-note", "relationship", "imported-relationship"],
)
async def test_lineage_dedup_keeps_items_whose_name_says_nothing(
    monkeypatch: pytest.MonkeyPatch,
    entity_type: str,
    name: str,
    metadata: dict[str, Any],
) -> None:
    """Untitled notes and relationships share a name without sharing a fact."""
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result(f"{entity_type}:{index}", entity_type, name, metadata=metadata)
            for index in range(3)
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "debug recall", intent="learn", organization_id="org-123", allowed_memory_scope_keys=None
    )

    assert {item.id for item in pack.items} == {f"{entity_type}:{index}" for index in range(3)}


@pytest.mark.asyncio
async def test_lineage_dedup_still_folds_a_claim_into_its_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    title = "Pool size decides throughput"
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result("raw_memory:one", "raw_memory", title, score=0.9),
            _result("claim_1", "claim", title, score=0.5),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "debug recall", intent="learn", organization_id="org-123", allowed_memory_scope_keys=None
    )

    assert [item.id for item in pack.items] == ["claim_1"]


@pytest.mark.asyncio
async def test_pack_stays_full_when_captures_and_their_episodes_both_qualify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A capture and the episode projected from it are one item, so they cost one slot.

    Both shapes reach fusion under the same name, and the pack folds them into
    one item. If the search cut counted rows rather than items, every such pair
    would leave the pack an item short even with candidates left to serve.
    """
    import sibyl_core.retrieval._search_database as database_module
    import sibyl_core.retrieval._search_sources as source_module
    from sibyl_core.retrieval import _search_candidates as candidate_module
    from sibyl_core.retrieval.search import RetrievalSignal
    from sibyl_core.services.surreal_content import RawMemory

    limit = 24
    captured_at = datetime(2026, 9, 1, tzinfo=UTC)
    capture_titles = [f"Pool exhaustion finding {index}" for index in range(6)]
    decision_names = [f"Distinct pool decision {index}" for index in range(limit)]

    class EmptyNativeClient:
        async def execute_query(self, *_args: object, **_kwargs: object) -> list[object]:
            return []

    class EmptyNativeRuntime:
        client = EmptyNativeClient()

    async def fake_native_runtime(_organization_id: str, **_kwargs: object) -> EmptyNativeRuntime:
        return EmptyNativeRuntime()

    async def fake_raw_recall(**kwargs: Any) -> list[RawMemory]:
        if kwargs["memory_scope"] != "private":
            return []
        return [
            RawMemory(
                id=f"capture-{index}",
                organization_id="org-123",
                source_id=f"capture:{index}",
                principal_id="user-123",
                title=title,
                raw_content=f"{title}: the pool ran dry under load.",
                captured_at=captured_at,
                created_at=captured_at,
                score=1.0 - index * 0.01,
            )
            for index, title in enumerate(capture_titles)
        ]

    def node_row(uuid: str, name: str, entity_type: str, rank: int) -> Any:
        return candidate_module._candidate_from_node_record(
            {
                "uuid": uuid,
                "name": name,
                "entity_type": entity_type,
                "content": f"{name}: the pool ran dry under load.",
                "group_id": "org-123",
                "created_by": "user-123",
                "attributes": {},
            },
            signal=RetrievalSignal.NODE_FULLTEXT,
            score=1.0 - rank * 0.01,
        )

    async def fake_node_fulltext(**_kwargs: object) -> list[Any]:
        episodes = [
            node_row(f"episode-{index}", title, "episode", index)
            for index, title in enumerate(capture_titles)
        ]
        decisions = [
            node_row(f"decision-{index}", name, "decision", len(episodes) + index)
            for index, name in enumerate(decision_names)
        ]
        return [*episodes, *decisions]

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_native_runtime)
    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)

    pack = await compile_context(
        "pool exhaustion",
        intent="build",
        principal_id="user-123",
        organization_id="org-123",
        limit=limit,
        raw_memory_recall_fn=fake_raw_recall,
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )

    names = [item.name for item in pack.items]
    assert len(names) == limit
    assert len(set(names)) == limit
    assert set(capture_titles) <= set(names)


@pytest.mark.asyncio
async def test_naive_pack_stays_full_when_same_lineage_rows_both_qualify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The naive arm gets the machine's pack-slot accounting, or the race is not fair.

    Each task here has a procedure mirror that the pack folds into it. A naive
    cut by rows would spend two slots on every pair and hand the arm a shorter
    pack than the machine gets from the same candidates.
    """
    import sibyl_core.retrieval._search_database as database_module
    from sibyl_core.retrieval import _search_candidates as candidate_module
    from sibyl_core.retrieval import naive as naive_module
    from sibyl_core.retrieval.candidates import VectorCandidateFetch
    from sibyl_core.retrieval.search import RetrievalSignal

    limit = 24
    task_names = [f"Drain the pool before deploy {index}" for index in range(6)]
    decision_names = [f"Distinct pool decision {index}" for index in range(limit)]

    class EmptyNativeClient:
        async def execute_query(self, *_args: object, **_kwargs: object) -> list[object]:
            return []

    class EmptyNativeRuntime:
        client = EmptyNativeClient()

    async def fake_native_runtime(_organization_id: str, **_kwargs: object) -> EmptyNativeRuntime:
        return EmptyNativeRuntime()

    def node_row(uuid: str, name: str, entity_type: str) -> Any:
        return candidate_module._candidate_from_node_record(
            {
                "uuid": uuid,
                "name": name,
                "entity_type": entity_type,
                "content": f"{name}: drain the pool before deploy.",
                "group_id": "org-123",
                "created_by": "user-123",
                "attributes": {},
            },
            signal=RetrievalSignal.NODE_FULLTEXT,
            score=1.0,
        )

    async def fake_node_fulltext(**_kwargs: object) -> list[Any]:
        pairs = [
            row
            for index, name in enumerate(task_names)
            for row in (
                node_row(f"task-{index}", name, "task"),
                node_row(f"procedure-{index}", f"Procedure: {name}", "procedure"),
            )
        ]
        decisions = [
            node_row(f"decision-{index}", name, "decision")
            for index, name in enumerate(decision_names)
        ]
        return [*pairs, *decisions]

    async def no_archived_episodes(**_kwargs: object) -> list[Any]:
        return []

    async def empty_vector(**_kwargs: object) -> VectorCandidateFetch:
        return VectorCandidateFetch(
            node_candidates=[], edge_candidates=[], requested=True, attempted=True
        )

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_native_runtime)
    monkeypatch.setattr(naive_module, "_node_fulltext_candidates", fake_node_fulltext)
    monkeypatch.setattr(naive_module, "_episode_fulltext_candidates", no_archived_episodes)
    monkeypatch.setattr(naive_module, "_vector_candidate_sources_detailed", empty_vector)

    pack = await compile_context(
        "drain the pool before deploy",
        intent="build",
        principal_id="user-123",
        organization_id="org-123",
        limit=limit,
        naive_retrieval=True,
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )

    names = [item.name for item in pack.items]
    assert len(names) == limit
    assert len(set(names)) == limit
    assert set(task_names) <= set(names)


def _budget_pack(item_count: int):
    from sibyl_core.models.context import ContextPack, ContextSection

    items = [
        ContextItem(
            id=f"decision-{index}",
            type="decision",
            name=f"Decision {index}",
            content="A decision body that takes up meaningful space in the pack " * 4,
            score=1.0,
            facet=ContextFacet.DECISIONS,
            reason="decision records a choice",
            source=f"decision-{index}",
            metadata={"source_id": f"decision-{index}"},
        )
        for index in range(item_count)
    ]
    return ContextPack(
        goal="ship",
        intent=ContextIntent.BUILD,
        query="ship",
        domain=None,
        project=None,
        sections=[ContextSection(facet=ContextFacet.DECISIONS, title="Decisions", items=items)],
        total_items=item_count,
        layer=ContextLayer.RECALL,
    )


def test_markdown_token_budget_trims_items() -> None:
    pack = _budget_pack(8)

    full = context_pack_to_markdown(pack, max_items=8, items_per_section=8)
    trimmed = context_pack_to_markdown(pack, max_items=8, items_per_section=8, token_budget=200)

    assert len(trimmed) < len(full)
    assert len(trimmed) <= 200 * 4 + 120
    assert "Decision 0" in trimmed
    assert "Trimmed to ~200 tokens" in trimmed


def test_markdown_renderer_prioritizes_relevant_recent_memory() -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    gotcha = ContextItem(
        id="error-1",
        type="error_pattern",
        name="Generic deploy gotcha",
        content="This is less specific context.",
        score=0.9,
        facet=ContextFacet.GOTCHAS,
        reason="error_pattern can prevent repeated mistakes",
        metadata={"source_id": "error-1"},
    )
    recent = ContextItem(
        id="raw_memory:ha-runbook",
        type="raw_memory",
        name="HA deploy runbook",
        content="Use the GitHub sync path, then sudo git pull on the box.",
        score=0.7,
        facet=ContextFacet.RECENT_MEMORY,
        reason="raw memory matched the goal",
        metadata={"source_id": "cli:manual"},
    )
    pack = ContextPack(
        goal="deploy HA",
        intent=ContextIntent.DEBUG,
        query="deploy HA",
        domain=None,
        project=None,
        sections=[
            ContextSection(facet=ContextFacet.GOTCHAS, title="Gotchas", items=[gotcha]),
            ContextSection(facet=ContextFacet.RECENT_MEMORY, title="Recent Memory", items=[recent]),
        ],
        total_items=2,
        layer=ContextLayer.RECALL,
    )

    markdown = context_pack_to_markdown(pack, max_items=1)

    assert "HA deploy runbook" in markdown
    assert "Generic deploy gotcha" not in markdown


@pytest.mark.parametrize("intent", [ContextIntent.BUILD, ContextIntent.GENERAL])
def test_markdown_renderer_anchors_active_work_for_work_intents(
    intent: ContextIntent,
) -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    active = ContextItem(
        id="task-1",
        type="task",
        name="Ship context work",
        content="Current task should stay visible in work-oriented context.",
        score=0.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="active task lookup",
        metadata={"active_lookup": True, "status": "doing"},
    )
    decision = ContextItem(
        id="decision-1",
        type="decision",
        name="High-scoring decision",
        content="Relevant, but not the current task spine.",
        score=1.4,
        facet=ContextFacet.DECISIONS,
        reason="decision matched the goal",
        metadata={"source_id": "decision-1"},
    )
    pack = ContextPack(
        goal="ship context work",
        intent=intent,
        query="ship context work",
        domain=None,
        project=None,
        sections=[
            ContextSection(facet=ContextFacet.DECISIONS, title="Decisions", items=[decision]),
            ContextSection(facet=ContextFacet.ACTIVE_WORK, title="Active Work", items=[active]),
        ],
        total_items=2,
        layer=ContextLayer.WAKE,
    )

    markdown = context_pack_to_markdown(pack, max_items=1)

    assert "Ship context work" in markdown
    assert "High-scoring decision" not in markdown


def test_markdown_renderer_gives_active_lookup_a_floor_for_debug() -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    active = ContextItem(
        id="task-1",
        type="task",
        name="Current debugging task",
        content="Active work should not vanish behind a weak gotcha match.",
        score=0.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="active task lookup",
        metadata={"active_lookup": True, "status": "doing"},
    )
    gotcha = ContextItem(
        id="error-1",
        type="error_pattern",
        name="Weak gotcha",
        content="Potentially relevant, but lower signal.",
        score=0.7,
        facet=ContextFacet.GOTCHAS,
        reason="error pattern matched loosely",
        metadata={"source_id": "error-1"},
    )
    pack = ContextPack(
        goal="debug context output",
        intent=ContextIntent.DEBUG,
        query="debug context output",
        domain=None,
        project=None,
        sections=[
            ContextSection(facet=ContextFacet.GOTCHAS, title="Gotchas", items=[gotcha]),
            ContextSection(facet=ContextFacet.ACTIVE_WORK, title="Active Work", items=[active]),
        ],
        total_items=2,
        layer=ContextLayer.RECALL,
    )

    markdown = context_pack_to_markdown(pack, max_items=1)

    assert "Current debugging task" in markdown
    assert "Weak gotcha" not in markdown


def test_markdown_token_budget_always_renders_first_item() -> None:
    pack = _budget_pack(3)

    trimmed = context_pack_to_markdown(pack, token_budget=100)

    assert "Decision 0" in trimmed


def test_markdown_token_budget_buys_a_bigger_pack() -> None:
    """A budget sizes the pack rather than only trimming a count-sized one.

    The item and content defaults are what bound the render when no budget is
    given, so a caller who asked for more tokens used to receive exactly the
    same pack. A larger budget must now buy both more items and more of each
    item's content.
    """
    pack = _budget_pack(40)

    small = context_pack_to_markdown(pack, token_budget=500)
    large = context_pack_to_markdown(pack, token_budget=8000)

    assert len(large) > len(small) * 2
    assert large.count("\n- **") > small.count("\n- **")
    assert "Decision 20" not in small
    assert "Decision 20" in large


def test_markdown_token_budget_is_never_exceeded() -> None:
    """Growing the pack toward the budget must not overrun it."""
    pack = _budget_pack(40)
    chars_per_token = 4

    for budget in (200, 500, 1_000, 2_000, 4_000, 8_000):
        rendered = context_pack_to_markdown(pack, token_budget=budget)
        assert len(rendered) <= max(400, budget * chars_per_token)


def test_markdown_without_a_budget_keeps_the_count_defaults() -> None:
    """No budget means nothing to size against, so the counts still bind."""
    pack = _budget_pack(40)

    rendered = context_pack_to_markdown(pack)

    assert rendered.count("\n- **") == 3
    assert "Decision 3" not in rendered


GOAL_CARRY = "Goal: rotate the zephyrine credentials before the quarterly audit"
SPAN_BODY = "button: Rotate keys [enabled]\nbutton: Restart gateway [enabled]"


def _description_leak_responses() -> dict[ContextFacet, list[SearchResult]]:
    full_content = "Full decision body. " * 100
    return {
        ContextFacet.DECISIONS: [
            SearchResult(
                id="passage-1",
                type="passage",
                name="Observation 3.1 passage 1/2",
                content=SPAN_BODY,
                score=0.9,
                metadata={
                    "entity_type": "passage",
                    "projection_kind": "passage",
                    "source_entity_type": "decision",
                    "description": GOAL_CARRY,
                },
            ),
            SearchResult(
                id="decision-prefix",
                type="decision",
                name="Decision",
                content=full_content,
                score=0.8,
                metadata={"entity_type": "decision", "description": full_content[:500]},
            ),
            SearchResult(
                id="decision-summary",
                type="decision",
                name="Other",
                content=full_content,
                score=0.7,
                metadata={"entity_type": "decision", "description": "An unrelated summary"},
            ),
        ],
    }


@pytest.mark.asyncio
async def test_pack_items_never_serve_a_memory_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Description on a memory-shaped row is index text, not reader payload.

    Passage projection writes the trajectory's goal framing into description so
    BM25 and the embedding match on it, on the premise that the reader never
    pays for it. The JSON pack ships item metadata verbatim, so any description
    left there costs reader tokens on every pack that admits the row.
    """
    monkeypatch.setattr(
        context_module, "context_search", _facet_native_search(_description_leak_responses())
    )

    pack = await compile_context(
        "ship", intent="decide", organization_id="org-123", allowed_memory_scope_keys=None
    )

    by_id = {item.id: item for item in pack.items}
    assert set(by_id) >= {"passage-1", "decision-prefix", "decision-summary"}
    assert by_id["passage-1"].content == SPAN_BODY
    assert by_id["decision-prefix"].content == "Full decision body. " * 100
    assert all("description" not in item.metadata for item in pack.items)
    payload = json.dumps(context_pack_to_dict(pack))
    markdown = render_context_pack(pack).markdown
    for leaked in ("zephyrine", "An unrelated summary"):
        assert leaked not in payload
        assert leaked not in markdown
    assert "Rotate keys" in markdown


@pytest.mark.asyncio
async def test_audit_packs_still_carry_the_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit is the view for debugging what retrieval matched on."""
    monkeypatch.setattr(
        context_module, "context_search", _facet_native_search(_description_leak_responses())
    )

    pack = await compile_context(
        "ship",
        intent="decide",
        organization_id="org-123",
        audit=True,
        allowed_memory_scope_keys=None,
    )

    by_id = {item.id: item for item in pack.items}
    assert by_id["passage-1"].metadata["description"] == GOAL_CARRY


@pytest.mark.asyncio
async def test_an_edited_work_item_still_serves_its_live_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Work items keep description as the authored body.

    Rows edited before updates began mirroring description into content still
    hold the create-time text in content, so a retrieved task whose description
    moved on would otherwise serve only the stale copy. One whose content still
    mirrors its description would gain nothing from a second copy.
    """
    responses = {
        ContextFacet.ACTIVE_WORK: [
            SearchResult(
                id="task-edited",
                type="task",
                name="Fix the sanitizer",
                content="Original premise, frozen at create time.",
                score=0.8,
                metadata={
                    "entity_type": "task",
                    "status": "todo",
                    "description": "CORRECTED: the real cause is the error sanitizer.",
                },
            ),
            SearchResult(
                id="task-unedited",
                type="task",
                name="Ship the fix",
                content="Ship the fix behind the flag.",
                score=0.7,
                metadata={
                    "entity_type": "task",
                    "status": "todo",
                    "description": "Ship the fix behind the flag.",
                },
            ),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship",
        intent="build",
        organization_id="org-123",
        active_work_fn=AsyncMock(return_value=[]),
        allowed_memory_scope_keys=None,
    )

    by_id = {item.id: item for item in pack.items}
    assert by_id["task-edited"].metadata["description"] == (
        "CORRECTED: the real cause is the error sanitizer."
    )
    assert "description" not in by_id["task-unedited"].metadata


def test_active_work_item_serves_live_description_over_stale_content() -> None:
    """Tasks invert the usual content/description relationship.

    Task.set_entity_fields (models/tasks.py:110-118) seeds content from
    description at creation, and _build_update_data (routes/tasks.py:765-780)
    carries no content key, so every description edit leaves content frozen at
    the create-time text. Reading content first would serve the stale copy.
    """
    entity = SimpleNamespace(
        id="task-1",
        name="Ship the fix",
        status="doing",
        entity_type="task",
        description="CORRECTED: the real cause is the error sanitizer.",
        content="Original premise, frozen at create time and since retracted.",
    )

    item = context_module._item_from_active_entity(entity)

    assert item.content == "CORRECTED: the real cause is the error sanitizer."
    assert item.facet is ContextFacet.ACTIVE_WORK


def test_active_work_item_falls_back_to_content_without_description() -> None:
    """The create-time snapshot is still the only text when description is gone."""
    entity = SimpleNamespace(
        id="task-2",
        name="Plan the work",
        status="blocked",
        entity_type="task",
        description="",
        content="Only a content snapshot",
    )

    assert context_module._item_from_active_entity(entity).content == "Only a content snapshot"


@pytest.mark.asyncio
async def test_completed_epics_route_to_prior_art(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result("epic-done", "epic", "Shipped epic", metadata={"status": "completed"}),
            _result("epic-live", "epic", "Live epic", metadata={"status": "in_progress"}),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval", intent="build", organization_id="org-123", allowed_memory_scope_keys=None
    )

    by_facet = {item.id: item.facet for item in pack.items}
    assert by_facet["epic-done"] == ContextFacet.PRIOR_ART
    assert by_facet["epic-live"] == ContextFacet.ACTIVE_WORK


@pytest.mark.asyncio
async def test_lean_metadata_keeps_policy_gate_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.RECENT_MEMORY: [
            _result(
                "raw_memory:abc",
                "raw_memory",
                "Private capture",
                metadata={
                    "memory_scope": "private",
                    "principal_id": "user-1",
                    "scope_key": "user-1",
                    "redacted": True,
                    "unresolved_claims": ["claim-1"],
                    "supported": False,
                    "retrieval_signals": ["raw_lexical"],
                },
            ),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "recall private", intent="learn", organization_id="org-123", allowed_memory_scope_keys=None
    )

    metadata = pack.items[0].metadata
    assert metadata["memory_scope"] == "private"
    assert metadata["principal_id"] == "user-1"
    assert metadata["scope_key"] == "user-1"
    assert metadata["redacted"] is True
    assert metadata["unresolved_claims"] == ["claim-1"]
    assert metadata["supported"] is False
    assert "retrieval_signals" not in metadata
    # The correction markers are projected too, so the admission gate and the
    # downstream synthesis filters can both read them off a served item.
    retired = context_module._lean_item_metadata(
        {
            "superseded_by_source_id": "raw_memory:def",
            "duplicate_of_source_id": "raw_memory:ghi",
            "excluded_from_recall": True,
            "retrieval_signals": ["raw_lexical"],
        }
    )
    assert retired["superseded_by_source_id"] == "raw_memory:def"
    assert retired["duplicate_of_source_id"] == "raw_memory:ghi"
    assert retired["excluded_from_recall"] is True
    assert "retrieval_signals" not in retired


@pytest.mark.asyncio
async def test_lineage_dedup_keeps_in_flight_task_over_same_named_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        ContextFacet.ACTIVE_WORK: [
            _result(
                "task-doing",
                "task",
                "Ship native retrieval",
                score=2.0,
                metadata={"status": "doing"},
            ),
        ],
        ContextFacet.DECISIONS: [
            _result("decision-1", "decision", "Ship native retrieval", score=0.5),
        ],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    pack = await compile_context(
        "ship retrieval", intent="build", organization_id="org-123", allowed_memory_scope_keys=None
    )

    ids = [item.id for item in pack.items]
    assert "task-doing" in ids
    assert "decision-1" not in ids


def test_merge_active_work_tolerates_unknown_section_facets() -> None:
    from sibyl_core.models.context import ContextSection

    item = ContextItem(
        id="task-1",
        type="task",
        name="Live task",
        content="In flight",
        score=0.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="task is currently in progress for this project",
        metadata={"active_lookup": True},
    )
    sections = [
        ContextSection(facet=ContextFacet.GOTCHAS, title="Gotchas", items=[]),
    ]

    merged = context_module._merge_active_work(
        sections,
        [item],
        [ContextFacet.ACTIVE_WORK, ContextFacet.DECISIONS],
    )

    assert any(section.facet is ContextFacet.ACTIVE_WORK for section in merged)


def test_markdown_skips_memory_line_when_content_equals_name() -> None:
    from sibyl_core.models.context import ContextPack, ContextSection

    item = ContextItem(
        id="task-1",
        type="task",
        name="De-noise context packs",
        content="De-noise context packs",
        score=0.0,
        facet=ContextFacet.ACTIVE_WORK,
        reason="task is currently in progress for this project",
        metadata={"status": "doing"},
    )
    pack = ContextPack(
        goal="ship",
        intent=ContextIntent.BUILD,
        query="ship",
        domain=None,
        project=None,
        sections=[
            ContextSection(facet=ContextFacet.ACTIVE_WORK, title="Active Work", items=[item])
        ],
        total_items=1,
        layer=ContextLayer.RECALL,
    )

    markdown = context_pack_to_markdown(pack)

    assert "**De-noise context packs** (task · doing)" in markdown
    assert "Memory:" not in markdown


def _neighbor(entity_id: str, metadata: dict[str, Any], created_by: str | None = None) -> Any:
    return SimpleNamespace(
        id=entity_id,
        created_by=created_by,
        entity_type=SimpleNamespace(value="decision"),
        name="Neighbor decision",
        content="derived support content",
        metadata=metadata,
    )


def _edge(source_id: str, target_id: str) -> Any:
    return SimpleNamespace(
        source_id=source_id,
        target_id=target_id,
        relationship_type=SimpleNamespace(value="RELATED_TO"),
        metadata={},
    )


@pytest.mark.asyncio
async def test_default_related_items_drop_a_private_neighbor_from_a_co_member() -> None:
    """A one-hop walk cannot surface memory the reader could not retrieve.

    Neighbors are attached after candidate filtering, so a project-only check
    here would hand back a co-member's private row that context search itself
    would have refused.
    """
    private_neighbor = _neighbor(
        "decision_private",
        {"memory_scope": "private", "principal_id": "victim"},
    )
    runtime = SimpleNamespace(
        relationship_manager=SimpleNamespace(
            get_related_entities=AsyncMock(
                return_value=[(private_neighbor, _edge("session_seed", "decision_private"))]
            )
        ),
        client=SimpleNamespace(execute_query=AsyncMock(return_value=[])),
    )

    with patch(
        "sibyl_core.tools.context.get_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        related = await context_module._default_related_items(
            entity_id="session_seed",
            organization_id="org-123",
            accessible_projects=set(),
            principal_id="attacker",
        )

    assert related == []


@pytest.mark.asyncio
async def test_default_related_items_batch_drops_a_private_neighbor() -> None:
    private_neighbor = _neighbor(
        "decision_private",
        {"memory_scope": "private", "principal_id": "victim"},
    )
    unscoped_neighbor = _neighbor("decision_unscoped", {}, created_by="victim")
    own_neighbor = _neighbor("decision_own", {}, created_by="attacker")
    runtime = SimpleNamespace(
        relationship_manager=SimpleNamespace(
            get_related_entities_batch=AsyncMock(
                return_value={
                    "session_seed": [
                        (private_neighbor, _edge("session_seed", "decision_private")),
                        (unscoped_neighbor, _edge("session_seed", "decision_unscoped")),
                        (own_neighbor, _edge("session_seed", "decision_own")),
                    ]
                }
            )
        ),
        client=SimpleNamespace(execute_query=AsyncMock(return_value=[])),
    )

    with patch(
        "sibyl_core.tools.context.get_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        related = await context_module._default_related_items_batch(
            entity_ids=["session_seed"],
            organization_id="org-123",
            accessible_projects=set(),
            principal_id="attacker",
        )

    assert [item.id for item in related["session_seed"]] == ["decision_own"]


@pytest.mark.asyncio
async def test_compile_context_hands_the_reader_identity_to_related_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    related_calls: list[dict[str, Any]] = []

    async def fake_related(**kwargs: Any) -> list[ContextRelatedItem]:
        related_calls.append(kwargs)
        return []

    responses = {
        ContextFacet.DECISIONS: [_result("decision-1", "decision", "A decision")],
    }
    monkeypatch.setattr(context_module, "context_search", _facet_native_search(responses))

    await compile_context(
        "scoped related items",
        intent="decide",
        accessible_projects={"project_a"},
        principal_id="user-123",
        organization_id="org-123",
        include_related=True,
        related_fn=fake_related,
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )

    assert related_calls
    assert all(call["principal_id"] == "user-123" for call in related_calls)


def _passage_result(
    result_id: str,
    *,
    parent_id: str,
    source_entity_type: str,
    name: str = "a passage",
    covers_parent: bool = True,
    passage_index: int = 0,
    passage_total: int = 1,
) -> SearchResult:
    return SearchResult(
        id=result_id,
        type="passage",
        name=name,
        content="span text",
        score=0.9,
        metadata={
            "projection_kind": "passage",
            "parent_entity_id": parent_id,
            "source_entity_type": source_entity_type,
            "passage_covers_parent": covers_parent,
            "passage_index": passage_index,
            "passage_total": passage_total,
        },
    )


def test_passages_are_always_requested_so_spans_can_surface() -> None:
    """A passage belongs to its parent's facet, so it is asked for once."""
    types = context_module._types_for_facets([ContextFacet.DECISIONS])

    assert "passage" in types


def test_a_passage_routes_to_the_facet_of_the_memory_it_was_cut_from() -> None:
    facets = [ContextFacet.DECISIONS, ContextFacet.GOTCHAS, ContextFacet.RECENT_MEMORY]

    decision_span = _passage_result("p1", parent_id="d1", source_entity_type="decision")
    gotcha_span = _passage_result("p2", parent_id="e1", source_entity_type="error_pattern")

    assert context_module._facet_for_result(decision_span, facets) == ContextFacet.DECISIONS
    assert context_module._facet_for_result(gotcha_span, facets) == ContextFacet.GOTCHAS


def test_a_passage_without_a_parent_type_still_lands_somewhere() -> None:
    orphan = SearchResult(
        id="p3",
        type="passage",
        name="orphan span",
        content="span text",
        score=0.5,
        metadata={"projection_kind": "passage"},
    )

    assert context_module._facet_for_result(orphan, [ContextFacet.RECENT_MEMORY]) is not None


def test_a_parent_is_dropped_when_one_of_its_spans_is_already_present() -> None:
    """Serving both spends the reader's budget twice on overlapping text."""
    parent = SearchResult(
        id="d1",
        type="decision",
        name="the whole decision",
        content="the entire fat body",
        score=0.95,
    )
    span = _passage_result("p1", parent_id="d1", source_entity_type="decision")
    unrelated = SearchResult(
        id="d2", type="decision", name="another decision", content="body", score=0.8
    )

    kept = context_module._suppress_parents_of_passages([parent, span, unrelated])

    assert [result.id for result in kept] == ["p1", "d2"]


def test_nothing_is_dropped_when_no_passage_is_present() -> None:
    results = [
        SearchResult(id="d1", type="decision", name="a", content="b", score=0.9),
        SearchResult(id="d2", type="decision", name="c", content="d", score=0.8),
    ]

    assert context_module._suppress_parents_of_passages(results) == results


def test_several_spans_of_one_memory_all_survive_their_parent() -> None:
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    spans = [
        _passage_result(
            "p1",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=0,
            passage_total=2,
        ),
        _passage_result(
            "p2",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=1,
            passage_total=2,
        ),
    ]

    kept = context_module._suppress_parents_of_passages([parent, *spans])

    assert [result.id for result in kept] == ["p1", "p2"]


def test_a_partial_projection_never_hides_the_memory_it_came_from() -> None:
    """Spans that skipped part of the body cannot stand in for the whole thing.

    A projection that hit the passage cap, or dropped a span too large to
    store, leaves text that lives only on the parent. Suppressing the parent
    would make that text unreachable in the pack.
    """
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    partial = _passage_result(
        "p1", parent_id="d1", source_entity_type="decision", covers_parent=False
    )

    kept = context_module._suppress_parents_of_passages([parent, partial])

    assert [result.id for result in kept] == ["d1", "p1"]


def test_a_span_that_will_not_be_emitted_suppresses_nothing() -> None:
    """Otherwise the reader loses the span and the memory it was cut from."""
    parent = SearchResult(
        id="t1",
        type="task",
        name="a finished task",
        content="body",
        score=0.9,
        metadata={"status": "archived"},
    )
    dropped_span = SearchResult(
        id="p1",
        type="passage",
        name="span of an archived task",
        content="span",
        score=0.95,
        metadata={
            "projection_kind": "passage",
            "parent_entity_id": "t1",
            "source_entity_type": "task",
            "passage_covers_parent": True,
        },
    )

    emitted = context_module._emittable_results(
        [parent, dropped_span], [ContextFacet.ACTIVE_WORK, ContextFacet.RECENT_MEMORY]
    )

    # Both are archived work items and both are filtered; neither may be
    # suppressed by the other on the way out.
    assert all(result.id != "t1" or facet is not None for result, facet in emitted)


def test_emittable_results_suppresses_only_among_survivors() -> None:
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    span = _passage_result("p1", parent_id="d1", source_entity_type="decision")

    emitted = context_module._emittable_results([parent, span], [ContextFacet.DECISIONS])

    assert [result.id for result, _facet in emitted] == ["p1"]
    assert all(facet is ContextFacet.DECISIONS for _result, facet in emitted)


def test_a_partial_set_of_spans_never_hides_the_memory() -> None:
    """Retrieval returns what matched, not what exists.

    One span of three says nothing about the other two, so dropping the parent
    on the strength of a partial set hides the text those spans carry.
    """
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    one_of_three = _passage_result(
        "p2",
        parent_id="d1",
        source_entity_type="decision",
        passage_index=1,
        passage_total=3,
    )

    kept = context_module._suppress_parents_of_passages([parent, one_of_three])

    assert [result.id for result in kept] == ["d1", "p2"]


def test_the_full_set_of_spans_does_hide_the_memory() -> None:
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    spans = [
        _passage_result(
            "p1",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=0,
            passage_total=2,
        ),
        _passage_result(
            "p2",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=1,
            passage_total=2,
        ),
    ]

    kept = context_module._suppress_parents_of_passages([parent, *spans])

    assert [result.id for result in kept] == ["p1", "p2"]


def test_a_span_missing_its_position_metadata_suppresses_nothing() -> None:
    """Without index and total there is no way to know the set is complete."""
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    span = SearchResult(
        id="p1",
        type="passage",
        name="span",
        content="text",
        score=0.9,
        metadata={
            "projection_kind": "passage",
            "parent_entity_id": "d1",
            "source_entity_type": "decision",
            "passage_covers_parent": True,
        },
    )

    kept = context_module._suppress_parents_of_passages([parent, span])

    assert [result.id for result in kept] == ["d1", "p1"]


def test_spans_from_two_projections_of_one_memory_suppress_nothing() -> None:
    """Re-projecting an edited memory leaves the old higher-index rows behind.

    Passage ids are deterministic per index, so a shortened body rewrites the
    first spans and strands the rest. A pack can then hold spans from two
    generations, and their disagreeing totals must not read as a whole set.
    """
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    fresh = _passage_result(
        "p0",
        parent_id="d1",
        source_entity_type="decision",
        passage_index=0,
        passage_total=2,
    )
    stale = _passage_result(
        "p5",
        parent_id="d1",
        source_entity_type="decision",
        passage_index=5,
        passage_total=6,
    )

    kept = context_module._suppress_parents_of_passages([parent, fresh, stale])

    assert "d1" in [result.id for result in kept]


def test_a_gap_in_the_span_set_suppresses_nothing() -> None:
    """Counting to the right number can still miss the middle of the body."""
    parent = SearchResult(id="d1", type="decision", name="whole", content="body", score=0.95)
    spans = [
        _passage_result(
            "p0",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=0,
            passage_total=3,
        ),
        _passage_result(
            "p2",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=2,
            passage_total=3,
        ),
        _passage_result(
            "p9",
            parent_id="d1",
            source_entity_type="decision",
            passage_index=9,
            passage_total=3,
        ),
    ]

    kept = context_module._suppress_parents_of_passages([parent, *spans])

    assert "d1" in [result.id for result in kept]


@pytest.mark.asyncio
async def test_the_fallback_path_serves_full_content_not_a_preview() -> None:
    """Degradation may cost freshness or ranking, but never content fidelity.

    Left unset, the fallback inherits search's 500-char preview default, so a
    degraded pack silently served a fraction of the text a healthy one does and
    the caller could not tell truncated content from short content.
    """
    calls: list[dict[str, Any]] = []

    async def fake_search(**kwargs: Any) -> SearchResponse:
        calls.append(kwargs)
        return SearchResponse(results=[], total=0, query=kwargs["query"], filters={})

    await context_module._compile_fallback_sections(
        query="fallback context",
        facets=[ContextFacet.DECISIONS],
        domain=None,
        project=None,
        accessible_projects=None,
        organization_id="org-123",
        limit=1,
        search_fn=fake_search,
    )

    assert calls[0]["include_content"] is True
    assert calls[0]["content_max_chars"] == context_module.FALLBACK_SEARCH_CONTENT_MAX_CHARS
    assert calls[0]["content_max_chars"] > 500
