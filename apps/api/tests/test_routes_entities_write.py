from __future__ import annotations

from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from sibyl.api.routes.entity_bulk import create_entities_bulk, requeue_entity_background_jobs
from sibyl.api.routes.entity_mutations import (
    check_entity_deletable,
    create_entity,
    delete_entity,
    update_entity,
)
from sibyl.api.routes.entity_serialization import (
    bulk_create_metadata,
    entity_from_bulk_create,
    reject_unsupported_bulk_entry,
)
from sibyl.api.schemas import (
    EntityBackgroundJobsRequeueRequest,
    EntityBulkCreateRequest,
    EntityCreate,
    EntityUpdate,
)
from sibyl.auth.context import AuthContext
from sibyl.auth.errors import ProjectAccessDeniedError
from sibyl_core.auth import ProjectRole
from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.memory_pipeline.retrieval_keys import (
    MAX_RETRIEVAL_KEY_LENGTH,
    MAX_RETRIEVAL_KEYS,
)
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from tests.harness.auth import stub_auth_context


def _request() -> MagicMock:
    request = MagicMock()
    request.headers = {}
    request.cookies = {}
    request.client = SimpleNamespace(host="127.0.0.1")
    return request


def _org() -> SimpleNamespace:
    return SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))


def _ctx() -> AuthContext:
    return stub_auth_context()


def test_bulk_entity_ids_are_idempotent_within_project_and_isolated_between_projects() -> None:
    now = datetime.now(UTC)

    def build(project_id: str) -> Entity:
        return entity_from_bulk_create(
            EntityCreate(
                name="Shared session",
                content="same source content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"project_id": project_id},
            ),
            group_id=str(_org().id),
            now=now,
            authorized_scope_key=project_id,
        )

    first = build("project_first")

    assert first.id == build("project_first").id
    assert first.id != build("project_second").id


def _project_entity(*, name: str, description: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="project_new",
        entity_type=EntityType.PROJECT,
        name=name,
        description=description,
        content=description,
        category=None,
        languages=[],
        tags=[],
        metadata={},
        source_file=None,
        created_at=None,
        updated_at=None,
    )


@asynccontextmanager
async def _locked_entity(*_args, **_kwargs):
    yield "lock-token"


def _nothing_stored() -> SimpleNamespace:
    return SimpleNamespace(get=AsyncMock(side_effect=KeyError("not stored")))


@pytest.mark.asyncio
async def test_create_project_routes_through_runtime_project_record() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Surreal Native",
        description="cut postgres loose",
        entity_type=EntityType.PROJECT,
    )
    add_result = SimpleNamespace(success=True, id="project_new", message="ok")
    runtime = SimpleNamespace(entity_manager=_nothing_stored())

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_mutations.create_project_record", AsyncMock()
        ) as create_project,
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()) as audit_log,
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert response.id == "project_new"
    create_project.assert_awaited_once_with(
        organization_id=org.id,
        owner_user_id=ctx.user.id,
        graph_project_id="project_new",
        name="Surreal Native",
        description="cut postgres loose",
    )
    audit_log.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_entity_can_defer_embeddings_to_background_backfill() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Lexical first",
        content="Persist immediately and backfill vectors after the write.",
        entity_type=EntityType.SESSION,
        defer_embeddings=True,
    )
    add_result = SimpleNamespace(
        success=True,
        id="session_new",
        message="queued",
        background_jobs={
            "embedding_backfill": {
                "status": "deferred",
                "queued_by": "create_entity:session_new",
                "queued_entities": 1,
                "queued_relationships": 0,
            }
        },
    )
    runtime = SimpleNamespace(entity_manager=_nothing_stored())

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)) as add,
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert response.id == "session_new"
    assert response.background_jobs["embedding_backfill"]["status"] == "deferred"
    add.assert_awaited_once()
    assert add.await_args.kwargs["generate_embeddings"] is False


@pytest.mark.asyncio
async def test_create_entity_never_echoes_a_client_embedding_stamp() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Forged stamp",
        content="A stamp the client has no business sending.",
        entity_type=EntityType.NOTE,
        metadata={"embedding_metadata": {"provider": "forged"}, "kept": "yes"},
    )
    add_result = SimpleNamespace(success=True, id="note_new", message="queued")
    runtime = SimpleNamespace(entity_manager=_nothing_stored())

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)) as add,
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert "embedding_metadata" not in (response.metadata or {})
    assert response.metadata["kept"] == "yes"
    assert "embedding_metadata" not in add.await_args.kwargs["metadata"]


@pytest.mark.asyncio
async def test_create_entity_forwards_declared_retrieval_keys() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Connection resets on startup",
        content="The socket drops mid-handshake and the retry loop gives up.",
        entity_type=EntityType.NOTE,
        retrieval_keys=["ERR_CONN_RESET_0x7f31", "connection reset by peer"],
    )
    add_result = SimpleNamespace(success=True, id="note_new", message="ok")
    runtime = SimpleNamespace(entity_manager=_nothing_stored())

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)) as add,
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert response.id == "note_new"
    assert add.await_args is not None
    assert add.await_args.kwargs["retrieval_keys"] == [
        "ERR_CONN_RESET_0x7f31",
        "connection reset by peer",
    ]


@pytest.mark.asyncio
async def test_create_entity_rejects_an_over_long_retrieval_key() -> None:
    """Bounds live in the schema, so an over-long key never reaches the write."""

    with pytest.raises(ValidationError):
        EntityCreate(
            name="Over-long key",
            content="Body",
            entity_type=EntityType.NOTE,
            retrieval_keys=["k" * (MAX_RETRIEVAL_KEY_LENGTH + 1)],
        )


@pytest.mark.asyncio
async def test_create_entity_rejects_too_many_retrieval_keys() -> None:
    with pytest.raises(ValidationError):
        EntityCreate(
            name="Too many keys",
            content="Body",
            entity_type=EntityType.NOTE,
            retrieval_keys=[f"key_{index}" for index in range(MAX_RETRIEVAL_KEYS + 1)],
        )


def test_bulk_create_metadata_normalizes_declared_retrieval_keys() -> None:
    """The bulk path builds rows itself, so it must normalize on its own."""

    entity = EntityCreate(
        name="Bulk keyed note",
        content="Body",
        entity_type=EntityType.NOTE,
        retrieval_keys=["  ERR_X  ", "err_x", ""],
    )

    metadata = bulk_create_metadata(
        entity,
        group_id="org-123",
        now=datetime(2026, 8, 3, tzinfo=UTC),
        principal_id="user-alice",
        authorized_scope_key=None,
    )

    assert metadata["retrieval_keys"] == ["ERR_X"]


def test_bulk_create_metadata_omits_the_field_without_a_declaration() -> None:
    entity = EntityCreate(name="Plain note", content="Body", entity_type=EntityType.NOTE)

    metadata = bulk_create_metadata(
        entity,
        group_id="org-123",
        now=datetime(2026, 8, 3, tzinfo=UTC),
        principal_id="user-alice",
        authorized_scope_key=None,
    )

    assert "retrieval_keys" not in metadata


@pytest.mark.asyncio
async def test_create_entity_broadcast_carries_no_memory_content() -> None:
    """The broadcast reaches every connection in the org, authorized as none.

    A connection authenticates as an organization and carries no principal,
    so a private memory's content on this channel reaches every client.
    """
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Acquisition target is Initech",
        content="board voted 5-2, do not disclose",
        entity_type=EntityType.EPISODE,
        metadata={"memory_scope": "private"},
    )
    add_result = SimpleNamespace(
        success=True,
        id="decision_private",
        message="ok",
        background_jobs=None,
    )
    runtime = SimpleNamespace(entity_manager=_nothing_stored())
    broadcast = AsyncMock()

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", broadcast),
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    # The response still carries the content to its authorized caller.
    assert response.content == "board voted 5-2, do not disclose"
    assert broadcast.await_args_list
    for call in broadcast.await_args_list:
        assert call.args[1] == {"id": "decision_private", "entity_type": "episode"}
    assert "do not disclose" not in str(broadcast.await_args_list)
    assert "Acquisition target" not in str(broadcast.await_args_list)


@pytest.mark.asyncio
async def test_create_entities_bulk_uses_runtime_bulk_create() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Session one",
                content="semantic memory content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"source": "import"},
            ),
            EntityCreate(
                name="Session two",
                content="more semantic memory content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"source": "import"},
            ),
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one", "session_two"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with patch(
        "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert response.created == 2
    assert [entity.id for entity in response.entities] == ["session_one", "session_two"]
    runtime.entity_manager.create_direct_bulk.assert_awaited_once()
    call = runtime.entity_manager.create_direct_bulk.await_args
    assert len(call.args[0]) == 2
    assert call.kwargs == {"generate_embeddings": True}


@pytest.mark.asyncio
async def test_create_entities_bulk_verifies_each_project_once() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name=f"Session {index}",
                content="project-scoped memory",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"project_id": "project_shared"},
            )
            for index in range(2)
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one", "session_two"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ) as verify_access,
    ):
        await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session="session",
        )

    verify_access.assert_awaited_once_with(
        "session",
        ctx,
        "project_shared",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )


@pytest.mark.asyncio
async def test_create_entities_bulk_can_defer_embeddings_to_backfill_job() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        defer_embeddings=True,
        entities=[
            EntityCreate(
                name="Session one",
                content="lexical memory content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                related_to=["pattern_existing"],
            )
        ],
    )
    entity_manager = SimpleNamespace(
        create_direct_bulk=AsyncMock(return_value=["session_one"]),
        get=AsyncMock(
            return_value=SimpleNamespace(
                entity_type=EntityType.SESSION, created_by=ctx.user_id, metadata={}
            )
        ),
    )
    relationship_manager = SimpleNamespace(
        create_direct_bulk=AsyncMock(return_value=["rel_session_one_related_to_pattern_existing"]),
        create_bulk=AsyncMock(return_value=(0, 0)),
    )
    runtime = SimpleNamespace(
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
    )
    extraction_enqueue = SimpleNamespace(
        status="skipped",
        job_ids=(),
        queued_sources=0,
        skipped_sources=1,
        queue_depth=0,
        reason="disabled",
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(return_value="embed-entities-1"),
        ) as enqueue_embeddings,
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(return_value=extraction_enqueue),
        ),
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert entity_manager.create_direct_bulk.await_args.kwargs == {"generate_embeddings": False}
    assert relationship_manager.create_direct_bulk.await_args.kwargs["generate_embeddings"] is False
    enqueue_embeddings.assert_awaited_once()
    entities_payload, group_id = enqueue_embeddings.await_args.args
    assert group_id == str(org.id)
    assert entities_payload[0]["id"] == "session_one"
    assert enqueue_embeddings.await_args.kwargs["relationships"][0]["id"] == (
        "rel_session_one_related_to_pattern_existing"
    )
    jobs = response.background_jobs["embedding_backfill"]
    assert jobs["status"] == "queued"
    assert jobs["job_ids"] == ["embed-entities-1"]
    assert jobs["queued_entities"] == 1
    assert jobs["queued_relationships"] == 1


