import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from arq.jobs import serialize_result
from arq.worker import get_kwargs
from fastapi import HTTPException

from sibyl.coordination._redis import broker as redis_broker_module
from sibyl.coordination._redis.broker import (
    JOB_METADATA_KEY_PREFIX,
    JOB_METADATA_TTL_SECONDS,
    RedisQueueBroker,
)
from sibyl.coordination.broker import (
    RECENT_JOB_INDEX_KEY,
    RECENT_JOB_INDEX_LIMIT,
    JobInfo,
    JobStatus,
    job_organization_id,
    operational_note_distillation_job_id,
    raw_capture_changefeed_job_id,
    raw_promotion_job_id,
)
from sibyl.coordination.locks import LockAcquisitionError
from sibyl.jobs.worker import WorkerSettings
from sibyl_core.backends.surreal.connection import SurrealConnectError, SurrealQueryError
from sibyl_core.errors import EntityNotFoundError


class FakePool:
    def __init__(
        self, recent_ids: list[str | bytes], scan_ids: list[str | bytes] | None = None
    ) -> None:
        self._recent_ids = recent_ids
        self._scan_ids = scan_ids
        self.keys = AsyncMock(side_effect=AssertionError("list_jobs should not call KEYS"))
        self.zadd = AsyncMock()
        self.zremrangebyrank = AsyncMock()
        self.zrevrange_calls = 0
        self.scan_iter_calls = 0

    async def zrevrange(self, key: str, start: int, stop: int):
        assert key == RECENT_JOB_INDEX_KEY
        assert start == 0
        assert stop == -1
        self.zrevrange_calls += 1
        return self._recent_ids

    async def scan_iter(self, match: str):
        assert match == "arq:job:*"
        self.scan_iter_calls += 1
        if self._scan_ids is None:
            raise AssertionError("list_jobs should not call scan_iter when the index is populated")
        for key in self._scan_ids:
            yield key


class RecordingEnqueuePool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, dict[str, object]]] = []
        self.extra_args: list[tuple[object, ...]] = []
        self.delete = AsyncMock()
        self.exists = AsyncMock(return_value=0)
        self.set = AsyncMock()
        self.zadd = AsyncMock()
        self.zremrangebyrank = AsyncMock()

    async def enqueue_job(
        self,
        function: str,
        first_arg: object | None = None,
        *args: object,
        **kwargs: object,
    ):
        self.calls.append((function, first_arg, kwargs))
        self.extra_args.append(args)
        return SimpleNamespace(job_id=kwargs["_job_id"])


class DuplicateEnqueuePool(RecordingEnqueuePool):
    def __init__(self) -> None:
        super().__init__()
        self.exists.return_value = 1
        self.eval = AsyncMock(return_value=0)

    async def enqueue_job(
        self,
        function: str,
        first_arg: object | None = None,
        *args: object,
        **kwargs: object,
    ):
        self.calls.append((function, first_arg, kwargs))
        self.extra_args.append(args)


def make_broker(pool: object) -> RedisQueueBroker:
    broker = RedisQueueBroker()
    broker.get_pool = AsyncMock(return_value=pool)  # type: ignore[method-assign]
    return broker


def assert_recent_job_indexed(pool: RecordingEnqueuePool, job_id: str) -> None:
    assert pool.zadd.await_count >= 1
    key, mapping = pool.zadd.await_args_list[-1].args
    assert key == RECENT_JOB_INDEX_KEY
    assert mapping == {job_id: mapping[job_id]}
    pool.zremrangebyrank.assert_awaited_with(
        RECENT_JOB_INDEX_KEY,
        0,
        -(RECENT_JOB_INDEX_LIMIT + 1),
    )


@pytest.mark.asyncio
async def test_list_jobs_uses_recent_index_and_sorts_newest_first() -> None:
    now = datetime.now(UTC)
    pool = FakePool([b"newest", b"older", "no-time"])
    infos = {
        "older": JobInfo(
            job_id="older",
            function="crawl_source",
            status=JobStatus.QUEUED,
            enqueue_time=now - timedelta(minutes=5),
        ),
        "newest": JobInfo(
            job_id="newest",
            function="crawl_source",
            status=JobStatus.IN_PROGRESS,
            enqueue_time=now,
        ),
        "no-time": JobInfo(
            job_id="no-time",
            function="crawl_source",
            status=JobStatus.COMPLETE,
        ),
    }

    broker = make_broker(pool)
    broker.get_job_status = AsyncMock(side_effect=lambda job_id: infos[job_id])  # type: ignore[method-assign]

    jobs = await broker.list_jobs(limit=10)

    assert [job.job_id for job in jobs] == ["newest", "older", "no-time"]
    pool.keys.assert_not_called()
    assert pool.scan_iter_calls == 0
    assert pool.zrevrange_calls == 1


