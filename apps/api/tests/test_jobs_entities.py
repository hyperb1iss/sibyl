"""Tests for entity background jobs."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sibyl.jobs.entities import (
    backfill_entity_embeddings,
    create_entity,
    create_learning_episode,
    create_learning_procedure,
)
from sibyl_core.auth import MemoryPolicyContext, OrganizationRole
from sibyl_core.models.entities import (
    Entity,
    EntityType,
    Episode,
    Pattern,
    Procedure,
    Relationship,
    RelationshipType,
)
from sibyl_core.models.tasks import Note, Task, TaskStatus
from sibyl_core.services.graph_visibility import graph_row_read_allowed


@asynccontextmanager
async def _acquired_lock(*_args: object, **_kwargs: object):
    yield "lock-token"


def _embedding_manifest(
    *,
    state: str,
    content_hash: str = "hash-1",
) -> Entity:
    return Entity(
        id="artifact_operational_capture-1",
        entity_type=EntityType.ARTIFACT,
        name="Operational experience manifest",
        content="capture-1",
        metadata={
            "operational_source_id": "capture-1",
            "operational_schema_version": 1,
            "operational_content_hash": content_hash,
            "operational_projection_state": state,
            "project_id": "project-1",
            "expected_entity_ids": ["session-123"],
            "expected_relationship_ids": [],
        },
    )


def _as_stored(entity: Entity) -> Entity:
    return entity.model_copy(update={"observed_revision": 1})


def _queued(entity: Entity) -> dict[str, Any]:
    """The payload of a save: the row as the request stored it."""
    return {**entity.model_dump(mode="json"), "observed_revision": 1}


def _cut(*errors: str) -> SimpleNamespace:
    return SimpleNamespace(
        errors=errors, passages=0, relationships=0, created_passages=(), created_relationships=()
    )


@contextmanager
def _task_in_the_store(task: Task) -> Iterator[SimpleNamespace]:
    entity_manager = SimpleNamespace(get=AsyncMock(return_value=task), create_direct=AsyncMock())
    runtime = SimpleNamespace(entity_manager=entity_manager, relationship_manager=None)
    with patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)):
        yield entity_manager


def _policy_payload(project_id: str | None = "proj-1", org_id: str = "org-1") -> dict[str, object]:
    return MemoryPolicyContext(
        actor_user_id="user-1",
        organization_id=org_id,
        organization_role=OrganizationRole.MEMBER,
        accessible_projects={project_id} if project_id else set(),
        project_id=project_id,
        memory_space="project" if project_id else "private",
        scope_key=project_id,
        source_surface="task_complete",
    ).to_payload()


class TestCreateEntityJob:
    @pytest.mark.asyncio
    async def test_can_defer_entity_relationship_and_projection_embeddings(self) -> None:
        entity = Pattern(
            id="pattern-123",
            name="Lexical first",
            content="Persist text first and enrich vectors later.",
        )
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=_as_stored(entity))
        relationship_manager = MagicMock()
        relationship_manager.get_for_entity = AsyncMock(return_value=[SimpleNamespace(id="rel-1")])
        relationship_manager.create_direct_bulk = AsyncMock()
        relationship_manager.create = AsyncMock()
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )
        projection = SimpleNamespace(
            errors=(),
            extracted=0,
            projected_entities=0,
            relationships=0,
            projection_state="complete",
            created_projected_entities=(
                Entity(
                    id="topic-samsung-tv",
                    entity_type=EntityType.TOPIC,
                    name="Samsung TV",
                    content="Projected topic",
                ),
            ),
            created_projection_relationships=(
                Relationship(
                    id="rel-pattern-123-mentions-topic",
                    source_id="pattern-123",
                    target_id="topic-samsung-tv",
                    relationship_type=RelationshipType.MENTIONS,
                ),
            ),
        )
        extraction_enqueue = SimpleNamespace(
            status="skipped",
            reason="disabled",
            job_ids=[],
            queued_sources=0,
            skipped_sources=1,
        )

        with (
            patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
            patch(
                "sibyl.jobs.entities.project_memory_entity",
                AsyncMock(return_value=projection),
            ) as project_memory,
            patch(
                "sibyl.jobs.entities.reproject_entity_passages",
                AsyncMock(return_value=_cut()),
            ) as cut_passages,
            patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()) as broadcast,
            patch(
                "sibyl_core.tools.conflicts.find_similar_entities",
                AsyncMock(return_value=[]),
            ),
            patch(
                "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
                AsyncMock(return_value=extraction_enqueue),
            ),
            patch(
                "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
                AsyncMock(return_value="embed-pattern-123"),
            ) as enqueue_backfill,
        ):
            result = await create_entity(
                {},
                _queued(entity),
                "pattern",
                "org-1",
                relationships=[
                    {
                        "id": "rel-1",
                        "source_id": "pattern-123",
                        "target_id": "project-1",
                        "type": "BELONGS_TO",
                    },
                    {
                        "id": "rel-taken-back",
                        "source_id": "pattern-123",
                        "target_id": "project-2",
                        "type": "BELONGS_TO",
                    },
                ],
                generate_embeddings=False,
            )

        # Everybody connected to the organization gets the event, so it names no text.
        assert broadcast.await_args.args[1] == {"id": "pattern-123", "entity_type": "pattern"}
        assert result["entity_id"] == "pattern-123"
        assert result["relationships_created"] == 1
        # The request stored the row and its links, so the job writes neither.
        entity_manager.create_direct.assert_not_called()
        relationship_manager.create_direct_bulk.assert_not_awaited()
        relationship_manager.create.assert_not_awaited()
        for derive in (project_memory, cut_passages):
            assert derive.await_args.kwargs["generate_embeddings"] is False
        assert result["embedding_backfill_job_id"] == "embed-pattern-123"
        enqueue_backfill.assert_awaited_once()
        entities_payload, group_id = enqueue_backfill.await_args.args
        assert group_id == "org-1"
        assert entities_payload[0]["id"] == "pattern-123"
        assert entities_payload[1]["id"] == "topic-samsung-tv"
        assert {
            relationship["id"]
            for relationship in enqueue_backfill.await_args.kwargs["relationships"]
        } == {
            "rel-1",
            "rel-pattern-123-mentions-topic",
        }
        assert result["derived_work"]["memory_projection"]["status"] == "complete"
        assert result["derived_work"]["embedding_backfill"] == {
            "status": "queued",
            "job_ids": ["embed-pattern-123"],
            "queued_entities": 2,
            "queued_relationships": 2,
        }
        assert result["derived_work"]["memory_extraction"]["status"] == "skipped"
        assert result["derived_work"]["memory_extraction"]["reason"] == "disabled"

    @pytest.mark.asyncio
    async def test_reports_each_failed_derived_enqueue_with_recovery(self) -> None:
        entity = Episode(
            id="episode-123",
            name="Derived work truth",
            content="The parent persists even when every derived queue is down.",
        )
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=_as_stored(entity))
        relationship_manager = MagicMock()
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )
        projection = SimpleNamespace(
            errors=("projection failed",),
            extracted=1,
            projected_entities=0,
            relationships=0,
            projection_state="partial",
            created_projected_entities=(),
            created_projection_relationships=(),
        )

        with (
            patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
            patch(
                "sibyl.jobs.entities.project_memory_entity",
                AsyncMock(return_value=projection),
            ),
            patch(
                "sibyl.jobs.entities.reproject_entity_passages",
                AsyncMock(return_value=_cut()),
            ),
            patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
            patch(
                "sibyl_core.tools.conflicts.find_similar_entities",
                AsyncMock(return_value=[]),
            ),
            patch(
                "sibyl.jobs.queue.enqueue_entity_embedding_backfill",
                AsyncMock(side_effect=ConnectionError("embedding queue down")),
            ),
            patch(
                "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
                AsyncMock(side_effect=ConnectionError("extraction queue down")),
            ),
        ):
            result = await create_entity(
                {},
                _queued(entity),
                "episode",
                "org-1",
                generate_embeddings=False,
            )

        assert result["entity_id"] == entity.id
        assert set(result["derived_work"]) == {
            "memory_projection",
            "embedding_backfill",
            "memory_extraction",
        }
        for job, receipt in result["derived_work"].items():
            assert receipt["status"] == "failed"
            assert receipt["job_ids"] == []
            assert receipt["recovery"] == {
                "method": "POST",
                "endpoint": "/api/entities/bulk/requeue-background-jobs",
                "request": {"entity_ids": [entity.id], "jobs": [job]},
            }
        assert result["derived_work"]["embedding_backfill"]["error_type"] == ("ConnectionError")
        assert result["derived_work"]["memory_extraction"]["error_type"] == ("ConnectionError")


class TestBackfillEntityEmbeddingsJob:
    @pytest.mark.asyncio
    async def test_backfills_entity_and_relationship_embeddings(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type="session",
            name="Lexical session",
            content="Persisted before embeddings were available.",
        )
        relationship = Relationship(
            id="rel-session-project",
            source_id="session-123",
            target_id="project-1",
            relationship_type=RelationshipType.RELATED_TO,
        )
        entity_manager = MagicMock()
        entity_manager.backfill_embeddings_if_current = AsyncMock(return_value=["session-123"])
        relationship_manager = MagicMock()
        relationship_manager.create_direct_bulk = AsyncMock(return_value=["rel-session-project"])
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )

        with patch(
            "sibyl.jobs.entities.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                relationships=[relationship.model_dump(mode="json")],
            )

        assert result["entities"] == 1
        assert result["relationships"] == 1
        entity_manager.backfill_embeddings_if_current.assert_awaited_once()
        assert (
            relationship_manager.create_direct_bulk.await_args.kwargs["generate_embeddings"] is True
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "conflict_message",
        [
            (
                "Transaction conflict: Write conflict, retry the transaction. "
                "This transaction can be retried"
            ),
            "Transaction conflict: Resource busy. This transaction can be retried",
        ],
    )
    async def test_retries_surreal_write_conflicts(
        self,
        monkeypatch: pytest.MonkeyPatch,
        conflict_message: str,
    ) -> None:
        entity = Entity(
            id="session-123",
            entity_type="session",
            name="Lexical session",
            content="Persisted before embeddings were available.",
        )
        entity_manager = MagicMock()
        entity_manager.backfill_embeddings_if_current = AsyncMock(
            side_effect=[
                RuntimeError(conflict_message),
                ["session-123"],
            ]
        )
        relationship_manager = MagicMock()
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )
        sleep_calls: list[float] = []

        async def fake_sleep(delay_seconds: float) -> None:
            sleep_calls.append(delay_seconds)

        monkeypatch.setattr("sibyl.jobs.entities.asyncio.sleep", fake_sleep)

        with patch(
            "sibyl.jobs.entities.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
            )

        assert result["entities"] == 1
        assert entity_manager.backfill_embeddings_if_current.await_count == 2
        assert sleep_calls == [0.25]

    @pytest.mark.asyncio
    async def test_absent_entity_fails_the_backfill(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type="session",
            name="Stale session",
            content="Old content",
        )
        entity_manager = MagicMock()
        entity_manager.backfill_embeddings_if_current = AsyncMock(return_value=[])
        entity_manager.get_many = AsyncMock(return_value=[])
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with (
            patch(
                "sibyl.jobs.entities.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            pytest.raises(RuntimeError, match="missing current entities: session-123"),
        ):
            await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
            )
        entity_manager.get_many.assert_awaited_once_with(["session-123"])

    @pytest.mark.asyncio
    async def test_stale_but_present_entity_is_refreshed(self) -> None:
        stale = Entity(
            id="event-42",
            entity_type="event",
            name="Action at observation 42",
            content="Goal: g\nAction: click",
        )
        current_row = stale.model_copy(update={"content": "Goal: g\nAction: click\nAfter: /x"})
        embedded = Entity(
            id="session-123",
            entity_type="session",
            name="Lexical session",
            content="Persisted before embeddings were available.",
        )
        entity_manager = MagicMock()
        entity_manager.backfill_embeddings_if_current = AsyncMock(
            side_effect=[[embedded.id], [stale.id]]
        )
        entity_manager.get_many = AsyncMock(return_value=[current_row])
        runtime = SimpleNamespace(
            client=MagicMock(),
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with (
            patch(
                "sibyl.jobs.entities.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl.jobs.entities.withheld_entity_ids", AsyncMock(return_value=set())),
        ):
            result = await backfill_entity_embeddings(
                {},
                [embedded.model_dump(mode="json"), stale.model_dump(mode="json")],
                "org-1",
            )

        assert result["entities"] == 2
        assert result["entity_ids"] == [embedded.id, stale.id]
        assert result["stale_entity_ids"] == [stale.id]
        entity_manager.get_many.assert_awaited_once_with([stale.id])

        assert entity_manager.backfill_embeddings_if_current.await_count == 2
        assert entity_manager.backfill_embeddings_if_current.await_args.args[0] == [current_row]

    @pytest.mark.asyncio
    async def test_refreshed_entities_complete_a_pending_manifest(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type=EntityType.SESSION,
            name="Operational session",
            content="Persisted before embeddings were available.",
        )
        current_row = entity.model_copy(update={"content": "Rewritten by a later capture."})
        pending_manifest = _embedding_manifest(state="embedding_pending")
        complete_manifest = _embedding_manifest(state="complete")
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(
            side_effect=[pending_manifest, pending_manifest, pending_manifest]
        )
        entity_manager.backfill_embeddings_if_current = AsyncMock(side_effect=[[], [entity.id]])
        entity_manager.get_many = AsyncMock(return_value=[current_row])
        entity_manager.complete_embedding_manifest = AsyncMock(return_value="completed")
        runtime = SimpleNamespace(
            client=MagicMock(),
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with (
            patch(
                "sibyl.jobs.entities.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl.jobs.entities.withheld_entity_ids", AsyncMock(return_value=set())),
            patch("sibyl.locks.entity_lock", _acquired_lock),
            patch("sibyl.jobs.entities.log") as log_mock,
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                completion_manifest=complete_manifest.model_dump(mode="json"),
            )

        assert result["manifest_state"] == "completed"
        assert result["entities"] == 1
        assert result["stale_entity_ids"] == [entity.id]
        entity_manager.get_many.assert_awaited_once_with([entity.id])
        entity_manager.complete_embedding_manifest.assert_awaited_once()
        written = entity_manager.complete_embedding_manifest.await_args.args[0]
        assert written.metadata["operational_projection_state"] == "complete"
        warning_events = [call.args[0] for call in log_mock.warning.call_args_list]
        assert "entity_embedding_backfill_stale_expectations" in warning_events

    @pytest.mark.asyncio
    async def test_completes_manifest_only_after_every_entity_is_ready(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type=EntityType.SESSION,
            name="Operational session",
            content="Persisted before embeddings were available.",
        )
        pending_manifest = _embedding_manifest(state="embedding_pending")
        complete_manifest = _embedding_manifest(state="complete")
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(side_effect=[pending_manifest, pending_manifest])
        entity_manager.backfill_embeddings_if_current = AsyncMock(return_value=[entity.id])
        entity_manager.complete_embedding_manifest = AsyncMock(return_value="completed")
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with (
            patch(
                "sibyl.jobs.entities.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl.locks.entity_lock", _acquired_lock),
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                completion_manifest=complete_manifest.model_dump(mode="json"),
            )

        assert result["manifest_state"] == "completed"
        entity_manager.complete_embedding_manifest.assert_awaited_once()
        written = entity_manager.complete_embedding_manifest.await_args.args[0]
        assert written.metadata["operational_projection_state"] == "complete"

    @pytest.mark.asyncio
    async def test_partial_backfill_leaves_current_manifest_pending(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type=EntityType.SESSION,
            name="Operational session",
            content="Persisted before embeddings were available.",
        )
        pending_manifest = _embedding_manifest(state="embedding_pending")
        complete_manifest = _embedding_manifest(state="complete")
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(side_effect=[pending_manifest, pending_manifest])
        entity_manager.backfill_embeddings_if_current = AsyncMock(return_value=[])
        entity_manager.get_many = AsyncMock(return_value=[])
        entity_manager.create_direct_bulk = AsyncMock()
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with (
            patch(
                "sibyl.jobs.entities.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            pytest.raises(RuntimeError, match="partial entity embedding backfill"),
        ):
            await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                completion_manifest=complete_manifest.model_dump(mode="json"),
            )

        entity_manager.create_direct_bulk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stale_manifest_makes_partial_old_job_a_noop(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type=EntityType.SESSION,
            name="Operational session",
            content="Persisted before embeddings were available.",
        )
        pending_manifest = _embedding_manifest(state="embedding_pending")
        stale_manifest = _embedding_manifest(
            state="embedding_pending",
            content_hash="hash-2",
        )
        complete_manifest = _embedding_manifest(state="complete")
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(side_effect=[pending_manifest, stale_manifest])
        entity_manager.backfill_embeddings_if_current = AsyncMock(return_value=[])
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with patch(
            "sibyl.jobs.entities.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                completion_manifest=complete_manifest.model_dump(mode="json"),
            )

        assert result["manifest_state"] == "stale"
        assert result["entities"] == 0

    @pytest.mark.asyncio
    async def test_completed_manifest_makes_duplicate_job_a_noop(self) -> None:
        entity = Entity(
            id="session-123",
            entity_type=EntityType.SESSION,
            name="Operational session",
            content="Persisted before embeddings were available.",
        )
        complete_manifest = _embedding_manifest(state="complete")
        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=complete_manifest)
        entity_manager.backfill_embeddings_if_current = AsyncMock()
        entity_manager.complete_embedding_manifest = AsyncMock(return_value="complete")
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=MagicMock(),
        )

        with patch(
            "sibyl.jobs.entities.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ):
            result = await backfill_entity_embeddings(
                {},
                [entity.model_dump(mode="json")],
                "org-1",
                completion_manifest=complete_manifest.model_dump(mode="json"),
            )

        assert result["manifest_state"] == "complete"
        entity_manager.backfill_embeddings_if_current.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("project_id", ["proj-1", None])
@pytest.mark.parametrize("job", [create_learning_episode, create_learning_procedure])
async def test_a_learning_belongs_to_whoever_finished_the_task(
    job: Any, project_id: str | None
) -> None:
    """A private row that names no owner is hidden from the person it is for."""
    task = Task(
        id="task-123",
        title="Ship the thing",
        project_id=project_id,
        status=TaskStatus.DONE,
        learnings="1. Inspect the failing logs\n2. Capture the pattern",
    )
    entity_manager = MagicMock(
        create_direct=AsyncMock(return_value="row"),
        get=AsyncMock(return_value=task),
        get_notes_for_task=AsyncMock(return_value=[]),
    )
    runtime = SimpleNamespace(
        entity_manager=entity_manager,
        relationship_manager=MagicMock(
            create_direct_bulk=AsyncMock(return_value=[]), get_for_entity=AsyncMock(return_value=[])
        ),
    )

    with (
        patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
        patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()),
    ):
        await job(
            {},
            task.model_dump(mode="json"),
            "org-1",
            policy_context=_policy_payload(project_id=project_id),
        )

    learning = entity_manager.create_direct.await_args.args[0]
    assert learning.created_by == "user-1"

    def readable(principal_id: str, projects: set[str]) -> bool:
        return graph_row_read_allowed(
            learning,
            principal_id=principal_id,
            accessible_projects=projects,
            allowed_memory_scope_keys=None,
        )

    assert readable("user-1", {"proj-1"})
    assert readable("user-2", {"proj-1"}) is (project_id is not None)
    assert not readable("user-2", set())


class TestCreateLearningEpisodeJob:
    @pytest.mark.asyncio
    async def test_creates_learning_episode_with_native_relationships(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="The useful bit",
        )
        task_data = task.model_dump(mode="json")

        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=task)
        entity_manager.create_direct = AsyncMock(return_value="episode_task-123")
        relationship_manager = MagicMock()
        created_relationships = []

        async def _record_relationships(relationships, **_kwargs):
            created_relationships.extend(relationships)
            return [relationship.id for relationship in relationships]

        relationship_manager.create_direct_bulk = AsyncMock(side_effect=_record_relationships)
        relationship_manager.get_for_entity = AsyncMock(
            return_value=[
                SimpleNamespace(target_id="pattern-1"),
            ]
        )
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )

        with (
            patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
            patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
        ):
            result = await create_learning_episode(
                {},
                task_data,
                "org-1",
                policy_context=_policy_payload(),
            )

        assert result["episode_id"] == "episode_task-123"
        assert result["task_id"] == "task-123"
        assert result["inherited_relationships"] == 1
        entity_manager.create_direct.assert_awaited_once()
        created_episode = entity_manager.create_direct.await_args.args[0]
        assert isinstance(created_episode, Episode)
        assert created_episode.metadata["task_id"] == "task-123"
        assert created_episode.metadata["policy_reason"] == "same_scope_write_allowed"
        assert created_episode.metadata["source_surface"] == "job"
        assert {rel.target_id for rel in created_relationships} == {"task-123", "pattern-1"}
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["policy_reason"] == "same_scope_write_allowed"
        assert audit.await_args.kwargs["source_surface"] == "job"
        assert set(audit.await_args.kwargs["details"]) <= {
            "job",
            "source_policy_surface",
            "task_id",
        }

    @pytest.mark.asyncio
    async def test_denies_project_learning_episode_without_policy_context(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="The useful bit",
        )

        with (
            _task_in_the_store(task) as entity_manager,
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
            pytest.raises(ValueError, match="principal_mismatch"),
        ):
            await create_learning_episode({}, task.model_dump(mode="json"), "org-1")

        entity_manager.create_direct.assert_not_awaited()
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["policy_allowed"] is False
        assert audit.await_args.kwargs["policy_reason"] == "principal_mismatch"
        assert audit.await_args.kwargs["source_surface"] == "job"
        assert set(audit.await_args.kwargs["details"]) <= {
            "job",
            "source_policy_surface",
            "task_id",
        }

    @pytest.mark.asyncio
    async def test_denies_project_learning_episode_with_wrong_policy_org(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="The useful bit",
        )

        with (
            _task_in_the_store(task) as entity_manager,
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
            pytest.raises(ValueError, match="organization_mismatch"),
        ):
            await create_learning_episode(
                {},
                task.model_dump(mode="json"),
                "org-1",
                policy_context=_policy_payload(org_id="org-2"),
            )

        entity_manager.create_direct.assert_not_awaited()
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["policy_allowed"] is False
        assert audit.await_args.kwargs["policy_reason"] == "organization_mismatch"
        assert set(audit.await_args.kwargs["details"]) <= {
            "job",
            "source_policy_surface",
            "task_id",
        }

    @pytest.mark.asyncio
    async def test_denies_learning_episode_when_policy_project_mismatches_task(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id=None,
            status=TaskStatus.DONE,
            learnings="The useful bit",
        )

        with (
            _task_in_the_store(task) as entity_manager,
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
            pytest.raises(ValueError, match="project_mismatch"),
        ):
            await create_learning_episode(
                {},
                task.model_dump(mode="json"),
                "org-1",
                policy_context=_policy_payload(project_id="proj-1"),
            )

        entity_manager.create_direct.assert_not_awaited()
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["project_id"] == "proj-1"
        assert audit.await_args.kwargs["policy_allowed"] is False
        assert audit.await_args.kwargs["policy_reason"] == "project_mismatch"
        assert set(audit.await_args.kwargs["details"]) <= {
            "job",
            "source_policy_surface",
            "task_id",
        }

    @pytest.mark.asyncio
    async def test_learning_episode_default_path(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="The useful bit",
        )
        task_data = task.model_dump(mode="json")

        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=task)
        entity_manager.create_direct = AsyncMock(return_value="episode_task-123")
        relationship_manager = MagicMock()
        relationship_manager.create_direct_bulk = AsyncMock(return_value=["rel_episode_task-123"])
        relationship_manager.get_for_entity = AsyncMock(return_value=[])
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )

        with (
            patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
            patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()),
        ):
            result = await create_learning_episode(
                {},
                task_data,
                "org-1",
                policy_context=_policy_payload(),
            )

        assert result["episode_id"] == "episode_task-123"
        assert result["task_id"] == "task-123"
        relationship_manager.create_direct_bulk.assert_awaited_once()
        batch = relationship_manager.create_direct_bulk.await_args.args[0]
        assert [link.id for link in batch] == ["rel_episode_task-123"]


@pytest.mark.asyncio
@pytest.mark.parametrize("job", [create_learning_episode, create_learning_procedure])
async def test_what_a_private_task_taught_stays_with_its_reader(job: Any) -> None:
    task = Task(
        id="task-123",
        title="Ask Ada's lawyer",
        project_id="proj-1",
        status=TaskStatus.DONE,
        learnings="1. Call before noon",
        metadata={"memory_scope": "private", "principal_id": "user-1", "project_id": "proj-1"},
    )
    entity_manager = MagicMock()
    entity_manager.get = AsyncMock(return_value=task)
    entity_manager.create_direct = AsyncMock(side_effect=lambda row, **_more: row.id)
    entity_manager.get_notes_for_task = AsyncMock(return_value=[])
    relationship_manager = MagicMock()
    relationship_manager.create_direct_bulk = AsyncMock(return_value=[])
    relationship_manager.get_for_entity = AsyncMock(return_value=[])
    runtime = SimpleNamespace(
        entity_manager=entity_manager, relationship_manager=relationship_manager
    )

    with (
        patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()) as broadcast,
        patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()),
    ):
        await job({}, task.model_dump(mode="json"), "org-1", policy_context=_policy_payload())

    stored = entity_manager.create_direct.await_args.args[0]
    readers = {
        user: graph_row_read_allowed(
            stored,
            principal_id=user,
            accessible_projects={"proj-1"},
            allowed_memory_scope_keys=None,
        )
        for user in ("user-1", "user-2")
    }
    assert readers == {"user-1": True, "user-2": False}
    assert "lawyer" not in str(broadcast.await_args.args[1])


class TestCreateLearningProcedureJob:
    @pytest.mark.asyncio
    async def test_creates_procedure_from_task_learnings_and_notes(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="1. Inspect the failing logs\n2. Capture the pattern\n3. Write the fix",
        )
        task_data = task.model_dump(mode="json")

        entity_manager = MagicMock()
        entity_manager.get = AsyncMock(return_value=task)
        entity_manager.create_direct = AsyncMock(return_value="procedure-task-123")
        entity_manager.get_notes_for_task = AsyncMock(
            return_value=[
                Note(
                    id=f"note-{index}",
                    name=content,
                    task_id=task.id,
                    content=content,
                    metadata=audience,
                )
                for index, (content, audience) in enumerate(
                    [
                        ("4. Document the workaround", {"project_id": "proj-1"}),
                        (
                            "5. Ask Ada's lawyer",
                            {
                                "project_id": "proj-1",
                                "memory_scope": "private",
                                # The person who completes the task wrote it.
                                "principal_id": "user-1",
                            },
                        ),
                    ]
                )
            ]
        )
        relationship_manager = MagicMock()
        created_relationships = []

        async def _record_relationships(relationships, **_kwargs):
            created_relationships.extend(relationships)
            return [relationship.id for relationship in relationships]

        relationship_manager.create_direct_bulk = AsyncMock(side_effect=_record_relationships)
        relationship_manager.get_for_entity = AsyncMock(
            return_value=[
                SimpleNamespace(target_id="pattern-1"),
            ]
        )
        runtime = SimpleNamespace(
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
        )

        with (
            patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
            patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
        ):
            result = await create_learning_procedure(
                {},
                task_data,
                "org-1",
                policy_context=_policy_payload(),
            )

        assert result["created"] is True
        assert result["procedure_id"] == "procedure-task-123"
        assert result["notes_used"] == 1
        entity_manager.create_direct.assert_awaited_once()
        created_procedure = entity_manager.create_direct.await_args.args[0]
        assert isinstance(created_procedure, Procedure)
        assert created_procedure.steps
        assert created_procedure.steps[0].title == "Inspect the failing logs"
        assert "Document the workaround" in created_procedure.content
        assert "lawyer" not in created_procedure.model_dump_json()
        assert created_procedure.metadata["task_id"] == "task-123"
        assert created_procedure.metadata["policy_reason"] == "same_scope_write_allowed"
        audit.assert_awaited_once()
        assert {rel.relationship_type.value for rel in created_relationships} == {
            "USES_PROCEDURE",
            "DERIVED_FROM",
            "REFERENCES",
        }

    @pytest.mark.asyncio
    async def test_denies_project_learning_procedure_without_policy_context(self) -> None:
        task = Task(
            id="task-123",
            title="Ship the thing",
            description="Complete the feature",
            project_id="proj-1",
            status=TaskStatus.DONE,
            learnings="1. Capture the reusable step",
        )

        with (
            _task_in_the_store(task) as entity_manager,
            patch("sibyl.jobs.entities.log_memory_audit_event", AsyncMock()) as audit,
            pytest.raises(ValueError, match="principal_mismatch"),
        ):
            await create_learning_procedure({}, task.model_dump(mode="json"), "org-1")

        entity_manager.create_direct.assert_not_awaited()
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["policy_allowed"] is False
        assert audit.await_args.kwargs["policy_reason"] == "principal_mismatch"
        assert set(audit.await_args.kwargs["details"]) <= {
            "job",
            "source_policy_surface",
            "task_id",
        }


@pytest.mark.asyncio
async def test_a_save_whose_old_passages_are_still_there_fails_its_job() -> None:
    """Success would retire the job while passages of the old text stay searchable."""
    entity = Entity(
        id="decision_1",
        entity_type=EntityType.DECISION,
        name="Rewritten decision",
        content="a completely rewritten body",
    )
    runtime = SimpleNamespace(
        entity_manager=SimpleNamespace(get=AsyncMock(return_value=_as_stored(entity))),
        relationship_manager=SimpleNamespace(),
    )
    projection = SimpleNamespace(
        errors=(), extracted=0, projected_entities=0, relationships=0, projection_state="complete"
    )
    with (
        patch("sibyl.jobs.entities.get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
        patch("sibyl_core.tools.conflicts.find_similar_entities", AsyncMock(return_value=[])),
        patch("sibyl.jobs.entities.project_memory_entity", AsyncMock(return_value=projection)),
        patch(
            "sibyl.jobs.entities.reproject_entity_passages",
            AsyncMock(return_value=_cut("stranded stale passages: passage_abc123")),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_entity_embedding_backfill", AsyncMock(return_value="embed-1")
        ),
        patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()) as broadcast,
        pytest.raises(RuntimeError, match="passage_abc123"),
    ):
        await create_entity({}, _queued(entity), "decision", "org-1", generate_embeddings=False)

    broadcast.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "stamped"),
    [
        ({"status": "review"}, True),
        ({"status": "done", "completed_by": "alice"}, False),
        # A queued edit of a carried task is a real completion (the migration
        # never queues its mirror writes).
        ({"status": "review", "migration": {"tool": "sibyl migrate to-team"}}, True),
    ],
)
async def test_a_status_edit_queued_by_an_older_server_stamps_the_editor_under_the_lock(
    stored: dict, stamped: bool
) -> None:
    from sibyl.jobs import entities as entity_jobs

    held: list[bool] = []

    @asynccontextmanager
    async def lock(*_args, **_kwargs):
        held.append(True)
        yield "token"
        held.append(False)

    async def read(_task_id: str):
        assert held == [True], "the completion must be decided while the lock is held"
        return SimpleNamespace(metadata=stored)

    entity_manager = SimpleNamespace(
        get=AsyncMock(side_effect=read),
        update=AsyncMock(return_value=SimpleNamespace(metadata={}, name="Task", revision=2)),
    )
    runtime = SimpleNamespace(entity_manager=entity_manager, relationship_manager=MagicMock())
    with (
        patch("sibyl.locks.entity_lock", lock),
        patch.object(entity_jobs, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)),
        patch.object(entity_jobs, "_safe_broadcast", AsyncMock()),
    ):
        await entity_jobs.update_task(
            {},
            "task-1",
            {"status": "done", "modified_by": "user-9"},
            "org-1",
            new_status="done",
        )

    written = entity_manager.update.await_args.args[1]
    assert written["modified_by"] == "user-9"
    if stamped:
        assert written["completed_by"] == "user-9"
        assert written["completed_at"] is not None
    else:
        assert "completed_by" not in written
        assert "completed_at" not in written