@pytest.mark.asyncio
async def test_requeue_entity_background_jobs_uses_persisted_entities() -> None:
    org = _org()
    ctx = _ctx()
    entity = Entity(
        id="session_one",
        entity_type=EntityType.SESSION,
        name="Session one",
        content="I bought a Samsung TV for the den.",
        organization_id=str(org.id),
        metadata={"project_id": "project_shared"},
    )
    relationship = Relationship(
        id="rel-session-pattern",
        source_id=entity.id,
        target_id="pattern_shared",
        relationship_type=RelationshipType.RELATED_TO,
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(get=AsyncMock(return_value=entity)),
        relationship_manager=SimpleNamespace(get_for_entity=AsyncMock(return_value=[relationship])),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ) as verify_access,
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value={"project_shared"}),
        ) as require_read_access,
        patch(
            "sibyl.api.routes.entity_bulk.extract_projected_memory_entities",
            MagicMock(return_value=[{"entity_type": "fact"}]),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(return_value="embed-restored"),
        ) as enqueue_embeddings,
        patch(
            "sibyl.jobs.queue.enqueue_memory_projection",
            AsyncMock(return_value="projection-restored"),
        ) as enqueue_projection,
    ):
        response = await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                entity_ids=[entity.id],
                jobs=["embedding_backfill", "memory_projection"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    verify_access.assert_awaited_once_with(
        "session",
        ctx,
        "project_shared",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    require_read_access.assert_awaited_once_with(ctx, entity)
    embedding_payload, embedding_group = enqueue_embeddings.await_args.args
    assert embedding_group == str(org.id)
    assert embedding_payload[0]["id"] == entity.id
    assert enqueue_embeddings.await_args.kwargs["relationships"][0]["id"] == relationship.id
    projection_payload, projection_group = enqueue_projection.await_args.args
    assert projection_group == str(org.id)
    assert projection_payload[0]["id"] == entity.id
    assert enqueue_projection.await_args.kwargs == {"created_source_ids": [entity.id]}
    assert response.entity_ids == [entity.id]
    assert response.background_jobs["embedding_backfill"]["job_ids"] == ["embed-restored"]
    assert response.background_jobs["memory_projection"]["job_ids"] == ["projection-restored"]


@pytest.mark.parametrize(
    "payload",
    [
        {"jobs": ["embedding_backfill"]},
        {
            "entity_ids": ["event-one"],
            "manifest_id": "artifact-one",
            "jobs": ["embedding_backfill"],
        },
        {"manifest_id": "artifact-one", "jobs": ["memory_projection"]},
    ],
)
def test_requeue_background_jobs_requires_one_compatible_target(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        EntityBackgroundJobsRequeueRequest.model_validate(payload)


@pytest.mark.asyncio
async def test_requeue_operational_embedding_job_restores_manifest_completion() -> None:
    org = _org()
    ctx = _ctx()
    event = Entity(
        id="event_capture-1",
        entity_type=EntityType.EVENT,
        name="Incident state",
        content="Incident INC001 is closed.",
        organization_id=str(org.id),
        metadata={"project_id": "project_shared"},
    )
    manifest = Entity(
        id="artifact_capture-1",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-1",
        organization_id=str(org.id),
        metadata={
            "project_id": "project_shared",
            "projection_kind": "manifest",
            "operational_projection_state": "embedding_pending",
            "expected_entity_ids": [event.id, "artifact_capture-1"],
            "expected_relationship_ids": ["rel-event-manifest"],
            "_direct_insert": True,
            "description": "hydrated storage field",
            "entity_type": "artifact",
            "source_file": "",
            "updated_at": "2026-07-14T00:00:00+00:00",
        },
    )
    persisted = {event.id: event, manifest.id: manifest}
    relationship_manager = SimpleNamespace(get_for_entity=AsyncMock())
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=lambda entity_id: persisted[entity_id]),
            get_many=AsyncMock(
                side_effect=lambda entity_ids: [
                    persisted[entity_id] for entity_id in entity_ids if entity_id in persisted
                ]
            ),
        ),
        relationship_manager=relationship_manager,
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value={"project_shared"}),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(return_value="embed-restored"),
        ) as enqueue_embeddings,
    ):
        response = await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                entity_ids=[event.id, manifest.id],
                jobs=["embedding_backfill"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    embedding_payload, embedding_group = enqueue_embeddings.await_args.args
    assert embedding_group == str(org.id)
    assert [entity["id"] for entity in embedding_payload] == [event.id]
    assert enqueue_embeddings.await_args.kwargs["relationships"] == []
    completion_manifest = enqueue_embeddings.await_args.kwargs["completion_manifest"]
    assert completion_manifest["id"] == manifest.id
    assert completion_manifest["metadata"]["operational_projection_state"] == "complete"
    assert "_direct_insert" not in completion_manifest["metadata"]
    assert "description" not in completion_manifest["metadata"]
    assert "entity_type" not in completion_manifest["metadata"]
    assert "source_file" not in completion_manifest["metadata"]
    assert "updated_at" not in completion_manifest["metadata"]
    relationship_manager.get_for_entity.assert_not_awaited()
    assert response.background_jobs["embedding_backfill"]["queued_entities"] == 1
    assert response.manifest_id is None
    assert runtime.entity_manager.get.await_count == 2
    runtime.entity_manager.get_many.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("coverage", ["complete", "incomplete"])
async def test_requeue_completed_operational_manifest_is_idempotent(coverage: str) -> None:
    org = _org()
    ctx = _ctx()
    manifest = Entity(
        id="artifact_capture-complete",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-complete",
        organization_id=str(org.id),
        metadata={
            "project_id": "project_shared",
            "projection_kind": "manifest",
            "operational_projection_state": "complete",
            "expected_entity_ids": ["event_pruned", "artifact_capture-complete"],
        },
    )
    current = Entity(
        id="event_pruned",
        entity_type=EntityType.EVENT,
        name="Current",
        metadata={"project_id": "project_shared"},
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=manifest),
            get_many=AsyncMock(return_value=[current, manifest]),
            complete_embedding_manifest=AsyncMock(return_value=coverage),
        )
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value={"project_shared"}),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(return_value="repair-job"),
        ) as enqueue_embeddings,
    ):
        response = await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                manifest_id=manifest.id,
                jobs=["embedding_backfill"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    if coverage == "complete":
        assert response.entity_ids == [manifest.id]
        assert response.background_jobs["embedding_backfill"]["status"] == "skipped"
        runtime.entity_manager.get_many.assert_not_awaited()
        enqueue_embeddings.assert_not_awaited()
    else:
        assert response.background_jobs["embedding_backfill"]["status"] == "queued"
        enqueue_embeddings.assert_awaited_once()
        assert [row["id"] for row in enqueue_embeddings.await_args.args[0]] == [current.id]
        assert enqueue_embeddings.await_args.kwargs["completion_manifest"]["id"] == manifest.id


@pytest.mark.asyncio
async def test_requeue_operational_manifest_requires_itself_in_inventory() -> None:
    manifest = Entity(
        id="artifact_capture-malformed",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-malformed",
        organization_id=str(_org().id),
        metadata={
            "projection_kind": "manifest",
            "operational_projection_state": "embedding_pending",
            "expected_entity_ids": ["event_capture-1"],
        },
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=manifest),
            get_many=AsyncMock(),
        )
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value=set()),
        ),
        pytest.raises(
            HTTPException, match="recoverable operational embedding manifest"
        ) as exc_info,
    ):
        await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                manifest_id=manifest.id,
                jobs=["embedding_backfill"],
            ),
            org=_org(),
            ctx=_ctx(),
            content_session="session",
        )

    assert exc_info.value.status_code == 409
    runtime.entity_manager.get_many.assert_not_awaited()


@pytest.mark.asyncio
async def test_requeue_operational_manifest_hides_unreadable_metadata() -> None:
    manifest = Entity(
        id="artifact_capture-private",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-private",
        organization_id=str(_org().id),
        metadata={"projection_kind": "invalid"},
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=manifest),
            get_many=AsyncMock(),
        )
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(side_effect=HTTPException(status_code=404, detail="Entity not found")),
        ),
        pytest.raises(HTTPException) as exc_info,
    ):
        await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                manifest_id=manifest.id,
                jobs=["embedding_backfill"],
            ),
            org=_org(),
            ctx=_ctx(),
            content_session="session",
        )

    assert exc_info.value.status_code == 404
    runtime.entity_manager.get_many.assert_not_awaited()


@pytest.mark.asyncio
async def test_requeue_operational_embedding_job_resolves_large_manifest_inventory() -> None:
    org = _org()
    ctx = _ctx()
    events = [
        Entity(
            id=f"event_capture-{index}",
            entity_type=EntityType.EVENT,
            name=f"Incident state {index}",
            content="Incident INC001 is closed.",
            organization_id=str(org.id),
            metadata={"project_id": "project_shared"},
        )
        for index in range(129)
    ]
    manifest = Entity(
        id="artifact_capture-large",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-large",
        organization_id=str(org.id),
        metadata={
            "project_id": "project_shared",
            "projection_kind": "manifest",
            "operational_projection_state": "embedding_pending",
            "expected_entity_ids": [*[event.id for event in events], "artifact_capture-large"],
            "expected_relationship_ids": [],
        },
    )
    persisted = {entity.id: entity for entity in [*events, manifest]}
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=manifest),
            get_many=AsyncMock(
                side_effect=lambda entity_ids: [persisted[entity_id] for entity_id in entity_ids]
            ),
        ),
        relationship_manager=SimpleNamespace(get_for_entity=AsyncMock()),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value={"project_shared"}),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(return_value="embed-restored"),
        ) as enqueue_embeddings,
    ):
        response = await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                manifest_id=manifest.id,
                jobs=["embedding_backfill"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    assert response.manifest_id == manifest.id
    assert response.background_jobs["embedding_backfill"]["queued_entities"] == len(events)
    assert len(enqueue_embeddings.await_args.args[0]) == len(events)
    runtime.relationship_manager.get_for_entity.assert_not_awaited()


@pytest.mark.asyncio
async def test_requeue_operational_embedding_job_requires_exact_inventory() -> None:
    org = _org()
    ctx = _ctx()
    event = Entity(
        id="event_capture-1",
        entity_type=EntityType.EVENT,
        name="Incident state",
        content="Incident INC001 is closed.",
        organization_id=str(org.id),
        metadata={"project_id": "project_shared"},
    )
    manifest = Entity(
        id="artifact_capture-1",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-1",
        organization_id=str(org.id),
        metadata={
            "project_id": "project_shared",
            "projection_kind": "manifest",
            "operational_projection_state": "embedding_pending",
            "expected_entity_ids": [event.id, "event_missing", "artifact_capture-1"],
        },
    )
    persisted = {event.id: event, manifest.id: manifest}
    relationship_manager = SimpleNamespace(get_for_entity=AsyncMock())
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=lambda entity_id: persisted[entity_id]),
            get_many=AsyncMock(
                side_effect=lambda entity_ids: [
                    persisted[entity_id] for entity_id in entity_ids if entity_id in persisted
                ]
            ),
        ),
        relationship_manager=relationship_manager,
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_bulk.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value={"project_shared"}),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(),
        ) as enqueue_embeddings,
        pytest.raises(HTTPException, match="exact manifest inventory") as exc_info,
    ):
        await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                manifest_id=manifest.id,
                jobs=["embedding_backfill"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    assert exc_info.value.status_code == 409
    enqueue_embeddings.assert_not_awaited()
    relationship_manager.get_for_entity.assert_not_awaited()


@pytest.mark.asyncio
async def test_requeue_entity_background_jobs_hides_unreadable_entities() -> None:
    entity = Entity(
        id="session_private",
        entity_type=EntityType.SESSION,
        name="Private session",
        content="private memory",
        organization_id=str(_org().id),
        metadata={"memory_scope": "private"},
    )
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=AsyncMock(return_value=entity)))

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(side_effect=HTTPException(status_code=404, detail="Entity not found")),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(),
        ) as enqueue_embeddings,
        pytest.raises(HTTPException) as exc_info,
    ):
        await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                entity_ids=[entity.id],
                jobs=["embedding_backfill"],
            ),
            org=_org(),
            ctx=_ctx(),
            content_session="session",
        )

    assert exc_info.value.status_code == 404
    enqueue_embeddings.assert_not_awaited()


@pytest.mark.asyncio
async def test_requeue_entity_background_jobs_returns_not_found_for_deleted_entity() -> None:
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(get=AsyncMock(side_effect=KeyError("session_deleted")))
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException, match="Entity not found: session_deleted") as exc_info,
    ):
        await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                entity_ids=["session_deleted"],
                jobs=["embedding_backfill"],
            ),
            org=_org(),
            ctx=_ctx(),
            content_session="session",
        )

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_create_entities_bulk_enqueues_memory_projection() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Session one",
                content="I bought a Samsung TV for the den.",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"source": "import"},
            )
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.jobs.queue.enqueue_memory_projection", AsyncMock()) as enqueue_projection,
    ):
        await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    enqueue_projection.assert_awaited_once()
    payload, group_id = enqueue_projection.await_args.args
    assert group_id == str(org.id)
    assert payload[0]["content"] == "I bought a Samsung TV for the den."
    assert enqueue_projection.await_args.kwargs == {"created_source_ids": ["session_one"]}