@pytest.mark.asyncio
async def test_list_jobs_filters_limits_and_skips_failed_statuses() -> None:
    now = datetime.now(UTC)
    pool = FakePool(["alpha", "beta", "gamma", "broken"])
    infos = {
        "alpha": JobInfo(
            job_id="alpha",
            function="crawl_source",
            status=JobStatus.QUEUED,
            enqueue_time=now - timedelta(minutes=10),
        ),
        "beta": JobInfo(
            job_id="beta",
            function="sync_source",
            status=JobStatus.QUEUED,
            enqueue_time=now - timedelta(minutes=2),
        ),
        "gamma": JobInfo(
            job_id="gamma",
            function="crawl_source",
            status=JobStatus.IN_PROGRESS,
            enqueue_time=now - timedelta(minutes=1),
        ),
    }

    async def fake_get_job_status(job_id: str) -> JobInfo:
        if job_id == "broken":
            raise RuntimeError("boom")
        return infos[job_id]

    broker = make_broker(pool)
    broker.get_job_status = AsyncMock(side_effect=fake_get_job_status)  # type: ignore[method-assign]

    jobs = await broker.list_jobs(function="crawl_source", limit=1)

    assert [job.job_id for job in jobs] == ["gamma"]
    assert broker.get_job_status.await_count == 4  # type: ignore[attr-defined]
    assert pool.scan_iter_calls == 0
    assert pool.zrevrange_calls == 1


@pytest.mark.asyncio
async def test_list_jobs_with_non_positive_limit_short_circuits() -> None:
    pool = FakePool(["alpha", "beta"])

    broker = make_broker(pool)
    broker.get_job_status = AsyncMock()  # type: ignore[method-assign]

    assert await broker.list_jobs(limit=0) == []
    assert await broker.list_jobs(limit=-5) == []
    broker.get_job_status.assert_not_called()
    assert pool.scan_iter_calls == 0
    assert pool.zrevrange_calls == 2


@pytest.mark.asyncio
async def test_list_jobs_bounds_status_lookups_by_limit() -> None:
    now = datetime.now(UTC)
    recent_ids = [f"job-{i}" for i in range(500)]
    pool = FakePool(recent_ids)

    async def fake_get_job_status(job_id: str) -> JobInfo:
        return JobInfo(
            job_id=job_id,
            function="crawl_source",
            status=JobStatus.QUEUED,
            enqueue_time=now,
        )

    broker = make_broker(pool)
    broker.get_job_status = AsyncMock(  # type: ignore[method-assign]
        side_effect=fake_get_job_status
    )

    jobs = await broker.list_jobs(limit=5)

    # An unfiltered listing only loads the newest ``limit`` ids, so the
    # request cannot fan out across the whole recent index.
    assert len(jobs) == 5
    assert broker.get_job_status.await_count == 5  # type: ignore[attr-defined]
    assert [job.job_id for job in jobs] == recent_ids[:5]


@pytest.mark.asyncio
async def test_list_jobs_falls_back_to_scan_when_index_is_empty() -> None:
    now = datetime.now(UTC)
    pool = FakePool([], scan_ids=["arq:job:older", b"arq:job:newest"])
    infos = {
        "older": JobInfo(
            job_id="older",
            function="crawl_source",
            status=JobStatus.QUEUED,
            enqueue_time=now - timedelta(minutes=5),
        ),
        "newest": JobInfo(
            job_id="newest",
            function="crawl_source",
            status=JobStatus.IN_PROGRESS,
            enqueue_time=now,
        ),
    }

    broker = make_broker(pool)
    broker.get_job_status = AsyncMock(side_effect=lambda job_id: infos[job_id])  # type: ignore[method-assign]

    jobs = await broker.list_jobs(limit=10)

    assert [job.job_id for job in jobs] == ["newest", "older"]
    assert pool.scan_iter_calls == 1
    assert pool.zrevrange_calls == 1


