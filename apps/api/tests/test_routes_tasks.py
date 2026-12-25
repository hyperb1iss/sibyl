"""Tests for task workflow routes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException

from sibyl.api.idempotency import idempotency_request_hash, replay_idempotent_response
from sibyl.api.routes.tasks import (
    CompleteTaskRequest,
    CreateNoteRequest,
    CreateTaskRequest,
    TaskActionResponse,
    UpdateTaskRequest,
    complete_task,
    create_note,
    create_task,
    list_notes,
    update_task,
)
from sibyl.auth.context import AuthContext
from sibyl.persistence.content_common import ApiIdempotencyRecord
from sibyl.services.work_item_workflow import WorkItemAction, WorkItemTransition
from sibyl_core.auth import (
    AuthOrganization,
    AuthUser,
    MemoryPolicyContext,
    OrganizationRole,
    ProjectRole,
)
from sibyl_core.errors import RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import Note, Task, TaskPriority, TaskStatus
from tests.harness.auth import stub_auth_context


def _request(*, idempotency_key: str | None = None) -> MagicMock:
    request = MagicMock()
    request.headers = {}
    if idempotency_key:
        request.headers["Idempotency-Key"] = idempotency_key
    return request


@pytest.mark.asyncio
async def test_create_task_requires_registered_project_before_runtime() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    verify_access = AsyncMock(
        side_effect=HTTPException(status_code=404, detail="Project not found")
    )
    runtime = AsyncMock()

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", verify_access),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", runtime),
        pytest.raises(HTTPException) as exc,
    ):
        await create_task(
            http_request=_request(),
            request=CreateTaskRequest(title="Scoped task", project_id="project_missing"),
            org=org,
            user=user,
            auth=auth,
        )

    assert exc.value.status_code == 404
    verify_access.assert_awaited_once_with(
        None,
        auth,
        "project_missing",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    runtime.assert_not_awaited()


def _bulk_relationship_manager(*, skip: set[str] | None = None) -> SimpleNamespace:
    """A relationship manager whose bulk write records one batch per call."""
    batches: list[list] = []

    async def create_direct_bulk(relationships, *, generate_embeddings: bool = False):
        batch = list(relationships)
        batches.append(batch)
        return [
            relationship.id
            for relationship in batch
            if relationship.target_id not in (skip or set())
        ]

    return SimpleNamespace(
        create_direct_bulk=AsyncMock(side_effect=create_direct_bulk),
        batches=batches,
    )


@pytest.mark.asyncio
async def test_create_task_writes_all_relationships_in_one_bulk_call() -> None:
    """Project, epic and every dependency edge land in a single bulk write.

    Per-edge create cost two endpoint reads, a transaction and an embedding
    call each; five edges were twenty round trips. One bulk write resolves
    every endpoint once and embeds the batch once.
    """
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    relationship_manager = _bulk_relationship_manager()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(
                return_value=SimpleNamespace(
                    entity_type=EntityType.EPIC, metadata={"status": "planning"}
                )
            ),
            create_direct=AsyncMock(return_value="task-123"),
        ),
        relationship_manager=relationship_manager,
    )

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.policy.verify_epic", AsyncMock()),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
    ):
        response = await create_task(
            http_request=_request(),
            request=CreateTaskRequest(
                title="Bulk task",
                project_id="project-1",
                epic_id="epic-1",
                depends_on=["task-a", "task-b", "task-c"],
            ),
            org=org,
            user=user,
            auth=auth,
        )

    task = runtime.entity_manager.create_direct.await_args.args[0]
    assert response.task_id == task.id
    relationship_manager.create_direct_bulk.assert_awaited_once()
    assert relationship_manager.create_direct_bulk.await_args.kwargs == {
        "generate_embeddings": True
    }
    assert [relationship.target_id for relationship in relationship_manager.batches[0]] == [
        "project-1",
        "epic-1",
        "task-a",
        "task-b",
        "task-c",
    ]


@pytest.mark.asyncio
async def test_create_task_reports_a_dependency_the_bulk_write_could_not_resolve() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(create_direct=AsyncMock(return_value="task-123")),
        relationship_manager=_bulk_relationship_manager(skip={"task-missing"}),
    )

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
        pytest.raises(HTTPException) as exc,
    ):
        await create_task(
            http_request=_request(),
            request=CreateTaskRequest(
                title="Dangling task",
                project_id="project-1",
                depends_on=["task-a", "task-missing"],
            ),
            org=org,
            user=user,
            auth=auth,
        )

    assert exc.value.status_code == 404
    assert "task-missing" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_update_task_sync_writes_new_dependencies_in_one_bulk_call() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    updated = SimpleNamespace(name="Task", metadata={})
    relationship_manager = _bulk_relationship_manager()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(update=AsyncMock(return_value=updated)),
        relationship_manager=relationship_manager,
    )

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
    ):
        response = await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(add_depends_on=["task-a", "task-b"]),
            sync=True,
            org=org,
            user=user,
            auth=auth,
        )

    assert response.success is True
    relationship_manager.create_direct_bulk.assert_awaited_once()
    assert [relationship.target_id for relationship in relationship_manager.batches[0]] == [
        "task-a",
        "task-b",
    ]


@pytest.mark.asyncio
async def test_create_task_returns_404_when_native_epic_lookup_misses() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = stub_auth_context()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(
            get=AsyncMock(side_effect=KeyError("epic-missing")),
            create_direct=AsyncMock(),
        ),
        relationship_manager=_bulk_relationship_manager(),
    )

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        pytest.raises(HTTPException) as exc,
    ):
        await create_task(
            http_request=_request(),
            request=CreateTaskRequest(
                title="Missing epic task",
                project_id="project-1",
                epic_id="epic-missing",
            ),
            org=org,
            user=user,
            auth=auth,
        )

    assert exc.value.status_code == 404
    assert exc.value.detail == "Epic not found: epic-missing"
    runtime.entity_manager.create_direct.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_task_replays_saved_idempotent_response() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    request = CreateTaskRequest(title="Replay task", project_id="project-1")
    payload = {"body": request.model_dump(mode="json")}
    record = ApiIdempotencyRecord(
        organization_id=org.id,
        principal_id=str(user.id),
        idempotency_key="idem-task",
        method="POST",
        path="/tasks",
        request_hash=idempotency_request_hash(payload),
        response_status_code=200,
        response_body={
            "success": True,
            "action": "create",
            "task_id": "task_saved",
            "message": "Task created successfully",
            "data": {"project_id": "project-1"},
        },
    )

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
            AsyncMock(return_value=(record, False)),
        ),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock()) as runtime,
    ):
        response = await create_task(
            http_request=_request(idempotency_key="idem-task"),
            request=request,
            org=org,
            user=user,
            auth=auth,
        )

    assert response.task_id == "task_saved"
    runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_task_rejects_idempotency_key_payload_mismatch() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    record = ApiIdempotencyRecord(
        organization_id=org.id,
        principal_id=str(user.id),
        idempotency_key="idem-task",
        method="POST",
        path="/tasks",
        request_hash="different-request",
        response_status_code=200,
        response_body={
            "success": True,
            "action": "create",
            "task_id": "task_saved",
            "message": "Task created successfully",
        },
    )

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
            AsyncMock(return_value=(record, False)),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await create_task(
            http_request=_request(idempotency_key="idem-task"),
            request=CreateTaskRequest(title="Different task", project_id="project-1"),
            org=org,
            user=user,
            auth=auth,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("mirrors_source_status", [False, True])
async def test_task_update_receipts_stored_before_the_mirror_flag_still_replay(
    mirrors_source_status: bool,
) -> None:
    """A receipt hashed before mirrors_source_status existed matches an unflagged write."""
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    pre_flag_body = {
        key: value
        for key, value in UpdateTaskRequest(status=TaskStatus.DONE, expected_revision=3)
        .model_dump(mode="json")
        .items()
        if key != "mirrors_source_status"
    }
    record = ApiIdempotencyRecord(
        organization_id=org.id,
        principal_id=str(user.id),
        idempotency_key="idem-update",
        method="PATCH",
        path="/tasks/task_saved",
        request_hash=idempotency_request_hash({"body": pre_flag_body, "sync": True}),
        response_status_code=200,
        response_body={
            "success": True,
            "action": "update",
            "task_id": "task_saved",
            "message": "Task updated",
        },
    )
    request = UpdateTaskRequest(
        status=TaskStatus.DONE,
        expected_revision=3,
        mirrors_source_status=mirrors_source_status,
    )

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch(
            "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
            AsyncMock(return_value=(record, False)),
        ),
    ):
        call = update_task(
            task_id="task_saved",
            request=request,
            http_request=_request(idempotency_key="idem-update"),
            sync=True,
            replay_interrupted=True,
            org=org,
            user=user,
            auth=SimpleNamespace(),
        )
        if mirrors_source_status:
            # A flagged write is a different request from the one stored.
            with pytest.raises(HTTPException) as exc:
                await call
            assert exc.value.status_code == 409
        else:
            replayed = await call
            assert replayed.task_id == "task_saved"


@pytest.mark.asyncio
async def test_idempotency_replay_marks_mutation_receipt() -> None:
    org_id = UUID("00000000-0000-0000-0000-000000000111")
    payload = {"body": {"expected_revision": 1}}
    record = ApiIdempotencyRecord(
        organization_id=org_id,
        principal_id="user-1",
        idempotency_key="idem-replay",
        method="POST",
        path="/tasks/task-1/start",
        request_hash=idempotency_request_hash(payload),
        response_status_code=200,
        response_body={
            "success": True,
            "action": "start_task",
            "task_id": "task-1",
            "message": "Task started",
            "data": {"status": "doing", "revision": 2},
            "mutation_receipt": {
                "operation_id": "idem-replay",
                "applied": True,
                "revision": 2,
                "affected_records": ["entity:task-1"],
                "idempotency_key": "idem-replay",
                "replayed": False,
            },
        },
    )

    with patch(
        "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
        AsyncMock(return_value=(record, False)),
    ):
        response = await replay_idempotent_response(
            _request(idempotency_key="idem-replay"),
            organization_id=org_id,
            principal_id="user-1",
            method="POST",
            path="/tasks/task-1/start",
            payload=payload,
            response_model=TaskActionResponse,
            content_session=None,
        )

    assert response is not None
    assert response.mutation_receipt is not None
    assert response.mutation_receipt.replayed is True


@pytest.mark.asyncio
async def test_update_task_sync_allows_title_description_with_actor_attribution() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    updated = SimpleNamespace(name="Renamed task", metadata={})
    entity_manager = SimpleNamespace(update=AsyncMock(return_value=updated))
    runtime = SimpleNamespace(entity_manager=entity_manager, relationship_manager=None)

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
    ):
        response = await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(title="Renamed task", description="Updated body"),
            sync=True,
            org=org,
            user=user,
            auth=auth,
        )

    assert response.success is True
    entity_manager.update.assert_awaited_once_with(
        "task-123",
        {
            "modified_by": str(user.id),
            "name": "Renamed task",
            "description": "Updated body",
        },
    )


@pytest.mark.asyncio
async def test_queued_status_edit_leaves_the_completion_to_the_locked_job() -> None:
    """The request reads nothing to decide a completion: the job does, under the lock."""
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    enqueue = AsyncMock(return_value="job-123")

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.jobs.queue.enqueue_update_task", enqueue),
    ):
        await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(status=TaskStatus.DONE),
            sync=False,
            org=org,
            user=user,
            auth=SimpleNamespace(),
        )

    update_data = enqueue.await_args.args[1]
    assert update_data == {"modified_by": str(user.id), "status": TaskStatus.DONE}


@pytest.mark.asyncio
async def test_a_guarded_update_answers_a_conflict_instead_of_queueing() -> None:
    """A queued write has nobody to tell that its expected_revision was stale."""
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    enqueue = AsyncMock(return_value="job-123")
    entity_manager = SimpleNamespace(
        update=AsyncMock(side_effect=RevisionConflictError("task-123", 1, 4))
    )
    runtime = SimpleNamespace(entity_manager=entity_manager, relationship_manager=None)

    @asynccontextmanager
    async def held_lock(*_args, **_kwargs):
        yield "token"

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.entity_lock", held_lock),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.jobs.queue.enqueue_update_task", enqueue),
        pytest.raises(HTTPException) as exc,
    ):
        await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(priority=TaskPriority.HIGH, expected_revision=1),
            sync=False,
            org=org,
            user=user,
            auth=SimpleNamespace(),
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["error"] == "revision_conflict"
    assert exc.value.detail["details"] == {"expected": "1", "actual": "4"}
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "mirrors", "outcome"),
    [
        ({"status": "doing"}, False, "stamped"),
        ({"status": "done", "completed_by": "alice"}, False, "untouched"),
        # A CLI `sibyl task update --status done` on a carried task credits the editor.
        ({"status": "doing", "migration": {"tool": "sibyl migrate to-team"}}, False, "stamped"),
        # The migration's own mirror write credits nobody.
        ({"status": "doing", "migration": {"tool": "sibyl migrate to-team"}}, True, "cleared"),
        # The mark is ignored on a task the migration never carried.
        ({"status": "doing"}, True, "stamped"),
    ],
)
async def test_sync_status_edit_decides_the_completion_under_the_lock(
    stored: dict, mirrors: bool, outcome: str
) -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    held: list[bool] = []
    entity_manager = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(metadata=stored)),
        update=AsyncMock(return_value=SimpleNamespace(name="Task", metadata={}, revision=2)),
    )
    runtime = SimpleNamespace(entity_manager=entity_manager, relationship_manager=None)

    @asynccontextmanager
    async def lock(*_args, **_kwargs):
        held.append(True)
        yield "token"
        held.append(False)

    async def read_inside_lock(task_id: str):
        assert held == [True], "the completion must be decided while the lock is held"
        return SimpleNamespace(metadata=stored)

    entity_manager.get.side_effect = read_inside_lock
    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.entity_lock", lock),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
    ):
        await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(status=TaskStatus.DONE, mirrors_source_status=mirrors),
            sync=True,
            org=org,
            user=user,
            auth=SimpleNamespace(),
        )

    written = entity_manager.update.await_args.args[1]
    if outcome == "stamped":
        assert written["completed_by"] == str(user.id)
        assert written["completed_at"] is not None
    elif outcome == "cleared":
        assert written["completed_by"] is None
        assert written["completed_at"] is None
    else:
        assert "completed_by" not in written
        assert "completed_at" not in written


@pytest.mark.asyncio
async def test_the_mirror_mark_is_refused_on_a_queued_update() -> None:
    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        pytest.raises(HTTPException) as refused,
    ):
        await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(status=TaskStatus.DONE, mirrors_source_status=True),
            sync=False,
            org=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111")),
            user=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222")),
            auth=SimpleNamespace(),
        )
    assert refused.value.status_code == 422


@pytest.mark.asyncio
async def test_update_task_async_allows_dependency_only_update() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    enqueue = AsyncMock(return_value="job-123")

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.jobs.queue.enqueue_update_task", enqueue),
    ):
        response = await update_task(
            task_id="task-123",
            request=UpdateTaskRequest(add_depends_on=["task-dep"]),
            sync=False,
            org=org,
            user=user,
            auth=auth,
        )

    assert response.success is True
    enqueue.assert_awaited_once_with(
        "task-123",
        {"modified_by": str(user.id)},
        str(org.id),
        epic_id=None,
        new_status=None,
        add_depends_on=["task-dep"],
        remove_depends_on=[],
    )


@pytest.mark.asyncio
async def test_create_task_saves_idempotent_response_after_success() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
    auth = SimpleNamespace()
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(create_direct=AsyncMock(return_value="task-123")),
        relationship_manager=_bulk_relationship_manager(),
    )
    save_record = AsyncMock(side_effect=lambda _session, *, record: record)

    with (
        patch("sibyl.api.routes.tasks.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
            AsyncMock(side_effect=lambda _session, *, record: (record, True)),
        ),
        patch(
            "sibyl.api.idempotency.content_runtime.complete_api_idempotency_record",
            save_record,
        ),
        patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
    ):
        response = await create_task(
            http_request=_request(idempotency_key="idem-task"),
            request=CreateTaskRequest(title="Saved task", project_id="project-1"),
            org=org,
            user=user,
            auth=auth,
        )

    planned, saved = [call.kwargs["record"] for call in save_record.await_args_list]
    assert planned.response_body == {"task_id": response.task_id}
    assert saved.organization_id == org.id
    assert saved.principal_id == str(user.id)
    assert saved.idempotency_key == "idem-task"
    assert saved.method == "POST"
    assert saved.path == "/tasks"
    assert saved.response_body["task_id"] == response.task_id


class TestCompleteTaskRoute:
    @pytest.mark.asyncio
    async def test_complete_task_enqueues_episode_and_procedure_jobs(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        auth = SimpleNamespace(
            user_id="user-1",
            api_key_memory_scope_keys=None,
            to_memory_policy_context=MagicMock(
                side_effect=lambda **kwargs: MemoryPolicyContext(
                    actor_user_id="user-1",
                    organization_id=str(org.id),
                    organization_role=OrganizationRole.MEMBER,
                    **kwargs,
                )
            ),
        )
        request = CompleteTaskRequest(
            actual_hours=2.5,
            learnings="Capture the pattern",
            expected_revision=1,
        )
        transition_result = WorkItemTransition(
            action=WorkItemAction.COMPLETE_TASK,
            item_id="task-123",
            entity_type=EntityType.TASK,
            status="done",
            name="Ship the thing",
            revision=2,
            fields={"learnings": "Capture the pattern"},
            task_data={"id": "task-123", "title": "Ship the thing"},
        )
        transition = AsyncMock(return_value=transition_result)
        episode_enqueue = AsyncMock(return_value="learning_episode:task-123")
        procedure_enqueue = AsyncMock(return_value="learning_procedure:task-123")
        save_record = AsyncMock(side_effect=lambda _session, *, record: record)

        with (
            patch(
                "sibyl.api.routes.tasks._verify_task_access",
                AsyncMock(return_value=SimpleNamespace(metadata={}, project_id="proj-1")),
            ),
            patch(
                "sibyl.api.routes.tasks.list_accessible_project_graph_ids",
                AsyncMock(return_value={"proj-1", "proj-2"}),
            ),
            patch("sibyl.api.routes.tasks.transition_work_item", transition),
            patch("sibyl.jobs.queue.enqueue_create_learning_episode", episode_enqueue),
            patch("sibyl.jobs.queue.enqueue_create_learning_procedure", procedure_enqueue),
            patch(
                "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
                AsyncMock(side_effect=lambda _session, *, record: (record, True)),
            ),
            patch(
                "sibyl.api.idempotency.content_runtime.complete_api_idempotency_record",
                save_record,
            ),
        ):
            response = await complete_task(
                "task-123",
                http_request=_request(idempotency_key="idem-complete"),
                org=org,
                auth=auth,
                request=request,
            )

        transition.assert_awaited_once_with(
            str(org.id),
            "task-123",
            WorkItemAction.COMPLETE_TASK,
            payload={"actual_hours": 2.5, "learnings": "Capture the pattern"},
            actor_id="user-1",
            expected_revision=1,
        )
        auth.to_memory_policy_context.assert_called_once_with(
            memory_space="project",
            scope_key="proj-1",
            project_id="proj-1",
            accessible_projects={"proj-1", "proj-2"},
            source_surface="task_learning_job",
        )
        episode_enqueue.assert_awaited_once_with(
            {"id": "task-123", "title": "Ship the thing"},
            str(org.id),
            policy_context={
                "actor_user_id": "user-1",
                "organization_id": str(org.id),
                "organization_role": "member",
                "is_global_admin": False,
                "accessible_projects": ["proj-1", "proj-2"],
                "accessible_teams": None,
                "accessible_delegations": None,
                "delegated_authority": None,
                "agent_id": None,
                "project_id": "proj-1",
                "memory_space": "project",
                "scope_key": "proj-1",
                "source_surface": "task_learning_job",
            },
        )
        procedure_enqueue.assert_awaited_once_with(
            {"id": "task-123", "title": "Ship the thing"},
            str(org.id),
            policy_context={
                "actor_user_id": "user-1",
                "organization_id": str(org.id),
                "organization_role": "member",
                "is_global_admin": False,
                "accessible_projects": ["proj-1", "proj-2"],
                "accessible_teams": None,
                "accessible_delegations": None,
                "delegated_authority": None,
                "agent_id": None,
                "project_id": "proj-1",
                "memory_space": "project",
                "scope_key": "proj-1",
                "source_surface": "task_learning_job",
            },
        )
        assert response.action == "complete_task"
        assert response.data["status"] == "done"
        assert response.mutation_receipt is not None
        assert response.mutation_receipt.applied is True
        assert response.mutation_receipt.revision == 2
        assert response.mutation_receipt.idempotency_key == "idem-complete"
        assert response.mutation_receipt.affected_records == ["entity:task-123"]
        noted, saved = [call.kwargs["record"] for call in save_record.await_args_list]
        assert noted.response_body["transition"]["revision"] == 2
        assert saved.path == "/tasks/task-123/complete"
        assert saved.response_body["mutation_receipt"]["revision"] == 2
        assert saved.response_body["action"] == "complete_task"

    @pytest.mark.asyncio
    async def test_complete_task_records_cited_memories(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        auth = SimpleNamespace(
            user_id="user-1",
            accessible_teams=frozenset(),
            accessible_delegations=frozenset(),
            api_key_memory_scope_keys=None,
            to_memory_policy_context=MagicMock(
                side_effect=lambda **kwargs: MemoryPolicyContext(
                    actor_user_id="user-1",
                    organization_id=str(org.id),
                    organization_role=OrganizationRole.MEMBER,
                    **kwargs,
                )
            ),
        )
        request = CompleteTaskRequest(cited_ids=["decision-1", "raw_memory:raw-1"])
        transition_result = WorkItemTransition(
            action=WorkItemAction.COMPLETE_TASK,
            item_id="task-123",
            entity_type=EntityType.TASK,
            status="done",
            name="Ship the thing",
            fields={},
            task_data={"id": "task-123", "title": "Ship the thing", "project_id": "proj-1"},
        )
        transition = AsyncMock(return_value=transition_result)
        record_citations = AsyncMock(
            return_value={
                "cited_count": 2,
                "coverage_complete": True,
                "stamped_count": 2,
            }
        )

        with (
            patch(
                "sibyl.api.routes.tasks._verify_task_access",
                AsyncMock(return_value=SimpleNamespace(metadata={}, project_id="proj-1")),
            ),
            patch(
                "sibyl.api.routes.tasks.list_accessible_project_graph_ids",
                AsyncMock(return_value={"proj-1"}),
            ),
            patch("sibyl.api.routes.tasks.transition_work_item", transition),
            patch(
                "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
                AsyncMock(side_effect=lambda _session, *, record: (record, True)),
            ),
            patch(
                "sibyl.api.idempotency.content_runtime.complete_api_idempotency_record",
                AsyncMock(),
            ),
            patch(
                "sibyl_core.tools.usage_citation.record_cited_item_usages",
                record_citations,
            ),
        ):
            response = await complete_task(
                "task-123",
                http_request=_request(),
                org=org,
                auth=auth,
                request=request,
            )

        record_citations.assert_awaited_once_with(
            ["decision-1", "raw_memory:raw-1"],
            organization_id=str(org.id),
            principal_id="user-1",
            project_id="proj-1",
            source_surface="task_complete",
            accessible_projects={"proj-1"},
            accessible_teams=frozenset(),
            accessible_delegations=frozenset(),
            allowed_memory_scope_keys=None,
            request_metadata={
                "actual_hours": None,
                "has_learnings": False,
                "task_id": "task-123",
            },
        )
        assert response.data["citation_usage"]["stamped_count"] == 2

    @pytest.mark.asyncio
    async def test_complete_task_replays_saved_idempotent_response(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        auth = SimpleNamespace(user_id="user-1", api_key_memory_scope_keys=None)
        request = CompleteTaskRequest(actual_hours=2.5, learnings="Already captured")
        payload = {"body": request.model_dump(mode="json")}
        record = ApiIdempotencyRecord(
            organization_id=org.id,
            principal_id="user-1",
            idempotency_key="idem-complete",
            method="POST",
            path="/tasks/task-123/complete",
            request_hash=idempotency_request_hash(payload),
            response_status_code=200,
            response_body={
                "success": True,
                "action": "complete_task",
                "task_id": "task-123",
                "message": "Task completed with learnings captured",
                "data": {"status": "done", "learnings": "Already captured"},
            },
        )

        with (
            patch(
                "sibyl.api.routes.tasks._verify_task_access",
                AsyncMock(return_value=SimpleNamespace(metadata={}, project_id="proj-1")),
            ),
            patch(
                "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
                AsyncMock(return_value=(record, False)),
            ),
            patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock()) as runtime,
        ):
            response = await complete_task(
                "task-123",
                http_request=_request(idempotency_key="idem-complete"),
                org=org,
                auth=auth,
                request=request,
            )

        assert response.task_id == "task-123"
        assert response.message == "Task completed with learnings captured"
        runtime.assert_not_awaited()


class TestNotesRoute:
    @pytest.mark.asyncio
    async def test_create_note_replays_saved_idempotent_response(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
        auth = SimpleNamespace()
        request = CreateNoteRequest(content="Already saved")
        payload = {"body": request.model_dump(mode="json")}
        record = ApiIdempotencyRecord(
            organization_id=org.id,
            principal_id=str(user.id),
            idempotency_key="idem-note",
            method="POST",
            path="/tasks/task-123/notes",
            request_hash=idempotency_request_hash(payload),
            response_status_code=200,
            response_body={
                "id": "note_saved",
                "task_id": "task-123",
                "content": "Already saved",
                "author_type": "user",
                "author_name": "",
                "created_at": "2026-05-15T00:00:00+00:00",
                "status": None,
            },
        )

        with (
            patch(
                "sibyl.api.routes.tasks._verify_task_access",
                AsyncMock(return_value=SimpleNamespace(metadata={}, project_id="proj-1")),
            ),
            patch(
                "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
                AsyncMock(return_value=(record, False)),
            ),
            patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock()) as runtime,
        ):
            response = await create_note(
                "task-123",
                http_request=_request(idempotency_key="idem-note"),
                request=request,
                org=org,
                user=user,
                auth=auth,
            )

        assert response.id == "note_saved"
        assert response.content == "Already saved"
        runtime.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_note_saves_idempotent_response_after_success(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        user = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222"))
        auth = SimpleNamespace()
        manager = SimpleNamespace(
            get=AsyncMock(return_value=Task(id="task-123", title="Task", project_id="proj-1")),
            create_direct_if_absent=AsyncMock(side_effect=lambda note, **_: (note, True)),
        )
        runtime = SimpleNamespace(
            entity_manager=manager,
            relationship_manager=SimpleNamespace(create=AsyncMock(return_value="rel-123")),
        )
        save_record = AsyncMock(side_effect=lambda _session, *, record: record)

        with (
            patch(
                "sibyl.api.routes.tasks._verify_task_access",
                AsyncMock(return_value=SimpleNamespace(metadata={}, project_id="proj-1")),
            ),
            patch("sibyl.jobs.pending.is_pending", AsyncMock(return_value=False)),
            patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
            patch(
                "sibyl.api.idempotency.content_runtime.reserve_api_idempotency_record",
                AsyncMock(side_effect=lambda _session, *, record: (record, True)),
            ),
            patch(
                "sibyl.api.idempotency.content_runtime.complete_api_idempotency_record",
                save_record,
            ),
            patch("sibyl.api.routes.tasks.broadcast_event", AsyncMock()),
        ):
            response = await create_note(
                "task-123",
                http_request=_request(idempotency_key="idem-note"),
                request=CreateNoteRequest(content="Save me"),
                org=org,
                user=user,
                auth=auth,
            )

        assert response.task_id == "task-123"
        assert response.content == "Save me"
        manager.create_direct_if_absent.assert_awaited_once()
        runtime.relationship_manager.create.assert_awaited_once()
        planned, saved = [call.kwargs["record"] for call in save_record.await_args_list]
        assert planned.response_body["note_id"] == response.id
        assert saved.organization_id == org.id
        assert saved.principal_id == str(user.id)
        assert saved.idempotency_key == "idem-note"
        assert saved.path == "/tasks/task-123/notes"
        assert saved.response_body["content"] == "Save me"

    @pytest.mark.asyncio
    async def test_list_notes_shows_each_reader_only_what_they_may_read(self) -> None:
        org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
        ada, ben = str(UUID(int=1)), str(UUID(int=2))
        task = Task(id="task-123", title="Rotate the keys", project_id="project_a")
        private = {"memory_scope": "private", "principal_id": ada, "project_id": "project_a"}
        manager = MagicMock()
        manager.get = AsyncMock()
        manager.get_notes_for_task = AsyncMock(
            return_value=[
                Note(id=text, name=text, task_id=task.id, content=text, metadata=audience)
                for text, audience in [
                    ("only for Ada", private),
                    ("newest", {"project_id": "project_a"}),
                    ("in a project neither is in", {"project_id": "project_b"}),
                    ("oldest", {"project_id": "project_a"}),
                ]
            ]
        )
        runtime = SimpleNamespace(entity_manager=manager)

        async def listed(user_id: str, limit: int = 50) -> list[str]:
            auth = AuthContext(
                user=AuthUser(id=UUID(user_id), email="someone@example.com"),
                organization=AuthOrganization(id=org.id, name="Org", slug="org"),
                org_role=OrganizationRole.MEMBER,
                scopes=frozenset(),
            )
            response = await list_notes(task.id, limit=limit, org=org, auth=auth)
            assert response.count == len(response.notes)
            return [note.content for note in response.notes]

        with (
            patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock(return_value=task)),
            patch("sibyl.api.routes.tasks.get_task_graph_runtime", AsyncMock(return_value=runtime)),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value={"project_a"}),
            ),
        ):
            assert await listed(ada) == ["only for Ada", "newest", "oldest"]
            assert await listed(ben) == ["newest", "oldest"]
            assert await listed(ben, limit=1) == ["newest"]

        manager.get.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_task_update_lock_contention_has_retryable_code(raises) -> None:
    from contextlib import asynccontextmanager

    from fastapi import HTTPException

    from sibyl.api.errors import http_exception_payload
    from sibyl.locks import LockAcquisitionError

    @asynccontextmanager
    async def unavailable(*_args, **_kwargs):
        if raises:
            raise LockAcquisitionError("task-1", "org-1")
        yield None

    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch("sibyl.api.routes.tasks.entity_lock", unavailable),
        pytest.raises(HTTPException) as exc,
    ):
        await update_task(
            task_id="task-1",
            request=UpdateTaskRequest(title="Renamed"),
            sync=True,
            org=SimpleNamespace(id="org-1"),
            user=SimpleNamespace(id="user-1"),
            auth=SimpleNamespace(),
        )
    assert exc.value.status_code == 409
    assert http_exception_payload(exc.value, "request-1")["error"] == "entity_locked"


async def _start_task_in_epic(entity_manager: SimpleNamespace, **patches: AsyncMock):
    """PATCH a task to doing with an idempotency key, as a client would."""
    saved = AsyncMock()
    with (
        patch("sibyl.api.routes.tasks._verify_task_access", AsyncMock()),
        patch(
            "sibyl.api.routes.tasks.get_task_graph_runtime",
            AsyncMock(
                return_value=SimpleNamespace(
                    entity_manager=entity_manager, relationship_manager=None
                )
            ),
        ),
        patch("sibyl.api.routes.tasks.replay_idempotent_response", AsyncMock(return_value=None)),
        patch("sibyl.api.routes.tasks.save_idempotent_response", saved),
        patch("sibyl.api.websocket._pubsub_enabled", True),
        patch("sibyl.api.pubsub.publish_event", patches.get("publish", AsyncMock())),
    ):
        response = await update_task.__wrapped__(
            task_id="task-1",
            http_request=_request(idempotency_key="start-1"),
            request=UpdateTaskRequest(status="doing"),
            sync=True,
            org=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111")),
            user=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222")),
            auth=SimpleNamespace(),
        )
    return response, saved


def _task_and_epic(epic_status: str, epic_update: object) -> SimpleNamespace:
    task = Entity(
        id="task-1",
        entity_type=EntityType.TASK,
        name="Task",
        metadata={"epic_id": "epic-1"},
        revision=2,
    )
    epic = Entity(
        id="epic-1", entity_type=EntityType.EPIC, name="Epic", metadata={"status": epic_status}
    )

    async def update(entity_id: str, _updates: dict, **_kwargs):
        if entity_id == "task-1":
            return task
        if isinstance(epic_update, Exception):
            raise epic_update
        return epic.model_copy(update=epic_update)

    return SimpleNamespace(
        get=AsyncMock(return_value=epic),
        update=AsyncMock(side_effect=update),
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [("planning", {"epic_id": "epic-1", "revision": 3}), ("in_progress", None)],
)
@pytest.mark.asyncio
async def test_an_epic_start_reports_the_epics_new_revision(
    status: str, expected: dict | None
) -> None:
    response, _ = await _start_task_in_epic(_task_and_epic(status, {"revision": 3}))

    assert response.data.get("epic_started") == expected


@pytest.mark.parametrize("fails", ["the announcement", "the epic start"])
@pytest.mark.asyncio
async def test_a_saved_update_answers_success_when_its_follow_up_fails(fails: str) -> None:
    broken = ConnectionError("redis is gone")
    response, saved = await _start_task_in_epic(
        _task_and_epic(
            "planning",
            broken if fails == "the epic start" else {"revision": 3},
        ),
        publish=AsyncMock(side_effect=broken if fails == "the announcement" else None),
    )

    assert response.success is True
    assert response.mutation_receipt.revision == 2
    # The receipt a retry with the same key replays instead of writing again.
    assert saved.await_args.kwargs["response"] is response