@pytest.mark.asyncio
async def test_create_entities_bulk_returns_memory_extraction_jobs() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Session one",
                content="semantic memory content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
                metadata={"source": "import"},
            )
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )
    enqueue_result = SimpleNamespace(
        status="queued",
        job_ids=("extract-memory-1",),
        queued_sources=1,
        skipped_sources=0,
        queue_depth=3,
        reason=None,
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(return_value=enqueue_result),
        ) as enqueue_extraction,
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    enqueue_extraction.assert_awaited_once()
    jobs = response.background_jobs["memory_extraction"]
    assert jobs["status"] == "queued"
    assert jobs["job_ids"] == ["extract-memory-1"]
    assert jobs["queued_sources"] == 1
    assert jobs["queue_depth"] == 3


@pytest.mark.asyncio
async def test_create_entities_bulk_reports_partial_memory_extraction() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Session one",
                content="semantic memory content",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
            )
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )
    enqueue_result = SimpleNamespace(
        status="partial",
        job_ids=("extract-memory-1",),
        queued_sources=1,
        skipped_sources=1,
        queue_depth=249,
        reason="queue_depth",
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(return_value=enqueue_result),
        ),
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    jobs = response.background_jobs["memory_extraction"]
    assert jobs["status"] == "partial"
    assert jobs["job_ids"] == ["extract-memory-1"]
    assert jobs["skipped_sources"] == 1
    assert jobs["reason"] == "queue_depth"
    assert jobs["recovery"] == {
        "method": "POST",
        "endpoint": "/api/entities/bulk/requeue-background-jobs",
        "request": {
            "entity_ids": ["session_one"],
            "jobs": ["memory_extraction"],
        },
    }


@pytest.mark.asyncio
async def test_create_entities_bulk_reports_every_failed_derived_enqueue() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        defer_embeddings=True,
        entities=[
            EntityCreate(
                name="Session one",
                content="I bought a Samsung TV for the den.",
                entity_type=EntityType.SESSION,
                skip_conflicts=True,
            )
        ],
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["session_one"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
            AsyncMock(side_effect=ConnectionError("embedding queue down")),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_memory_projection",
            AsyncMock(side_effect=ConnectionError("projection queue down")),
        ),
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(side_effect=ConnectionError("extraction queue down")),
        ),
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert response.created == 1
    assert set(response.background_jobs) == {
        "embedding_backfill",
        "memory_projection",
        "memory_extraction",
    }
    for job_name, receipt in response.background_jobs.items():
        assert receipt["status"] == "failed"
        assert receipt["job_ids"] == []
        assert receipt["reason"] == "enqueue_failed"
        assert receipt["error_type"] == "ConnectionError"
        assert receipt["recovery"] == {
            "method": "POST",
            "endpoint": "/api/entities/bulk/requeue-background-jobs",
            "request": {
                "entity_ids": ["session_one"],
                "jobs": [job_name],
            },
        }


@pytest.mark.asyncio
async def test_requeue_entity_background_jobs_recovers_memory_extraction() -> None:
    org = _org()
    ctx = _ctx()
    entity = Entity(
        id="session_one",
        entity_type=EntityType.SESSION,
        name="Session one",
        content="semantic memory content with enough signal",
        organization_id=str(org.id),
    )
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=AsyncMock(return_value=entity)))
    enqueue_result = SimpleNamespace(
        status="queued",
        job_ids=("extract-restored",),
        queued_sources=1,
        skipped_sources=0,
        queue_depth=0,
        reason=None,
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.require_entity_read_access",
            AsyncMock(return_value=set()),
        ),
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(return_value=enqueue_result),
        ) as enqueue_extraction,
    ):
        response = await requeue_entity_background_jobs(
            request=EntityBackgroundJobsRequeueRequest(
                entity_ids=[entity.id],
                jobs=["memory_extraction"],
            ),
            org=org,
            ctx=ctx,
            content_session="session",
        )

    payload, group_id = enqueue_extraction.await_args.args
    assert payload[0]["id"] == entity.id
    assert group_id == str(org.id)
    assert enqueue_extraction.await_args.kwargs == {"created_source_ids": [entity.id]}
    assert response.background_jobs["memory_extraction"]["job_ids"] == ["extract-restored"]