@pytest.mark.asyncio
async def test_enqueue_backup_uses_unique_backup_id_for_job_id() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    first_job_id = await broker.enqueue_backup("org-123", backup_id="backup_a")
    second_job_id = await broker.enqueue_backup("org-123", backup_id="backup_b")

    assert first_job_id == "backup:backup_a"
    assert second_job_id == "backup:backup_b"
    assert pool.calls[0][2]["backup_id"] == "backup_a"
    assert pool.calls[1][2]["backup_id"] == "backup_b"
    assert_recent_job_indexed(pool, "backup:backup_b")
    assert pool.zadd.await_count == 2


@pytest.mark.asyncio
async def test_enqueue_backup_generates_backup_id_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    monkeypatch.setattr(
        "sibyl.coordination._redis.broker.generate_backup_id",
        lambda organization_id: f"backup_generated_for_{organization_id}",
    )

    job_id = await broker.enqueue_backup("org-123")

    assert job_id == "backup:backup_generated_for_org-123"
    assert pool.calls[0][2]["backup_id"] == "backup_generated_for_org-123"
    assert_recent_job_indexed(pool, "backup:backup_generated_for_org-123")


@pytest.mark.asyncio
async def test_enqueue_backup_uses_database_dump_kwarg_when_requested() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_backup(
        "org-123",
        include_database_dump=False,
        backup_id="backup_a",
    )

    assert job_id == "backup:backup_a"
    assert pool.calls[0][2]["include_database_dump"] is False


@pytest.mark.asyncio
async def test_enqueue_crawl_includes_org_metadata_when_provided() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_crawl("source-123", organization_id="org-123")

    assert job_id == "crawl:source-123"
    assert pool.calls[0][0] == "crawl_source"
    assert pool.calls[0][1] == "source-123"
    assert pool.calls[0][2]["organization_id"] == "org-123"
    assert_recent_job_indexed(pool, "crawl:source-123")


@pytest.mark.asyncio
async def test_enqueue_sync_includes_org_metadata_when_provided() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_sync("source-123", organization_id="org-123")

    assert job_id == "sync:source-123"
    assert pool.calls[0][0] == "sync_source"
    assert pool.calls[0][1] == "source-123"
    assert pool.calls[0][2]["organization_id"] == "org-123"
    assert_recent_job_indexed(pool, "sync:source-123")


@pytest.mark.asyncio
async def test_enqueue_source_import_drain_indexes_run_scoped_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    policy_context = {
        "actor_user_id": "user-1",
        "organization_id": "org-123",
        "memory_space": "private",
    }

    job_id = await broker.enqueue_source_import_drain(
        "source_import:run-123",
        organization_id="org-123",
        principal_id="user-1",
        policy_context=policy_context,
        batch_size=25,
        promotion_preview_approved=False,
    )

    assert job_id == "source_import_drain:source_import:run-123"
    assert pool.calls[0][0] == "drain_source_import"
    assert pool.calls[0][1] == "source_import:run-123"
    assert pool.calls[0][2]["organization_id"] == "org-123"
    assert pool.calls[0][2]["principal_id"] == "user-1"
    assert pool.calls[0][2]["policy_context"] == policy_context
    assert pool.calls[0][2]["batch_size"] == 25
    assert pool.calls[0][2]["promotion_preview_approved"] is False
    assert pool.delete.await_args_list[-1].args == (
        "arq:result:source_import_drain:source_import:run-123",
    )


@pytest.mark.asyncio
async def test_enqueue_embedding_backfill_clears_retained_result_and_passes_manifest() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    manifest = {
        "id": "manifest-1",
        "metadata": {"operational_content_hash": "hash-1"},
    }

    job_id = await broker.enqueue_entity_embedding_backfill(
        [{"id": "session-1", "content": "evidence"}],
        "org-123",
        completion_manifest=manifest,
    )

    assert pool.calls[0][0] == "backfill_entity_embeddings"
    assert pool.calls[0][2]["completion_manifest"] == manifest
    pool.delete.assert_awaited_once_with(f"arq:result:{job_id}")


@pytest.mark.asyncio
async def test_enqueue_raw_promotion_indexes_org_scoped_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    raw_memory_ids = ["raw-a", "raw-b"]

    job_id = await broker.enqueue_raw_promotion(
        "org-123",
        raw_memory_ids=raw_memory_ids,
        limit=50,
        force=True,
    )

    expected_job_id = raw_promotion_job_id("org-123", raw_memory_ids=raw_memory_ids)
    assert job_id == expected_job_id
    assert pool.calls[0][0] == "promote_raw_captures"
    assert pool.calls[0][1] == "org-123"
    assert pool.calls[0][2]["raw_memory_ids"] == raw_memory_ids
    assert pool.calls[0][2]["limit"] == 50
    assert pool.calls[0][2]["force"] is True
    assert pool.delete.await_args_list[-1].args == (f"arq:result:{expected_job_id}",)
    assert_recent_job_indexed(pool, expected_job_id)
    assert_recent_job_indexed(pool, job_id)


@pytest.mark.asyncio
async def test_enqueue_raw_capture_changefeed_poll_indexes_org_scoped_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_raw_capture_changefeed_poll("org-123", limit=75)

    expected_job_id = raw_capture_changefeed_job_id("org-123")
    assert job_id == expected_job_id
    assert pool.calls[0][0] == "poll_raw_capture_changefeed"
    assert pool.calls[0][1] == "org-123"
    assert pool.calls[0][2]["limit"] == 75
    assert pool.delete.await_args_list[-1].args == (f"arq:result:{expected_job_id}",)
    assert_recent_job_indexed(pool, expected_job_id)


@pytest.mark.asyncio
async def test_enqueue_backup_cleanup_indexes_recent_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_backup_cleanup(retention_days=7)

    assert job_id == "backup_cleanup"
    assert pool.calls[0][0] == "cleanup_old_backups"
    assert pool.calls[0][2]["retention_days"] == 7
    assert pool.delete.await_args_list[-1].args == ("arq:result:backup_cleanup",)
    assert_recent_job_indexed(pool, "backup_cleanup")


@pytest.mark.asyncio
async def test_enqueue_backup_cleanup_for_an_org_is_its_own_visible_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_backup_cleanup(retention_days=7, organization_id="org-123")

    assert job_id == "backup_cleanup:org-123"
    assert pool.calls[0][0] == "cleanup_old_backups"
    assert pool.calls[0][1] == "org-123"
    assert pool.calls[0][2]["retention_days"] == 7
    assert job_organization_id("cleanup_old_backups", ("org-123",), {}) == "org-123"
    assert job_organization_id("cleanup_old_backups", (), {"retention_days": 7}) is None
    assert_recent_job_indexed(pool, "backup_cleanup:org-123")


@pytest.mark.asyncio
async def test_enqueue_create_learning_procedure_indexes_recent_job() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_create_learning_procedure(
        {"id": "task-123", "title": "Ship the thing"},
        "org-123",
    )

    assert job_id.startswith("learning_procedure:task-123:")
    assert pool.calls[0][0] == "create_learning_procedure"
    assert pool.calls[0][1] == {"id": "task-123", "title": "Ship the thing"}
    assert pool.calls[0][2] == {"_job_id": job_id}
    assert pool.extra_args[0] == ("org-123",)
    assert_recent_job_indexed(pool, job_id)


@pytest.mark.asyncio
async def test_enqueue_create_learning_jobs_include_policy_payload() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    policy_context = {
        "actor_user_id": "user-1",
        "memory_space": "project",
        "scope_key": "project-1",
    }

    job_id = await broker.enqueue_create_learning_episode(
        {"id": "task-123", "title": "Ship the thing"},
        "org-123",
        policy_context=policy_context,
    )

    assert job_id.startswith("learning_episode:task-123:")
    assert pool.calls[0][0] == "create_learning_episode"
    assert pool.calls[0][2]["policy_context"] == policy_context
    assert_recent_job_indexed(pool, job_id)