@pytest.mark.asyncio
async def test_create_entities_bulk_requires_explicit_conflict_skip() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Session one",
                content="semantic memory content",
                entity_type=EntityType.SESSION,
            )
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError), create_direct_bulk=AsyncMock(return_value=[])
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert exc.value.status_code == 400
    assert "skip_conflicts=true" in str(exc.value.detail)
    runtime.entity_manager.create_direct_bulk.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_entity_verifies_metadata_project_id_before_add() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Scoped memory",
        content="Remember this only in a project the user can write.",
        entity_type=EntityType.DECISION,
        metadata={"project_id": "project_denied"},
    )
    add = AsyncMock()
    verify_access = AsyncMock(
        side_effect=ProjectAccessDeniedError(
            project_id="project_denied",
            required_role=ProjectRole.CONTRIBUTOR,
        )
    )

    with (
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", verify_access),
        pytest.raises(ProjectAccessDeniedError),
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session="session",
            sync=False,
        )

    verify_access.assert_awaited_once_with(
        "session",
        ctx,
        "project_denied",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_project_routes_through_runtime_project_record() -> None:
    org = _org()
    ctx = _ctx()
    existing = _project_entity(name="Old name", description="old")
    updated = _project_entity(name="New name", description="new")
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=updated),
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()
        ) as verify_access,
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_new"}),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_mutations.update_project_record", AsyncMock()
        ) as update_project,
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()) as audit_log,
    ):
        response = await update_entity(
            entity_id="project_new",
            update=EntityUpdate(name="New name", description="new"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert response.name == "New name"
    verify_access.assert_awaited_once_with(
        None,
        ctx,
        "project_new",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
        only_reader=None,
    )
    update_project.assert_awaited_once_with(
        organization_id=org.id,
        graph_project_id="project_new",
        name="New name",
        description="new",
    )
    audit_log.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_project_routes_through_runtime_project_record() -> None:
    org = _org()
    ctx = _ctx()
    existing = _project_entity(name="Delete me", description="gone")
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            delete_many=AsyncMock(return_value={"project_new"}),
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()
        ) as verify_access,
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_new"}),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_mutations.delete_project_record", AsyncMock()
        ) as delete_project,
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()) as audit_log,
    ):
        await delete_entity(
            entity_id="project_new",
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    verify_access.assert_awaited_once_with(
        None,
        ctx,
        "project_new",
        required_role=ProjectRole.MAINTAINER,
        require_existing_project=True,
        only_reader=None,
    )
    delete_project.assert_awaited_once_with(
        organization_id=org.id,
        graph_project_id="project_new",
    )
    audit_log.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_entity_keeps_the_parent_when_a_span_cannot_be_retired() -> None:
    """A delete that cannot finish must stay retryable rather than half-happen.

    Spans are derived and the parent is not, so retiring first costs only work a
    reprojection can redo, while deleting the parent first and failing on a span
    stranded it for good: the retry's own existence check would 404 on the
    parent while the span went on serving the deleted text.
    """
    from sibyl_core.projection.passages import passage_entity_id

    org = _org()
    ctx = _ctx()
    existing = _project_entity(name="Delete me", description="gone")
    stranded = passage_entity_id("project_new", 1)

    async def _delete(target_id: str) -> bool:
        if target_id == stranded:
            raise RuntimeError("permanently broken")
        return True

    delete_mock = AsyncMock(side_effect=_delete)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            delete=delete_mock,
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_new"}),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()) as broadcast,
        patch(
            "sibyl.api.routes.entity_mutations.delete_project_record", AsyncMock()
        ) as delete_project,
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()) as audit_log,
        pytest.raises(HTTPException) as raised,
    ):
        await delete_entity(
            entity_id="project_new",
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert raised.value.status_code == 500
    assert stranded in raised.value.detail
    # The parent, its content record, its audit, and its broadcast all wait for
    # a delete that actually finished.
    assert "project_new" not in [call.args[0] for call in delete_mock.await_args_list]
    delete_project.assert_not_awaited()
    audit_log.assert_not_awaited()
    broadcast.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_entity_binds_scoped_metadata_to_authenticated_principal() -> None:
    """Scoped graph rows bind to the caller's identity, not the payload's claim.

    The CLI captures over HTTP and cannot know its own principal, so the route
    supplies it. Trusting the body instead would let a client plant a row that
    reads as another user's private memory.
    """
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Private capture",
        content="Capture this.",
        entity_type=EntityType.DECISION,
        metadata={
            "capture_mode": "remember",
            "memory_scope": "private",
            "principal_id": "victim",
        },
    )
    add_result = SimpleNamespace(success=True, id="decision_1", message="ok")
    add_mock = AsyncMock(return_value=add_result)

    with (
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl_core.tools.core.add", add_mock),
        patch("sibyl.api.routes.entity_policy.get_entity_graph_runtime", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
        patch("sibyl.api.routes.entity_captures.archive_raw_capture", AsyncMock()),
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    graph_metadata = add_mock.await_args.kwargs["metadata"]
    assert graph_metadata["memory_scope"] == "private"
    assert graph_metadata["principal_id"] == str(ctx.user.id)


@pytest.mark.asyncio
async def test_create_entity_drops_scope_principal_without_authenticated_user() -> None:
    org = _org()
    ctx = SimpleNamespace(
        user=None,
        organization=None,
        api_key_memory_scope_keys=None,
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
    )
    entity = EntityCreate(
        name="Private capture",
        content="Capture this.",
        entity_type=EntityType.DECISION,
        metadata={
            "memory_scope": "private",
            "principal_id": "victim",
            "scope_key": "victim",
        },
    )
    add_result = SimpleNamespace(success=True, id="decision_1", message="ok")
    add_mock = AsyncMock(return_value=add_result)

    with (
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl_core.tools.core.add", add_mock),
        patch("sibyl.api.routes.entity_policy.get_entity_graph_runtime", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
        patch("sibyl.api.routes.entity_captures.archive_raw_capture", AsyncMock()),
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    # Retrieval resolves a private row's owner as principal_id or scope_key, so
    # an unauthenticated payload must not be able to supply either one.
    graph_metadata = add_mock.await_args.kwargs["metadata"]
    assert "principal_id" not in graph_metadata
    assert "scope_key" not in graph_metadata


@pytest.mark.asyncio
async def test_create_entity_sanitizes_raw_capture_scope_metadata() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Scoped capture",
        content="Capture this.",
        entity_type=EntityType.DECISION,
        metadata={
            "capture_mode": "remember",
            "capture_surface": "dashboard",
            "memory_scope": "project",
            "scope_key": "project_forged",
            "principal_id": "victim",
            "project_id": "project_forged",
            "review_state": "accepted",
            "source_id": "source-forged",
            "raw_source_id": "raw-source-forged",
            "safe": "kept",
        },
    )
    add_result = SimpleNamespace(success=True, id="decision_1", message="ok")

    with (
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)),
        patch("sibyl.api.routes.entity_policy.get_entity_graph_runtime", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_captures.archive_raw_capture", AsyncMock()
        ) as archive_capture,
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    sent_metadata = archive_capture.await_args.kwargs["metadata"]
    assert sent_metadata["capture_mode"] == "remember"
    assert sent_metadata["capture_surface"] == "dashboard"
    assert sent_metadata["safe"] == "kept"
    assert "memory_scope" not in sent_metadata
    assert "scope_key" not in sent_metadata
    assert "principal_id" not in sent_metadata
    assert "project_id" not in sent_metadata
    assert "review_state" not in sent_metadata
    assert "source_id" not in sent_metadata
    assert "raw_source_id" not in sent_metadata


@pytest.mark.asyncio
async def test_create_entity_drops_project_scope_key_without_a_verified_project() -> None:
    """A project scope key is only honored when the request proved access to it.

    Nothing verifies a bare scope_key, because the contributor check keys on
    project_id. Left intact it would address the row at a project the caller
    never proved membership on, and retrieval serves project rows by scope_key.
    """
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Planted decision",
        content="Reads as another project's memory.",
        entity_type=EntityType.DECISION,
        metadata={"memory_scope": "project", "scope_key": "project_victim"},
    )
    add_result = SimpleNamespace(success=True, id="decision_1", message="ok")
    add_mock = AsyncMock(return_value=add_result)
    verify_access = AsyncMock()

    with (
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", verify_access),
        patch("sibyl_core.tools.core.add", add_mock),
        patch("sibyl.api.routes.entity_policy.get_entity_graph_runtime", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    verify_access.assert_not_awaited()
    graph_metadata = add_mock.await_args.kwargs["metadata"]
    assert graph_metadata["memory_scope"] == "project"
    assert "scope_key" not in graph_metadata


_OTHER_PROJECT_KEY = {
    "memory_scope": "project",
    "scope_key": "project_chosen",
    "project_id": "project_checkout",
}


@pytest.mark.asyncio
async def test_create_entity_refuses_a_scope_key_for_another_project() -> None:
    """Keying the row to the verified project would show it to the wrong readers."""
    entity = EntityCreate(
        name="Rotation note",
        content="Only the chosen project may read this.",
        entity_type=EntityType.DECISION,
        metadata={"capture_mode": "remember", **_OTHER_PROJECT_KEY},
    )
    add_mock = AsyncMock()

    with (
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl_core.tools.core.add", add_mock),
        patch("sibyl.api.routes.entity_policy.get_entity_graph_runtime", AsyncMock()),
        pytest.raises(HTTPException) as refused,
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=_org(),
            ctx=_ctx(),
            content_session=None,
            sync=False,
        )

    assert (refused.value.status_code, refused.value.detail) == (400, "project_scope_key_mismatch")
    add_mock.assert_not_awaited()


_TEAM = "0f8b6c52-4d2e-4a7a-9c1d-6e5b2a9f3d10"
_OTHER_TEAM = "7d1e0c44-2b9a-4f63-8e15-3a6c9b2d4f80"


@contextmanager
def _writer_teams(teams: set[str]) -> Any:
    """Team membership as the write authorization resolves it, with audit muted."""
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value=teams),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        yield audit


async def _create_with_scope(
    entity: EntityCreate,
    *,
    ctx: AuthContext,
    teams: set[str],
    add_mock: AsyncMock,
    archive: AsyncMock,
) -> None:
    with (
        _writer_teams(teams),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl_core.tools.core.add", add_mock),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=SimpleNamespace(entity_manager=_nothing_stored())),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
        patch("sibyl.api.routes.entity_captures.archive_raw_capture", archive),
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=_org(),
            ctx=ctx,
            content_session=None,
            sync=False,
        )


def _team_remember(scope_key: str | None = _TEAM, *, scope: object = "team") -> EntityCreate:
    metadata: dict[str, Any] = {
        "capture_mode": "remember",
        "memory_scope": scope,
        "project_id": "project_cwd",
    }
    if scope_key is not None:
        metadata["scope_key"] = scope_key
    return EntityCreate(
        name="On-call escalation",
        content="Page the platform rotation first.",
        entity_type=EntityType.EPISODE,
        metadata=metadata,
    )


def _added() -> AsyncMock:
    return AsyncMock(return_value=SimpleNamespace(success=True, id="episode_team", message="ok"))


@pytest.mark.asyncio
async def test_create_entity_keys_a_team_memory_to_the_team_its_author_belongs_to() -> None:
    """`sibyl remember --scope team` reaches the graph keyed to the team it named.

    The stamp took the request's verified project as the key for every scope,
    so a team row read as team-scoped but keyed to the working project, and no
    member of the team could read it, its author included.
    """
    ctx = _ctx()
    add_mock = _added()
    archive = AsyncMock()

    await _create_with_scope(
        _team_remember(), ctx=ctx, teams={_TEAM}, add_mock=add_mock, archive=archive
    )

    written = add_mock.await_args.kwargs
    assert written["memory_scope"] == "team"
    assert written["scope_key"] == _TEAM
    assert written["project"] == "project_cwd"
    stored = written["metadata"]
    assert stored["memory_scope"] == "team"
    assert stored["scope_key"] == _TEAM
    assert stored["principal_id"] == str(ctx.user.id)
    # The capture sidecar stays filed under the project the route verified.
    assert archive.await_args.kwargs["project_id"] == "project_cwd"

    def readable(principal: str, *, teams: set[str], projects: set[str]) -> bool:
        return memory_metadata_read_allowed(
            stored,
            principal_id=principal,
            row_author_id=None,
            private_scope_granted=True,
            accessible_projects=projects,
            accessible_teams=teams,
        )

    assert readable(str(ctx.user.id), teams={_TEAM}, projects={"project_cwd"})
    assert readable("teammate", teams={_TEAM}, projects=set())
    assert not readable("project-member", teams={_OTHER_TEAM}, projects={"project_cwd"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "scope_key", "status", "reason"),
    [
        pytest.param("team", _OTHER_TEAM, 403, "unverified_membership", id="team-not-a-member"),
        pytest.param("team", None, 400, "missing_scope_key", id="team-without-a-key"),
        pytest.param("organization", None, 403, "scope_not_enabled", id="organization"),
        pytest.param("shared", _TEAM, 403, "scope_not_enabled", id="shared"),
        pytest.param("public", None, 403, "scope_not_enabled", id="public"),
        pytest.param("delegated", "agent:nova", 403, "unverified_membership", id="delegated"),
        pytest.param("TEAM", _TEAM, 403, "scope_not_enabled", id="unrecognized"),
        pytest.param(["team"], _TEAM, 403, "scope_not_enabled", id="not-a-string"),
    ],
)
async def test_create_entity_refuses_a_declared_scope_the_raw_route_refuses(
    scope: object, scope_key: str | None, status: int, reason: str
) -> None:
    """A declared audience is authorized before anything is written, as the raw route does.

    These were written and stamped with the working project's key, so each
    landed as a row nobody could read rather than as a refusal its writer saw.
    """
    add_mock = _added()
    archive = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await _create_with_scope(
            _team_remember(scope_key, scope=scope),
            ctx=_ctx(),
            teams={_TEAM},
            add_mock=add_mock,
            archive=archive,
        )

    assert exc.value.status_code == status
    assert exc.value.detail == reason
    add_mock.assert_not_awaited()
    archive.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["project", "private"])
@pytest.mark.parametrize("granted", [True, False])
async def test_create_entity_holds_a_key_to_its_memory_spaces(scope: str, granted: bool) -> None:
    """The project check knows a key's projects, never the memory spaces it is bound to."""
    owner = str(_ctx().user.id)
    space = "project\x1fproject_cwd" if scope == "project" else f"private\x1f{owner}"
    ctx = stub_auth_context(api_key_memory_scope_keys={space if granted else "team\x1fother"})
    add_mock = _added()

    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_cwd"}),
        ),
        nullcontext() if granted else pytest.raises(HTTPException) as exc,
    ):
        await _create_with_scope(
            _team_remember("project_cwd", scope=scope),
            ctx=ctx,
            teams=set(),
            add_mock=add_mock,
            archive=AsyncMock(),
        )

    if granted:
        stored = add_mock.await_args.kwargs["metadata"]
        assert stored["memory_scope"] == scope
        assert stored.get("scope_key") == ("project_cwd" if scope == "project" else None)
    else:
        assert exc.value.status_code == 403
        assert exc.value.detail == (
            'api_key_memory_space_denied: this API key writes only to team "other"'
        )
        add_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_entity_refuses_a_team_the_api_key_was_not_granted() -> None:
    """Membership is not enough when the credential was narrowed to other memory."""
    ctx = stub_auth_context(api_key_memory_scope_keys={"project\x1fproject_cwd"})
    add_mock = _added()

    with pytest.raises(HTTPException) as exc:
        await _create_with_scope(
            _team_remember(), ctx=ctx, teams={_TEAM}, add_mock=add_mock, archive=AsyncMock()
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == (
        'api_key_memory_space_denied: this API key writes only to project "project_cwd"'
    )
    add_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_entities_bulk_refuses_a_scope_key_for_another_project() -> None:
    runtime = _bulk_runtime(["episode_1"])
    batch = EntityBulkCreateRequest(entities=[_bulk_entry("Note", dict(_OTHER_PROJECT_KEY))])

    with (
        patch("sibyl.api.routes.entity_bulk.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as refused,
    ):
        await create_entities_bulk(batch=batch, org=_org(), ctx=_ctx(), content_session=None)

    assert (refused.value.status_code, refused.value.detail) == (400, "project_scope_key_mismatch")
    runtime.entity_manager.create_direct_bulk.assert_not_awaited()


def _bulk_runtime(created: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=created),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )


def _bulk_entry(name: str, metadata: dict[str, Any]) -> EntityCreate:
    return EntityCreate(
        name=name,
        content=f"{name} body",
        entity_type=EntityType.EPISODE,
        skip_conflicts=True,
        metadata=metadata,
    )


@pytest.mark.asyncio
async def test_create_entities_bulk_keys_each_row_to_its_authorized_audience() -> None:
    runtime = _bulk_runtime(["episode_team", "episode_project"])
    batch = EntityBulkCreateRequest(
        entities=[
            _bulk_entry(
                "Team note",
                {"memory_scope": "team", "scope_key": _TEAM, "project_id": "project_cwd"},
            ),
            _bulk_entry(
                "Project note",
                {"memory_scope": "project", "project_id": "project_cwd"},
            ),
        ]
    )

    with (
        _writer_teams({_TEAM}),
        patch("sibyl.api.routes.entity_bulk.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
    ):
        response = await create_entities_bulk(
            batch=batch, org=_org(), ctx=_ctx(), content_session=None
        )

    team_row, project_row = runtime.entity_manager.create_direct_bulk.await_args.args[0]
    assert team_row.metadata["memory_scope"] == "team"
    assert team_row.metadata["scope_key"] == _TEAM
    assert project_row.metadata["memory_scope"] == "project"
    assert project_row.metadata["scope_key"] == "project_cwd"
    assert [entity.metadata["scope_key"] for entity in response.entities] == [
        _TEAM,
        "project_cwd",
    ]


@pytest.mark.asyncio
async def test_create_entities_bulk_authorizes_each_audience_once() -> None:
    team_entry = {"memory_scope": "team", "scope_key": _TEAM, "project_id": "project_cwd"}
    runtime = _bulk_runtime(["episode_a", "episode_b", "episode_c"])
    batch = EntityBulkCreateRequest(
        entities=[
            _bulk_entry("Team note A", team_entry),
            _bulk_entry("Team note B", team_entry),
            _bulk_entry("Team note C", {**team_entry, "project_id": "project_other"}),
        ]
    )
    teams = AsyncMock(return_value={_TEAM})

    with (
        patch("sibyl.api.routes.memory_auth.list_accessible_team_scope_keys", teams),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.entity_bulk.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
    ):
        response = await create_entities_bulk(
            batch=batch, org=_org(), ctx=_ctx(), content_session=None
        )

    assert [entity.metadata["scope_key"] for entity in response.entities] == [_TEAM] * 3
    assert teams.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata", "status"),
    [
        pytest.param({"memory_scope": "team", "scope_key": _OTHER_TEAM}, 403, id="foreign-team"),
        pytest.param({"memory_scope": "organization"}, 403, id="organization"),
    ],
)
async def test_create_entities_bulk_writes_nothing_when_one_scope_is_refused(
    metadata: dict[str, Any], status: int
) -> None:
    runtime = _bulk_runtime(["episode_private", "episode_refused"])
    batch = EntityBulkCreateRequest(
        entities=[
            _bulk_entry("Private note", {"memory_scope": "private"}),
            _bulk_entry("Refused note", metadata),
        ]
    )

    with (
        _writer_teams({_TEAM}),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await create_entities_bulk(batch=batch, org=_org(), ctx=_ctx(), content_session=None)

    assert exc.value.status_code == status
    runtime.entity_manager.create_direct_bulk.assert_not_awaited()


def test_bulk_create_binds_scoped_metadata_to_the_authenticated_principal() -> None:
    entity = EntityCreate(
        name="Planted episode",
        content="Reads as the victim's private memory.",
        entity_type=EntityType.EPISODE,
        skip_conflicts=True,
        metadata={"memory_scope": "private", "principal_id": "victim", "scope_key": "victim"},
    )

    built = entity_from_bulk_create(
        entity,
        group_id=str(_org().id),
        now=datetime.now(UTC),
        principal_id="attacker",
        authorized_scope_key=None,
    )

    assert built.metadata["memory_scope"] == "private"
    assert built.metadata["principal_id"] == "attacker"
    assert "scope_key" not in built.metadata


_UNDECLARED_WRITES = [
    pytest.param(EntityType.DECISION, {}, "private", id="memory"),
    pytest.param(EntityType.DECISION, {"project_id": ""}, "private", id="blank-project"),
    pytest.param(EntityType.DECISION, {"project_id": "project_a"}, None, id="project-memory"),
    pytest.param(EntityType.TASK, {}, None, id="task"),
    pytest.param(EntityType.PROJECT, {}, None, id="project"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("entity_type", "metadata", "stored_scope"), _UNDECLARED_WRITES)
async def test_create_entity_keeps_a_memory_that_names_no_audience_to_its_writer(
    entity_type: EntityType, metadata: dict[str, Any], stored_scope: str | None
) -> None:
    ctx = _ctx()
    add_mock = _added()

    await _create_with_scope(
        EntityCreate(
            name="No audience named", content="Mine.", entity_type=entity_type, metadata=metadata
        ),
        ctx=ctx,
        teams=set(),
        add_mock=add_mock,
        archive=AsyncMock(),
    )

    written = add_mock.await_args.kwargs
    assert written["memory_scope"] == stored_scope
    assert written["metadata"].get("memory_scope") == stored_scope
    assert written["metadata"].get("principal_id") == (str(ctx.user.id) if stored_scope else None)


@pytest.mark.parametrize(("entity_type", "metadata", "stored_scope"), _UNDECLARED_WRITES)
def test_bulk_create_keeps_a_memory_that_names_no_audience_to_its_writer(
    entity_type: EntityType, metadata: dict[str, Any], stored_scope: str | None
) -> None:
    built = entity_from_bulk_create(
        EntityCreate(
            name="No audience named", content="Mine.", entity_type=entity_type, metadata=metadata
        ),
        group_id=str(_org().id),
        now=datetime.now(UTC),
        principal_id="author",
        authorized_scope_key=metadata.get("project_id") or None,
    )

    assert built.metadata.get("memory_scope") == stored_scope
    assert built.metadata.get("principal_id") == ("author" if stored_scope else None)


def test_bulk_create_drops_a_scope_key_the_request_never_verified() -> None:
    entity = EntityCreate(
        name="Planted session",
        content="Reads as another project's memory.",
        entity_type=EntityType.SESSION,
        skip_conflicts=True,
        metadata={"memory_scope": "project", "scope_key": "project_victim"},
    )

    built = entity_from_bulk_create(
        entity,
        group_id=str(_org().id),
        now=datetime.now(UTC),
        principal_id="attacker",
        authorized_scope_key=None,
    )

    assert built.metadata["memory_scope"] == "project"
    assert "scope_key" not in built.metadata


def test_bulk_create_stamps_the_authorized_key_over_the_payloads() -> None:
    entity = EntityCreate(
        name="Project session",
        content="Belongs to a project the request verified.",
        entity_type=EntityType.SESSION,
        skip_conflicts=True,
        metadata={
            "memory_scope": "project",
            "project_id": "project_real",
            "scope_key": "project_victim",
        },
    )

    built = entity_from_bulk_create(
        entity,
        group_id=str(_org().id),
        now=datetime.now(UTC),
        principal_id="author",
        authorized_scope_key="project_real",
    )

    assert built.metadata["scope_key"] == "project_real"


@pytest.mark.asyncio
async def test_create_entities_bulk_stamps_the_caller_onto_scoped_rows() -> None:
    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Imported episode",
                content="private import",
                entity_type=EntityType.EPISODE,
                skip_conflicts=True,
                metadata={"memory_scope": "private", "principal_id": "victim"},
            )
        ]
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError),
            create_direct_bulk=AsyncMock(return_value=["episode_one"]),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with patch(
        "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        response = await create_entities_bulk(
            batch=batch,
            org=org,
            ctx=ctx,
            content_session=None,
        )

    persisted = runtime.entity_manager.create_direct_bulk.await_args.args[0][0]
    assert persisted.metadata["principal_id"] == str(ctx.user.id)
    assert response.entities[0].metadata["principal_id"] == str(ctx.user.id)