@pytest.mark.asyncio
async def test_enqueue_memory_extraction_uses_source_scoped_job_id() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_memory_extraction(
        [{"id": "session-original", "entity_type": "session", "content": "memory"}],
        "org-123",
        created_source_ids=["session-created"],
        max_entities_per_source=4,
        max_source_chars=2000,
        max_concurrent=1,
        max_tokens=512,
    )

    assert job_id.startswith("extract_memory:")
    assert pool.calls[0][0] == "extract_memory_entities"
    assert pool.calls[0][1] == [
        {"id": "session-original", "entity_type": "session", "content": "memory"}
    ]
    assert pool.calls[0][2]["created_source_ids"] == ["session-created"]
    assert pool.calls[0][2]["max_entities_per_source"] == 4
    assert pool.calls[0][2]["max_source_chars"] == 2000
    assert pool.calls[0][2]["max_concurrent"] == 1
    assert pool.calls[0][2]["max_tokens"] == 512
    assert pool.extra_args[0] == ("org-123",)
    assert_recent_job_indexed(pool, job_id)
    metadata_key, metadata_json = pool.set.await_args.args
    assert metadata_key == f"{JOB_METADATA_KEY_PREFIX}{job_id}"
    assert pool.set.await_args.kwargs == {"ex": JOB_METADATA_TTL_SECONDS}
    assert json.loads(metadata_json)["organization_id"] == "org-123"


@pytest.mark.asyncio
async def test_enqueue_operational_distillation_uses_content_scoped_job_id() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)
    experience = {"source_id": "capture-1", "goal": "Close the incident"}

    job_id = await broker.enqueue_operational_note_distillation(
        experience,
        "org-123",
        content_hash="hash-1",
        created_by="user-1",
        max_tokens=512,
    )

    assert job_id == operational_note_distillation_job_id(
        experience,
        "org-123",
        content_hash="hash-1",
    )
    assert pool.calls[0][0] == "distill_operational_experience_notes"
    assert pool.calls[0][1] == experience
    assert pool.extra_args[0] == ("org-123",)
    assert pool.calls[0][2]["content_hash"] == "hash-1"
    assert pool.calls[0][2]["created_by"] == "user-1"
    assert pool.calls[0][2]["max_tokens"] == 512
    metadata_key, metadata_json = pool.set.await_args.args
    assert metadata_key == f"{JOB_METADATA_KEY_PREFIX}{job_id}"
    assert json.loads(metadata_json)["organization_id"] == "org-123"


@pytest.mark.asyncio
async def test_get_job_status_uses_small_metadata_without_loading_job_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MetadataPool:
        async def get(self, key: str) -> bytes:
            assert key == f"{JOB_METADATA_KEY_PREFIX}project-memory-1"
            return json.dumps(
                {
                    "function": "project_memory_batch",
                    "organization_id": "org-123",
                    "enqueue_time": "2026-07-11T12:00:00+00:00",
                }
            ).encode()

    class FakeJob:
        def __init__(self, job_id: str, _pool: object, *, _queue_name: str) -> None:
            assert job_id == "project-memory-1"

        async def status(self):
            return redis_broker_module.ArqJobStatus.in_progress

        async def info(self):
            raise AssertionError("job arguments must not be deserialized")

    pool = MetadataPool()
    broker = make_broker(pool)
    monkeypatch.setattr(redis_broker_module, "Job", FakeJob)

    info = await broker.get_job_status("project-memory-1")

    assert info.function == "project_memory_batch"
    assert info.organization_id == "org-123"
    assert info.status == JobStatus.IN_PROGRESS
    assert info.enqueue_time == datetime(2026, 7, 11, 12, tzinfo=UTC)


@pytest.mark.asyncio
async def test_get_job_status_falls_back_when_metadata_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueue_time = datetime(2026, 7, 11, 12, tzinfo=UTC)

    class MetadataPool:
        async def get(self, _key: str) -> bytes:
            return b'{"organization_id":"org-123"}'

    class FakeJob:
        def __init__(self, _job_id: str, _pool: object, *, _queue_name: str) -> None:
            pass

        async def status(self):
            return redis_broker_module.ArqJobStatus.queued

        async def info(self):
            return SimpleNamespace(
                function="project_memory_batch",
                enqueue_time=enqueue_time,
                args=([{"id": "session-1"}], "org-123"),
                kwargs={},
            )

    broker = make_broker(MetadataPool())
    monkeypatch.setattr(redis_broker_module, "Job", FakeJob)

    info = await broker.get_job_status("project-memory-legacy")

    assert info.function == "project_memory_batch"
    assert info.args == ([{"id": "session-1"}], "org-123")
    assert info.enqueue_time == enqueue_time