def _private_memory_entity(*, owner: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="decision_private",
        entity_type=EntityType.DECISION,
        name="Private decision",
        description="secret rationale",
        content="secret rationale",
        category=None,
        languages=[],
        tags=[],
        metadata={"memory_scope": "private", "principal_id": owner},
        source_file=None,
        created_at=None,
        updated_at=None,
    )


@pytest.mark.asyncio
async def test_update_entity_refuses_a_private_row_owned_by_another_principal() -> None:
    """A co-member with contributor rights is still not the owner.

    The response echoes the stored content, so passing only the project check
    would both reassign and disclose a private memory.
    """
    org = _org()
    ctx = _ctx()
    existing = _private_memory_entity(owner="victim")
    update_mock = AsyncMock()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=update_mock,
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        pytest.raises(HTTPException) as excinfo,
    ):
        await update_entity(
            entity_id="decision_private",
            update=EntityUpdate(metadata={"principal_id": str(ctx.user.id)}),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert excinfo.value.status_code == 404
    update_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_entity_keeps_owner_metadata_out_of_the_caller_merge() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _private_memory_entity(owner=owner)
    updated = _private_memory_entity(owner=owner)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=updated),
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        await update_entity(
            entity_id="decision_private",
            update=EntityUpdate(
                metadata={
                    "principal_id": "attacker",
                    "scope_key": "project_attacker",
                    "memory_scope": "organization",
                    "note": "kept",
                }
            ),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    merged = existing.metadata | runtime.entity_manager.update.await_args.args[1]["metadata"]
    assert merged["principal_id"] == owner
    assert merged["memory_scope"] == "private"
    assert "scope_key" not in merged
    assert merged["note"] == "kept"


_ctx_for_completion = _ctx()


def _task_entity(status: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="task_done_by_patch",
        entity_type=EntityType.TASK,
        name="Ship the board",
        description="",
        content="",
        category=None,
        languages=[],
        tags=[],
        metadata={"status": status, "project_id": "project_mine"},
        source_file=None,
        created_at=None,
        updated_at=None,
    )


async def _patch_task(existing: SimpleNamespace, metadata: dict[str, object]) -> dict:
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        )
    )
    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_mine"}),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        await update_entity(
            entity_id=existing.id,
            update=EntityUpdate(metadata=metadata),
            request=_request(),
            org=_org(),
            ctx=_ctx_for_completion,
            content_session=None,
        )
    return existing.metadata | runtime.entity_manager.update.await_args.args[1]["metadata"]


@pytest.mark.asyncio
async def test_moving_a_task_to_done_by_patch_records_who_finished_it() -> None:
    merged = await _patch_task(
        _task_entity("doing"), {"status": "done", "completed_by": "someone-else"}
    )

    assert merged["completed_by"] == str(_ctx_for_completion.user.id)
    assert merged["completed_at"]
    assert merged["status"] == "done"


@pytest.mark.asyncio
async def test_editing_a_task_that_is_already_done_keeps_its_completion() -> None:
    existing = _task_entity("done")
    existing.metadata["completed_by"] = "original-finisher"
    existing.metadata["completed_at"] = "2026-10-01T09:00:00+00:00"
    merged = await _patch_task(
        existing,
        {
            "status": "done",
            "completed_by": "someone-else",
            "completed_at": "2026-10-08T09:00:00+00:00",
            "modified_by": "someone-else",
        },
    )

    # Neither the finisher nor the instant can be rewritten by a patch body.
    assert merged["completed_by"] == "original-finisher"
    assert merged["completed_at"] == "2026-10-01T09:00:00+00:00"
    assert "modified_by" not in merged


@pytest.mark.asyncio
async def test_a_patch_cannot_name_the_rows_a_row_was_made_from() -> None:
    """Whoever may correct a source retires every row that names it."""
    planted = {
        "raw_source_ids": ["raw-mine"],
        "review_capture_id": "raw-mine",
        "parent_entity_id": "episode_mine",
        "source_entity_id": "episode_mine",
        "projection_kind": "passage",
    }
    merged = await _patch_task(_task_entity("doing"), {**planted, "note": "kept"})

    assert merged["note"] == "kept"
    assert not planted.keys() & merged.keys()


@pytest.mark.asyncio
async def test_reopening_a_task_by_patch_clears_its_completion() -> None:
    existing = _task_entity("done")
    existing.metadata["completed_by"] = "original-finisher"
    existing.metadata["completed_at"] = "2026-10-01T09:00:00+00:00"
    merged = await _patch_task(existing, {"status": "doing"})

    assert merged["completed_by"] is None
    assert merged["completed_at"] is None


@pytest.mark.asyncio
async def test_update_entity_refuses_a_project_row_keyed_outside_accessible_projects() -> None:
    org = _org()
    ctx = _ctx()
    existing = SimpleNamespace(
        id="decision_scoped",
        entity_type=EntityType.DECISION,
        name="Project decision",
        description="scoped rationale",
        content="scoped rationale",
        category=None,
        languages=[],
        tags=[],
        metadata={"memory_scope": "project", "scope_key": "project_victim"},
        source_file=None,
        created_at=None,
        updated_at=None,
    )
    update_mock = AsyncMock()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=update_mock,
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_mine"}),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        pytest.raises(HTTPException) as excinfo,
    ):
        await update_entity(
            entity_id="decision_scoped",
            update=EntityUpdate(name="Renamed"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert excinfo.value.status_code == 404
    update_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_entity_refuses_a_private_row_owned_by_another_principal() -> None:
    org = _org()
    ctx = _ctx()
    existing = _private_memory_entity(owner="victim")
    delete_mock = AsyncMock(return_value=True)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            delete_many=delete_mock,
        )
    )

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        pytest.raises(HTTPException) as excinfo,
    ):
        await delete_entity(
            entity_id="decision_private",
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert excinfo.value.status_code == 404
    delete_mock.assert_not_awaited()


def test_project_screen_gates_a_note_carrying_only_a_project() -> None:
    """The API half of the note-gating pair asserted in sibyl-core.

    A note carries its audience as a project id rather than a memory scope, so
    the project screen is the only thing standing between it and an outsider.
    """
    from types import SimpleNamespace

    from sibyl.api.routes.entity_policy import entity_visible_to_projects

    note = SimpleNamespace(
        entity_type=SimpleNamespace(value="note"),
        metadata={"project_id": "proj-secret"},
    )

    assert not entity_visible_to_projects(note, set())
    assert entity_visible_to_projects(note, {"proj-secret"})


# =============================================================================
# Agent-authored structure
# =============================================================================


_SPANNED_BODY = "alpha beta gamma delta epsilon zeta eta theta iota kappa"


def _spanned_memory_entity(*, owner: str, content: str = _SPANNED_BODY) -> SimpleNamespace:
    return SimpleNamespace(
        id="decision_spanned",
        entity_type=EntityType.DECISION,
        name="Spanned decision",
        description=content,
        content=content,
        category=None,
        languages=[],
        tags=[],
        metadata={
            "memory_scope": "private",
            "principal_id": owner,
            "agent_spans": [{"start": 0, "end": 20}, {"start": 20, "end": len(content)}],
        },
        source_file=None,
        created_at=None,
        updated_at=None,
    )


@contextmanager
def _update_patches(runtime: SimpleNamespace, *, passages: int = 0):
    """Enter the auth and runtime patches an update route call needs.

    Yields the reprojection and restamp mocks, because which of the two fires
    on the request path is itself part of the contract under test.
    """
    reproject = AsyncMock(return_value=SimpleNamespace(errors=(), passages=passages))
    restamp = AsyncMock(return_value=0)
    with ExitStack() as stack:
        for context in (
            patch("sibyl.locks.entity_lock", _locked_entity),
            patch(
                "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value=set()),
            ),
            patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
            patch("sibyl.api.routes.entity_mutations.reproject_entity_passages", reproject),
            patch("sibyl.api.routes.entity_mutations.restamp_entity_passages", restamp),
        ):
            stack.enter_context(context)
        yield reproject, restamp


@pytest.mark.asyncio
async def test_create_entity_forwards_agent_structure_to_the_writer() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Structured memory",
        content=_SPANNED_BODY,
        entity_type=EntityType.EPISODE,
        spans=[{"start": 0, "end": 20}, {"start": 20, "end": len(_SPANNED_BODY)}],
        probes=["what did we learn"],
    )
    add_result = SimpleNamespace(
        success=True,
        id="episode_new",
        message="ok",
        probe_rehearsal={"total": 1, "retrievable": 1, "probes": []},
    )

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)) as add_mock,
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=SimpleNamespace(entity_manager=_nothing_stored())),
        ),
    ):
        response = await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    kwargs = add_mock.await_args.kwargs
    assert kwargs["spans"] == [{"start": 0, "end": 20}, {"start": 20, "end": len(_SPANNED_BODY)}]
    assert kwargs["probes"] == ["what did we learn"]
    # Probes must force the synchronous shape, or the receipt they asked for is
    # dropped in favour of a pending response.
    assert kwargs["sync"] is True
    assert response.probe_rehearsal == {"total": 1, "retrievable": 1, "probes": []}