@pytest.mark.asyncio
async def test_get_job_status_reports_failed_redis_result_truthfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MetadataPool:
        async def get(self, _key: str) -> bytes:
            return json.dumps(
                {
                    "function": "project_memory_batch",
                    "organization_id": "org-123",
                }
            ).encode()

    class FakeJob:
        def __init__(self, _job_id: str, _pool: object, *, _queue_name: str) -> None:
            pass

        async def status(self):
            return redis_broker_module.ArqJobStatus.complete

        async def info(self):
            raise AssertionError("metadata is sufficient")

        async def result_info(self):
            return SimpleNamespace(
                result=RuntimeError("provider unavailable"),
                success=False,
                finish_time=datetime(2026, 7, 11, 12, 1, tzinfo=UTC),
                start_time=datetime(2026, 7, 11, 12, tzinfo=UTC),
            )

    broker = make_broker(MetadataPool())
    monkeypatch.setattr(redis_broker_module, "Job", FakeJob)

    info = await broker.get_job_status("project-memory-failed")

    assert info.status == JobStatus.FAILED
    assert info.error == "provider unavailable"
    assert info.result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        LockAcquisitionError("task_1", "org-123"),
        SurrealQueryError("UPDATE task_1", "connection reset"),
        SurrealConnectError(url="ws://db", cause=OSError("refused")),
        HTTPException(status_code=404, detail="No such source"),
        EntityNotFoundError("Task", "task_1"),
        TimeoutError(),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_a_failed_job_is_reported_as_failed_whatever_it_raised(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    stored = serialize_result(
        "update_task",
        (),
        {},
        1,
        0,
        False,
        error,
        0,
        0,
        "job-1:update_task",
        WorkerSettings.queue_name,
        "job-1",
        serializer=get_kwargs(WorkerSettings).get("job_serializer"),
    )
    metadata = json.dumps({"function": "update_task", "organization_id": "org-123"}).encode()
    pool = SimpleNamespace(
        get=AsyncMock(side_effect=lambda key: stored if key == "arq:result:job-1" else metadata)
    )
    monkeypatch.setattr(
        redis_broker_module.Job,
        "status",
        AsyncMock(return_value=redis_broker_module.ArqJobStatus.complete),
    )

    info = await make_broker(pool).get_job_status("job-1")

    assert (info.status, info.error, info.result) == (
        JobStatus.FAILED,
        str(error) or "TimeoutError",
        None,
    )


@pytest.mark.asyncio
async def test_deduplicated_enqueue_does_not_replace_original_metadata() -> None:
    pool = DuplicateEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_priority_decay("org-123")

    assert job_id == "priority_decay:org-123"
    pool.set.assert_not_awaited()


@pytest.mark.asyncio
async def test_enqueue_priority_decay_uses_org_scoped_job_id() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_priority_decay("org-123")

    assert job_id == "priority_decay:org-123"
    assert pool.calls[0][0] == "priority_decay"
    assert pool.calls[0][1] == "org-123"
    assert pool.calls[0][2]["min_age_days"] == 180
    assert pool.calls[0][2]["max_archives_per_run"] == 100
    assert pool.delete.await_args_list[-1].args == ("arq:result:priority_decay:org-123",)
    assert_recent_job_indexed(pool, "priority_decay:org-123")


@pytest.mark.asyncio
async def test_enqueue_reflection_dream_cycle_uses_org_scoped_job_id() -> None:
    pool = RecordingEnqueuePool()
    broker = make_broker(pool)

    job_id = await broker.enqueue_reflection_dream_cycle(
        "org-123",
        dry_run=True,
        source_limit=3,
        candidate_limit=7,
        confidence_threshold=0.91,
    )

    assert job_id == "reflection_dream:org-123:dry_run"
    assert pool.calls[0][0] == "run_reflection_dream_cycle"
    assert pool.calls[0][1] == "org-123"
    assert pool.calls[0][2]["dry_run"] is True
    assert pool.calls[0][2]["source_limit"] == 3
    assert pool.calls[0][2]["candidate_limit"] == 7
    assert "archive_exceptions" not in pool.calls[0][2]
    assert pool.calls[0][2]["confidence_threshold"] == 0.91
    assert pool.delete.await_args_list[-1].args == ("arq:result:reflection_dream:org-123:dry_run",)
    assert_recent_job_indexed(pool, "reflection_dream:org-123:dry_run")