@pytest.mark.asyncio
async def test_create_entity_refuses_a_plan_that_does_not_tile_the_body() -> None:
    org = _org()
    ctx = _ctx()
    entity = EntityCreate(
        name="Structured memory",
        content=_SPANNED_BODY,
        entity_type=EntityType.EPISODE,
        spans=[{"start": 0, "end": 10}, {"start": 12, "end": len(_SPANNED_BODY)}],
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=SimpleNamespace(entity_manager=_nothing_stored())),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await create_entity(
            request=_request(),
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=True,
        )

    assert excinfo.value.status_code == 422
    # The message reaches the caller intact: an agent correcting its own offsets
    # cannot act on a generic rejection.
    assert "must leave no gap" in excinfo.value.detail["message"]
    assert excinfo.value.detail["details"]["field"] == "spans"


@pytest.mark.asyncio
async def test_update_entity_nulls_a_withdrawn_plan_because_merge_cannot_delete() -> None:
    """Omitting the key would silently preserve the stale plan.

    The entity update lands as `UPDATE entity MERGE $patch`, so a key left out of
    the patch keeps whatever the row already held. A dict-backed fake would let an
    omission look like a deletion, which is why this asserts the written value.
    """
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    updated = _spanned_memory_entity(owner=owner, content="a completely rewritten body")
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=updated),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime) as (reproject, _restamp):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(content="a completely rewritten body"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    written = runtime.entity_manager.update.await_args.args[1]["metadata"]
    assert "agent_spans" in written
    assert written["agent_spans"] is None
    assert "memory_scope" not in written
    # The re-cut has to happen on the request path: the only other caller of the
    # reprojection is an arq job nothing enqueues.
    reproject.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_entity_reports_a_reprojection_that_left_stale_spans() -> None:
    """A re-cut that stranded spans is not an update the caller can trust.

    The body changed, so every span cut from the old one is stale. If some of
    them survive the sweep they keep serving the previous revision through
    search, and answering 200 tells the caller a re-cut happened that did not.
    """
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    updated = _spanned_memory_entity(owner=owner, content="a completely rewritten body")
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=updated),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime) as (reproject, _restamp):
        reproject.return_value = SimpleNamespace(
            errors=("stranded stale passages: passage_abc123",),
            passages=2,
        )
        with pytest.raises(HTTPException) as raised:
            await update_entity(
                entity_id="decision_spanned",
                update=EntityUpdate(content="a completely rewritten body"),
                request=_request(),
                org=org,
                ctx=ctx,
                content_session=None,
            )

    assert raised.value.status_code == 500
    assert "passage_abc123" in raised.value.detail


@pytest.mark.asyncio
async def test_update_entity_withdraws_a_receipt_about_a_body_that_is_gone() -> None:
    """A pass recorded against the old text would read as a pass against the new."""
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    existing.metadata = {
        "memory_scope": "private",
        "principal_id": owner,
        "memory_probes": ["why did it break"],
        "probe_rehearsal": {"retrievable": 1, "total": 1},
        "probe_last_replay": {"retrievable": 1, "total": 1},
    }
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(content="a rewritten body with different words"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    written = runtime.entity_manager.update.await_args.args[1]["metadata"]
    # Explicit nulls rather than omissions: the update MERGEs, so a key left out
    # of the patch keeps the verdict it had about a body that no longer exists.
    assert written["probe_rehearsal"] is None
    assert written["probe_last_replay"] is None
    # The questions still stand; only the verdict about the old body is dropped.
    assert "memory_probes" not in written


@pytest.mark.asyncio
async def test_update_entity_queues_a_vector_for_the_text_it_changed() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    updated = Entity(
        id="decision_spanned",
        entity_type=EntityType.DECISION,
        name="Spanned decision",
        content="new words",
        metadata={"embedding_metadata": {"provider": "openai", "model": "small"}},
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=_spanned_memory_entity(owner=owner)),
            update=AsyncMock(return_value=updated),
        ),
        relationship_manager=SimpleNamespace(),
    )
    queue = AsyncMock()

    with (
        _update_patches(runtime, passages=2),
        patch("sibyl_core.services.memory_embedding.get_queue_port", lambda: queue),
    ):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(content="new words"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    queue.enqueue_entity_embedding_backfill.assert_awaited_once()
    payload = queue.enqueue_entity_embedding_backfill.await_args.kwargs
    assert payload["group_id"] == str(org.id)
    assert [row["content"] for row in payload["entities_data"]] == ["new words"]


@pytest.mark.asyncio
async def test_update_entity_stores_content_stripped_like_the_writer_does() -> None:
    """Validation strips, so storing the padded body would abandon the plan."""
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    body = "one two three four five six seven"
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=_spanned_memory_entity(owner=owner, content=body)),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime, passages=2):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(
                content=f"\n\n  {body}   \n",
                spans=[{"start": 0, "end": 13}, {"start": 13, "end": len(body)}],
            ),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    updates = runtime.entity_manager.update.await_args.args[1]
    assert updates["content"] == body
    assert updates["metadata"]["agent_spans"] == [
        {"start": 0, "end": 13},
        {"start": 13, "end": len(body)},
    ]


@pytest.mark.asyncio
async def test_update_entity_revalidates_fresh_spans_against_the_new_body() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime), pytest.raises(HTTPException) as excinfo:
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(
                content="short body",
                spans=[{"start": 0, "end": 20}, {"start": 20, "end": len(_SPANNED_BODY)}],
            ),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    assert excinfo.value.status_code == 422
    assert "out of bounds" in excinfo.value.detail["message"]
    runtime.entity_manager.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_entity_stamps_a_fresh_plan_for_the_new_body() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    new_body = "one two three four five six seven"
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=_spanned_memory_entity(owner=owner, content=new_body)),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime, passages=2):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(
                content=new_body,
                spans=[{"start": 0, "end": 13}, {"start": 13, "end": len(new_body)}],
            ),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    written = runtime.entity_manager.update.await_args.args[1]["metadata"]
    assert written["agent_spans"] == [
        {"start": 0, "end": 13},
        {"start": 13, "end": len(new_body)},
    ]


@pytest.mark.asyncio
async def test_update_entity_keeps_an_atomic_claim_across_a_content_edit() -> None:
    """Offsets belong to a body; the claim that a body is one unit does not."""
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    existing.metadata = {
        "memory_scope": "private",
        "principal_id": owner,
        "agent_atomic": True,
    }
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(content="a rewritten but still atomic body"),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    written = runtime.entity_manager.update.await_args.args[1]["metadata"]
    assert "agent_atomic" not in written


@pytest.mark.asyncio
async def test_update_entity_cannot_have_a_plan_planted_through_metadata() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _private_memory_entity(owner=owner)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime):
        await update_entity(
            entity_id="decision_private",
            update=EntityUpdate(
                metadata={
                    "agent_spans": [{"start": 0, "end": 1}],
                    "probe_rehearsal": {"retrievable": 99},
                    "note": "kept",
                }
            ),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    written = runtime.entity_manager.update.await_args.args[1]["metadata"]
    assert written["note"] == "kept"
    assert "probe_rehearsal" not in written


@pytest.mark.asyncio
async def test_update_entity_restamps_spans_when_only_the_scope_changed() -> None:
    """A scope-only edit must refresh span stamps without re-cutting the body."""
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    updated = _spanned_memory_entity(owner=owner)
    updated.metadata = {
        **updated.metadata,
        "memory_scope": "project",
        "scope_key": "project_x",
    }
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=updated),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime) as (reproject, restamp):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(metadata={"note": "cosmetic"}),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    reproject.assert_not_awaited()
    restamp.assert_awaited_once()
    assert restamp.await_args.kwargs["source"] is updated


def _project_memory_entity(entity_type: EntityType = EntityType.DECISION) -> SimpleNamespace:
    entity = _private_memory_entity(owner=str(_ctx_for_completion.user.id))
    entity.entity_type = entity_type
    entity.metadata = {
        "memory_scope": "project",
        "scope_key": "project_mine",
        "project_id": "project_mine",
    }
    return entity


async def _move(
    existing: SimpleNamespace,
    destination: object,
    *,
    refused: frozenset[object] = frozenset(),
    ctx: AuthContext = _ctx_for_completion,
    also: dict[str, object] | None = None,
) -> dict[str, object]:
    """Patch the row's project and return the metadata that was stored."""
    from sibyl.auth.authorization import ProjectAuthorizationError

    async def verify(
        _session, _ctx, project_id, *, only_reader: str | None = None, **required
    ) -> None:
        # Being the one who can read a row is no way into another project.
        assert only_reader is None or project_id == existing.metadata["project_id"]
        assert required == {
            "required_role": ProjectRole.CONTRIBUTOR,
            "require_existing_project": True,
        }
        if project_id in refused:
            raise ProjectAuthorizationError(
                project_id=str(project_id), required_role=ProjectRole.CONTRIBUTOR, actual_role=None
            )

    async def update(_entity_id, patch_data, **_expected):
        return SimpleNamespace(**{**vars(existing), **patch_data})

    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing), update=AsyncMock(side_effect=update)
        ),
        relationship_manager=SimpleNamespace(),
    )
    with (
        _update_patches(runtime),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", verify),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_mine"}),
        ),
    ):
        await update_entity(
            entity_id=existing.id,
            update=EntityUpdate(
                metadata={"project_id": destination, "note": "kept", **(also or {})}
            ),
            request=_request(),
            org=_org(),
            ctx=ctx,
            content_session=None,
        )
    return existing.metadata | runtime.entity_manager.update.await_args.args[1]["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", ["project_theirs", None, ""])
async def test_a_row_cannot_be_moved_where_its_mover_may_not_write(destination: object) -> None:
    from sibyl.auth.authorization import ProjectAuthorizationError

    existing = _project_memory_entity()
    with pytest.raises(ProjectAuthorizationError) as refusal:
        await _move(existing, destination, refused=frozenset({"project_theirs", None}))
    assert refusal.value.status_code == 403


@pytest.mark.asyncio
async def test_moving_a_project_memory_moves_the_people_who_read_it() -> None:
    merged = await _move(_project_memory_entity(), "project_ours")

    assert merged["project_id"] == merged["scope_key"] == "project_ours"
    assert merged["note"] == "kept"


@pytest.mark.asyncio
async def test_a_key_cannot_move_a_memory_out_of_its_memory_spaces() -> None:
    ctx = stub_auth_context(api_key_memory_scope_keys={"project\x1fproject_mine"})
    with (
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_mine", "project_ours"}),
        ),
        pytest.raises(HTTPException) as refusal,
    ):
        await _move(_project_memory_entity(), "project_ours", ctx=ctx)
    assert refusal.value.status_code == 403


@pytest.mark.asyncio
async def test_a_private_memory_stays_private_when_its_project_changes() -> None:
    existing = _private_memory_entity(owner=str(_ctx_for_completion.user.id))
    existing.metadata["project_id"] = "project_mine"
    merged = await _move(existing, "project_ours")

    assert merged["project_id"] == "project_ours"
    assert merged["memory_scope"] == "private"
    assert "scope_key" not in merged


def _note_for_a_task(**readers: object) -> EntityCreate:
    return EntityCreate(
        name="Root cause",
        content="The lock was never released.",
        entity_type=EntityType.NOTE,
        skip_conflicts=True,
        metadata={
            "task_id": "task_theirs",
            "author_name": "Ada",
            "project_id": "project_mine",
            "memory_scope": "project",
            **readers,
        },
    )


async def _store_note(route: str, *, may_write: bool, **readers: object) -> AsyncMock:
    """Send a note naming a task in another project, and return the graph writer."""
    from sibyl.auth.authorization import ProjectAuthorizationError

    task = Entity(
        id="task_theirs",
        entity_type=EntityType.TASK,
        name="Rotate the keys",
        metadata={"project_id": "project_theirs"},
    )

    async def verify(_session, _ctx, project_id, **required) -> None:
        assert required["required_role"] == ProjectRole.CONTRIBUTOR
        if project_id == "project_theirs" and not may_write:
            raise ProjectAuthorizationError(
                project_id=project_id, required_role=ProjectRole.CONTRIBUTOR, actual_role=None
            )

    add = _added()
    runtime = _bulk_runtime(["note_1"])
    request = {"org": _org(), "ctx": _ctx(), "content_session": None}
    with (
        patch(
            "sibyl.api.routes.tasks.get_knowledge_read_adapter",
            AsyncMock(return_value=SimpleNamespace(get_entity=AsyncMock(return_value=task))),
        ),
        patch("sibyl.api.routes.tasks.verify_entity_project_access", verify),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", verify),
        patch("sibyl.api.routes.entity_bulk.verify_entity_project_access", verify),
        patch("sibyl_core.tools.core.add", add),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        nullcontext() if may_write else pytest.raises(ProjectAuthorizationError),
    ):
        if route == "bulk":
            batch = EntityBulkCreateRequest(entities=[_note_for_a_task(**readers)])
            await create_entities_bulk(batch=batch, **request)
        else:
            await create_entity(
                request=_request(), entity=_note_for_a_task(**readers), sync=False, **request
            )
    return runtime.entity_manager.create_direct_bulk if route == "bulk" else add


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "bulk"])
async def test_a_note_cannot_be_put_on_a_task_its_writer_may_not_change(route: str) -> None:
    writer = await _store_note(route, may_write=False)

    writer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "bulk"])
async def test_a_note_for_a_task_takes_its_readers_from_the_task(route: str) -> None:
    writer = await _store_note(route, may_write=True)

    written = writer.await_args
    stored = written.args[0][0].metadata if route == "bulk" else written.kwargs["metadata"]
    assert stored["project_id"] == "project_theirs"
    assert stored["task_id"] == "task_theirs"
    assert stored["author_name"] == "Ada"
    assert not {"memory_scope", "scope_key"} & stored.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "bulk"])
async def test_a_private_note_for_a_task_stays_private(route: str) -> None:
    writer = await _store_note(
        route, may_write=True, memory_scope="private", principal_id="somebody-else"
    )

    written = writer.await_args
    stored = written.args[0][0].metadata if route == "bulk" else written.kwargs["metadata"]
    assert stored["project_id"] == "project_theirs"
    assert stored["memory_scope"] == "private"
    assert stored["principal_id"] not in (None, "somebody-else")
    assert "scope_key" not in stored


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "bulk"])
async def test_a_note_for_a_task_names_a_team_only_if_its_writer_may(route: str) -> None:
    authorize = AsyncMock(return_value=SimpleNamespace(scope_key="platform"))
    with patch("sibyl.api.routes.entity_policy.memory_auth.authorize_memory_policy", authorize):
        writer = await _store_note(route, may_write=True, memory_scope="team", scope_key="platform")

    assert authorize.await_args.kwargs["memory_scope"] == "team"
    written = writer.await_args
    stored = written.args[0][0].metadata if route == "bulk" else written.kwargs["metadata"]
    assert (stored["project_id"], stored["scope_key"]) == ("project_theirs", "platform")


@pytest.mark.asyncio
async def test_an_edit_can_neither_put_a_note_on_a_task_nor_move_it_from_one() -> None:
    existing = _project_memory_entity(EntityType.NOTE)
    existing.metadata = {"project_id": "project_mine", "task_id": "task_mine"}

    merged = await _move(existing, "project_ours", also={"task_id": "task_theirs"})
    assert (merged["project_id"], merged["task_id"]) == ("project_mine", "task_mine")
    assert merged["note"] == "kept"

    existing.metadata = {"project_id": "project_mine"}
    merged = await _move(existing, "project_ours", also={"task_id": "task_theirs"})
    assert merged["project_id"] == "project_ours"
    assert "task_id" not in merged


@pytest.mark.asyncio
async def test_update_entity_leaves_spans_alone_when_stamps_are_unchanged() -> None:
    org = _org()
    ctx = _ctx()
    owner = str(ctx.user.id)
    existing = _spanned_memory_entity(owner=owner)
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            update=AsyncMock(return_value=existing),
        ),
        relationship_manager=SimpleNamespace(),
    )

    with _update_patches(runtime) as (reproject, restamp):
        await update_entity(
            entity_id="decision_spanned",
            update=EntityUpdate(metadata={"note": "cosmetic"}),
            request=_request(),
            org=org,
            ctx=ctx,
            content_session=None,
        )

    reproject.assert_not_awaited()
    restamp.assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "extra"),
    [
        ("spans", {"spans": [{"start": 0, "end": 20}, {"start": 20, "end": len(_SPANNED_BODY)}]}),
        ("atomic", {"atomic": True}),
        ("probes", {"probes": ["why"]}),
    ],
)
def test_bulk_create_refuses_declared_structure_it_cannot_honor(
    field: str, extra: dict[str, Any]
) -> None:
    """The batch path mints no passages, so accepting a plan would store a no-op."""
    with pytest.raises(HTTPException) as excinfo:
        reject_unsupported_bulk_entry(
            EntityCreate(
                name="Batch memory",
                content=_SPANNED_BODY,
                entity_type=EntityType.EPISODE,
                skip_conflicts=True,
                **extra,
            )
        )

    assert excinfo.value.status_code == 422
    assert field in excinfo.value.detail["message"]
    assert excinfo.value.detail["details"]["field"] == field


def test_bulk_create_cannot_have_structure_planted_through_metadata() -> None:
    built = entity_from_bulk_create(
        EntityCreate(
            name="Batch memory",
            content=_SPANNED_BODY,
            entity_type=EntityType.EPISODE,
            skip_conflicts=True,
            metadata={
                "agent_spans": [{"start": 0, "end": 1}],
                "agent_atomic": True,
                "memory_probes": ["forged"],
                "probe_rehearsal": {"retrievable": 99},
                "note": "kept",
            },
        ),
        group_id="org-1",
        now=datetime.now(UTC),
        authorized_scope_key=None,
    )

    assert built.metadata["note"] == "kept"
    assert "agent_spans" not in built.metadata
    assert "agent_atomic" not in built.metadata
    assert "memory_probes" not in built.metadata
    assert "probe_rehearsal" not in built.metadata


def test_bulk_create_metadata_drops_a_client_supplied_embedding_stamp() -> None:
    entity = EntityCreate(
        name="Forged note",
        content="Body",
        entity_type=EntityType.NOTE,
        metadata={"embedding_metadata": {"provider": "forged"}, "kept": "yes"},
    )

    metadata = bulk_create_metadata(
        entity,
        group_id="org-123",
        now=datetime(2026, 9, 26, tzinfo=UTC),
        principal_id="user-alice",
        authorized_scope_key=None,
    )

    assert "embedding_metadata" not in metadata
    assert metadata["kept"] == "yes"


def test_raw_capture_metadata_never_carries_a_client_embedding_stamp() -> None:
    from sibyl.api.routes.entity_serialization import sanitize_raw_capture_metadata

    assert sanitize_raw_capture_metadata(
        {"embedding_metadata": {"provider": "forged"}, "kept": "yes"}
    ) == {"kept": "yes"}


def _missing_entity_runtime() -> tuple[SimpleNamespace, AsyncMock, AsyncMock]:
    """A graph runtime whose EntityManager.get behaves like the real one on a miss."""
    get_mock = AsyncMock(side_effect=KeyError("missing"))
    delete_mock = AsyncMock(return_value=True)
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=get_mock, delete_many=delete_mock))
    return runtime, get_mock, delete_mock


@pytest.mark.asyncio
async def test_delete_entity_refuses_a_raw_memory_reference_with_a_4xx() -> None:
    """A raw memory sent to the graph delete route is refused, not failed.

    It used to reach EntityManager.get, which raises KeyError for an id the
    entity table lacks, and the route's catch-all turned that into a 500. The
    CLI reads a 500 as an outage and buffered the delete for replay forever.
    """
    runtime, get_mock, delete_mock = _missing_entity_runtime()

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await delete_entity(
            entity_id="raw_memory:3f1c2a9e-0000-4000-8000-000000000000",
            request=_request(),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
        )

    assert excinfo.value.status_code == 422
    detail = excinfo.value.detail
    assert isinstance(detail, dict)
    assert detail["error"] == "validation_error"
    assert "is a raw memory, not a graph entity" in str(detail["message"])
    assert "sibyl correct 3f1c2a9e-0000-4000-8000-000000000000 --help" in str(detail["remediation"])
    get_mock.assert_not_awaited()
    delete_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_entity_answers_a_missing_id_with_404_not_500() -> None:
    runtime, _get_mock, delete_mock = _missing_entity_runtime()

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await delete_entity(
            entity_id="3f1c2a9e-0000-4000-8000-000000000000",
            request=_request(),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
        )

    assert excinfo.value.status_code == 404
    detail = excinfo.value.detail
    assert isinstance(detail, dict)
    assert detail["error"] == "not_found"
    assert (
        "If 3f1c2a9e-0000-4000-8000-000000000000 is a raw memory ID, change it with "
        "'sibyl correct 3f1c2a9e-0000-4000-8000-000000000000'" in str(detail["remediation"])
    )
    delete_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_entity_answers_a_missing_id_with_404_not_500() -> None:
    runtime, _get_mock, _delete_mock = _missing_entity_runtime()

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await update_entity(
            entity_id="3f1c2a9e-0000-4000-8000-000000000000",
            update=EntityUpdate(name="Renamed"),
            request=_request(),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
        )

    assert excinfo.value.status_code == 404


@pytest.mark.asyncio
async def test_update_entity_refuses_a_raw_memory_reference_with_a_4xx() -> None:
    runtime, get_mock, _delete_mock = _missing_entity_runtime()

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await update_entity(
            entity_id="raw_memory:3f1c2a9e-0000-4000-8000-000000000000",
            update=EntityUpdate(name="Renamed"),
            request=_request(),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
        )

    assert excinfo.value.status_code == 422
    get_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_entity_refuses_an_uppercase_raw_memory_prefix() -> None:
    runtime, get_mock, _delete_mock = _missing_entity_runtime()

    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await delete_entity(
            entity_id="RAW_MEMORY:abc",
            request=_request(),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
        )

    assert excinfo.value.status_code == 422
    get_mock.assert_not_awaited()


def test_a_hint_whose_id_trips_the_sanitizer_falls_back_to_a_placeholder() -> None:
    """The sanitizer blanks write verbs, so an id like this one would erase the hint."""
    from sibyl.api.routes.entity_mutations import _correct_hint

    template = "Run 'sibyl correct {id} --help' for the actions."
    assert _correct_hint(template, "abc123") == "Run 'sibyl correct abc123 --help' for the actions."
    assert _correct_hint(template, "drop delete me") == (
        "Run 'sibyl correct <id> --help' for the actions."
    )


@pytest.mark.asyncio
async def test_create_entities_bulk_never_replaces_another_members_row() -> None:
    from sibyl_core.tools.helpers import _generate_id

    org = _org()
    ctx = _ctx()
    batch = EntityBulkCreateRequest(
        entities=[
            EntityCreate(
                name="Shared title",
                content="this member's decision",
                entity_type=EntityType.DECISION,
                skip_conflicts=True,
                metadata={},
            )
        ]
    )
    plain_id = _generate_id("decision", "Shared title", "general")
    someone_elses = SimpleNamespace(
        entity_type=EntityType.DECISION,
        metadata={"principal_id": "user-someone-else"},
        created_by="user-someone-else",
    )

    async def get(entity_id: str) -> Any:
        if entity_id == plain_id:
            return someone_elses
        raise KeyError(entity_id)

    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=get),
            create_direct_bulk=AsyncMock(
                side_effect=lambda entities, **_kwargs: [entity.id for entity in entities]
            ),
        ),
        relationship_manager=SimpleNamespace(create_bulk=AsyncMock(return_value=(0, 0))),
    )

    with patch(
        "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        response = await create_entities_bulk(batch=batch, org=org, ctx=ctx, content_session=None)

    written = runtime.entity_manager.create_direct_bulk.await_args.args[0][0]
    assert written.id != plain_id
    assert response.entities[0].id == written.id
    assert written.created_by == str(ctx.user.id)


_MIGRATION = {
    "tool": "sibyl migrate to-team",
    "origin_org": "org-source",
    "origin_project": "project_source",
}


def _revisioned_decision(
    *,
    author: str,
    revision: int,
    uuid: str = "decision_migrated",
    entity_type: Any = EntityType.DECISION,
    migration: dict[str, Any] | None = _MIGRATION,
    modified_by: str | None = None,
) -> Any:
    metadata: dict[str, Any] = {
        "project_id": "project_team",
        "memory_scope": "project",
        "principal_id": author,
    }
    if migration is not None:
        metadata["migration"] = dict(migration)
    return SimpleNamespace(
        id=uuid,
        name=uuid,
        entity_type=entity_type,
        category=None,
        revision=revision,
        created_by=author,
        modified_by=modified_by,
        metadata=metadata,
    )


async def _delete_with_guard(
    existing: Any,
    ctx: Any,
    expected_revision: int | None,
    *,
    if_unshared: bool = False,
    linked: list[Any] | None = None,
    outgoing: list[Any] | None = None,
    access: Any = None,
) -> tuple[Any, Any]:
    delete_mock = AsyncMock(return_value={existing.id})
    access = access or AsyncMock()
    linked = linked or []
    outgoing = outgoing or []
    edges = [SimpleNamespace(source_id=row.id, target_id=existing.id) for row in linked] + [
        SimpleNamespace(source_id=existing.id, target_id=row.id) for row in outgoing
    ]

    async def get_for_entity(entity_id: str, direction: str = "both") -> list[Any]:
        if direction == "incoming":
            return [edge for edge in edges if edge.target_id == entity_id]
        return list(edges)

    async def get_many(ids: list[str]) -> list[Any]:
        return [row for row in linked + outgoing if row.id in ids]

    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing),
            get_many=get_many,
            get_notes_for_task=AsyncMock(return_value=[]),
            delete_many=delete_mock,
        ),
        relationship_manager=SimpleNamespace(get_for_entity=get_for_entity),
    )
    with (
        patch("sibyl.locks.entity_lock", _locked_entity),
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", access),
        patch("sibyl.api.routes.entity_policy.require_entity_scope_visible", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_mutations.retire_entity_passages",
            AsyncMock(
                return_value=SimpleNamespace(retired=0, complete=True, failed_passage_ids=[])
            ),
        ),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.delete_project_record", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.log_audit_event", AsyncMock()),
    ):
        await delete_entity(
            entity_id=existing.id,
            request=_request(),
            org=_org(),
            ctx=ctx,
            content_session=None,
            expected_revision=expected_revision,
            if_unshared=if_unshared,
        )
    return delete_mock, access


@pytest.mark.asyncio
async def test_delete_with_a_stale_expected_revision_is_a_conflict_and_deletes_nothing() -> None:
    ctx = _ctx()
    existing = _revisioned_decision(author=str(ctx.user.id), revision=4)

    with pytest.raises(HTTPException) as excinfo:
        await _delete_with_guard(existing, ctx, expected_revision=3, if_unshared=True)

    assert excinfo.value.status_code == 409


@pytest.mark.asyncio
async def test_a_refused_caller_learns_nothing_about_the_revision() -> None:
    ctx = _ctx()
    existing = _revisioned_decision(author="someone-else", revision=4)
    refused = AsyncMock(side_effect=HTTPException(status_code=404, detail="Entity not found"))

    with pytest.raises(HTTPException) as excinfo:
        await _delete_with_guard(existing, ctx, expected_revision=999, access=refused)

    assert excinfo.value.status_code == 404


@pytest.mark.asyncio
async def test_an_unshared_delete_ignores_the_rows_own_migration() -> None:
    ctx = _ctx()
    me = str(ctx.user.id)
    existing = _revisioned_decision(author=me, revision=4)
    sibling = _revisioned_decision(author=me, revision=1, uuid="task_sibling")

    delete_mock, _access = await _delete_with_guard(
        existing, ctx, expected_revision=4, if_unshared=True, linked=[sibling]
    )

    delete_mock.assert_awaited_once()


@pytest.mark.parametrize(
    ("author_is_caller", "guard", "unshared", "entity_type"),
    [
        (False, 4, True, EntityType.DECISION),
        (True, None, True, EntityType.DECISION),
        (True, 4, False, EntityType.DECISION),
        (True, 4, True, EntityType.DECISION),
        (True, 4, True, EntityType.PROJECT),
    ],
)
@pytest.mark.asyncio
async def test_every_delete_needs_a_maintainer(
    author_is_caller: bool, guard: int | None, unshared: bool, entity_type: Any
) -> None:
    ctx = _ctx()
    author = str(ctx.user.id) if author_is_caller else "someone-else"
    existing = _revisioned_decision(author=author, revision=4, entity_type=entity_type)

    _delete_mock, access = await _delete_with_guard(
        existing, ctx, expected_revision=guard, if_unshared=unshared
    )

    assert access.await_args.kwargs["required_role"] == ProjectRole.MAINTAINER


def _teammate_task() -> Any:
    return _revisioned_decision(
        author="teammate", revision=1, uuid="task_teammate", entity_type=EntityType.TASK
    )


def _own_native_task(author: str) -> Any:
    return _revisioned_decision(
        author=author, revision=1, uuid="task_native", entity_type=EntityType.TASK, migration=None
    )


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("teammate_link", "links to it"),
        ("own_native_link", "links to it"),
        ("other_migration_link", "links to it"),
        ("other_project_link", "links to it"),
        ("unrecorded_project_link", "links to it"),
    ],
)
@pytest.mark.asyncio
async def test_an_unshared_delete_refuses_a_row_someone_else_depends_on(
    case: str, reason: str
) -> None:
    ctx = _ctx()
    me = str(ctx.user.id)
    existing = _revisioned_decision(author=me, revision=4)
    linked = {
        "teammate_link": [_teammate_task()],
        "own_native_link": [_own_native_task(me)],
        "other_migration_link": [
            _revisioned_decision(
                author=me,
                revision=1,
                uuid="task_other_source",
                migration={**_MIGRATION, "origin_org": "org-elsewhere"},
            )
        ],
        # The same personal org, another of its projects: another migration.
        "other_project_link": [
            _revisioned_decision(
                author=me,
                revision=1,
                uuid="task_other_project",
                migration={**_MIGRATION, "origin_project": "project_elsewhere"},
            )
        ],
        # Migrated before the source project was recorded: no migration claims it.
        "unrecorded_project_link": [
            _revisioned_decision(
                author=me,
                revision=1,
                uuid="task_unrecorded",
                migration={"tool": "sibyl migrate to-team", "origin_org": "org-source"},
            )
        ],
    }[case]

    with pytest.raises(HTTPException) as excinfo:
        await _delete_with_guard(
            existing, ctx, expected_revision=4, if_unshared=True, linked=linked
        )

    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["error"] == "entity_shared"
    assert reason in excinfo.value.detail["message"]


@pytest.mark.asyncio
async def test_derived_rows_and_the_project_do_not_make_a_row_shared() -> None:
    ctx = _ctx()
    me = str(ctx.user.id)
    existing = _revisioned_decision(author=me, revision=4)
    project = _revisioned_decision(
        author="owner", revision=1, uuid="project_team", entity_type=EntityType.PROJECT
    )
    topic = _revisioned_decision(author="system", revision=1, uuid="topic_x", entity_type="topic")
    # A projected fact carries the author's principal; its category sits in metadata.
    fact = _revisioned_decision(author=me, revision=1, uuid="fact_x", migration=None)
    fact.metadata["category"] = "memory_fact_projection"

    delete_mock, _access = await _delete_with_guard(
        existing, ctx, expected_revision=4, if_unshared=True, linked=[project, topic, fact]
    )

    delete_mock.assert_awaited_once()


async def _deletable(existing: Any, ctx: Any, revision: int, linked: list[Any], access: Any = None):
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(return_value=existing), get_many=AsyncMock(return_value=linked)
        ),
        relationship_manager=SimpleNamespace(
            get_for_entity=AsyncMock(
                return_value=[
                    SimpleNamespace(source_id=r.id, target_id=existing.id) for r in linked
                ]
            )
        ),
    )
    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_mutations.verify_entity_project_access", access or AsyncMock()
        ),
        patch("sibyl.api.routes.entity_policy.require_entity_scope_visible", AsyncMock()),
    ):
        return await check_entity_deletable(
            entity_id=existing.id,
            org=_org(),
            ctx=ctx,
            content_session=None,
            expected_revision=revision,
        )


@pytest.mark.asyncio
async def test_deletable_answers_what_a_guarded_unshared_delete_would_do() -> None:
    ctx = _ctx()
    me = str(ctx.user.id)
    existing = _revisioned_decision(author=me, revision=4)

    assert await _deletable(existing, ctx, 4, []) == {"deletable": True, "notes": 0}
    shared = await _deletable(existing, ctx, 4, [_teammate_task()])
    assert shared["deletable"] is False
    assert shared["error"] == "entity_shared"
    stale = await _deletable(existing, ctx, 3, [])
    assert stale["deletable"] is False
    assert stale["error"] == "revision_conflict"


@pytest.mark.asyncio
async def test_deletable_keeps_access_refusals_as_errors() -> None:
    ctx = _ctx()
    existing = _revisioned_decision(author="someone-else", revision=4)
    refused = AsyncMock(side_effect=HTTPException(status_code=403, detail="Forbidden"))

    with pytest.raises(HTTPException) as excinfo:
        await _deletable(existing, ctx, 999, [], access=refused)

    assert excinfo.value.status_code == 403


@pytest.mark.asyncio
async def test_rows_this_one_links_to_do_not_make_it_shared() -> None:
    """Deleting a row takes its own outgoing links with it and harms nothing they point at."""
    ctx = _ctx()
    me = str(ctx.user.id)
    existing = _revisioned_decision(author=me, revision=4, entity_type=EntityType.TASK)

    delete_mock, _access = await _delete_with_guard(
        existing, ctx, expected_revision=4, if_unshared=True, outgoing=[_teammate_task()]
    )

    delete_mock.assert_awaited_once()


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.asyncio
async def test_a_synchronous_create_refuses_a_missing_epic(sync: bool) -> None:
    entity = EntityCreate(
        name="Filed under nothing",
        content="c",
        entity_type=EntityType.TASK,
        metadata={"project_id": "project-1", "epic_id": "epic-gone"},
    )
    add_result = SimpleNamespace(success=True, id="task_new", message="queued")
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=AsyncMock(return_value=None)))

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)) as add,
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        call = create_entity(
            request=_request(),
            entity=entity,
            org=_org(),
            ctx=_ctx(),
            content_session=None,
            sync=sync,
        )
        if sync:
            with pytest.raises(HTTPException) as excinfo:
                await call
            assert excinfo.value.status_code == 404
        else:
            await call

    assert add.await_count == (0 if sync else 1)


@pytest.mark.asyncio
async def test_a_synchronous_create_refuses_an_epic_of_another_project() -> None:
    epic = SimpleNamespace(
        id="epic-2", entity_type=EntityType.EPIC, metadata={"project_id": "project-2"}
    )
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=AsyncMock(return_value=epic)))

    with (
        patch("sibyl_core.tools.core.add", AsyncMock()) as add,
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.api.routes.entity_mutations.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1", "project-2"}),
        ),
        pytest.raises(HTTPException) as refused,
    ):
        await create_entity(
            request=_request(),
            entity=EntityCreate(
                name="Filed under a stranger",
                content="c",
                entity_type=EntityType.TASK,
                metadata={"project_id": "project-1", "epic_id": "epic-2"},
            ),
            org=_org(),
            ctx=_ctx(),
            content_session=None,
            sync=True,
        )

    assert refused.value.status_code == 400
    assert refused.value.detail == "Epic epic-2 belongs to another project"
    add.assert_not_awaited()
