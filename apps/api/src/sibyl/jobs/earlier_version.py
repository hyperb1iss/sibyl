"""What servers of 1.8.0 and earlier leave in Redis, and how this version finishes it.

Such a server answers a save before anything is stored, and until then its job
holds the only copy of the entry. These jobs stay in the queue that a 1.8.0
worker reads until they are done, whichever version does them, so they are safe
when an upgrade is taken back and the workers of this version stop.

The server also marks the entry as pending. While the mark is there it takes
notes on the entry, but puts them in a list for the worker to write.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from types import CoroutineType
from typing import Any

import structlog
from arq import ArqRedis
from arq.constants import in_progress_key_prefix, retry_key_prefix
from arq.typing import WorkerSettingsType
from arq.worker import Worker, get_kwargs

from sibyl.coordination._redis.queues import OLD_QUEUE
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.tasks import AuthorType
from sibyl_core.tasks.notes import write_task_note

log = structlog.get_logger()

_TRY_AGAIN_SECONDS = 1.0

PENDING_MARK = "sibyl:pending:"
PARKED_NOTES = "sibyl:pending_ops:"
# A 1.8.0 server lets the mark and the notes expire after this time.
_PARKED_FOR_SECONDS = 300
_LONGEST_PAUSE_SECONDS = 30
# arq gives a job up, with the entry in it, after five runs that didn't come to
# an end. One that a killed worker had begun counts as such a run.
_MOST_RUNS = 1_000


class _OldQueueWorker(Worker):
    """arq's worker, on a queue whose jobs nobody can ask for again.

    A worker claims a job for as long as a job may take, an hour. If arq stops
    it before the job has begun, the claim stays, and nobody does the job until
    then. So this one gives those jobs back. It also takes back the count of
    their runs, because a 1.8.0 worker would give up a job that five stops have
    interrupted. A job that is done by then is taken off the queue first.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._being_written_down: set[str] = set()

    async def run_job(self, job_id: str, score: int) -> None:
        try:
            await super().run_job(job_id, score)
        finally:
            self._being_written_down.discard(job_id)

    def finish_job(self, job_id: str, *args: Any, **kwargs: Any) -> CoroutineType[Any, Any, None]:
        self._being_written_down.add(job_id)
        return super().finish_job(job_id, *args, **kwargs)

    async def start_jobs(self, job_ids: list[bytes]) -> None:
        starting = asyncio.ensure_future(super().start_jobs(job_ids))
        try:
            await asyncio.shield(starting)
        except asyncio.CancelledError:
            # Only now does every claim have a task that ``close`` finds.
            await starting
            raise

    async def close(self) -> None:
        interrupted = [job_id for job_id, task in self.tasks.items() if not task.done()]
        for job_id, task in self.tasks.items():
            if job_id not in self._being_written_down:
                # That does nothing to a job that has just come to its end.
                self.job_tasks.get(job_id, task).cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        # What became of a job that had begun is written down, and its claim is gone.
        claimed = [job_id for job_id, task in self.tasks.items() if task.cancelled()]
        given_back = [
            *(f"{retry_key_prefix}{job_id}" for job_id in interrupted),
            *(f"{in_progress_key_prefix}{job_id}" for job_id in claimed),
        ]
        if given_back:
            await self.pool.delete(*given_back)
        self.tasks.clear()
        await super().close()

    async def run_cron(self, *_args: Any, **_kwargs: Any) -> None:
        """Ask for no scheduled job. This worker runs those that 1.8.0 workers ask for."""


async def do_jobs_of_earlier_versions(settings: WorkerSettingsType, *, burst: bool = False) -> None:
    """Work on the old queue with the settings of this version's worker, as a second one.

    Its heartbeat also tells a 1.8.0 server that a worker is there. A burst ends
    when the queue is empty. Otherwise this goes on until it is cancelled, also
    after Redis was away.
    """
    while True:
        worker = _OldQueueWorker(
            **{
                **get_kwargs(settings),
                "queue_name": OLD_QUEUE,
                "burst": burst,
                "handle_signals": False,
                "max_tries": _MOST_RUNS,
                "on_startup": None,
                "on_shutdown": None,
            }
        )
        try:
            try:
                return await worker.main()
            finally:
                await worker.close()
        except Exception as exc:
            if burst:
                raise
            log.warning("old_queue_not_read", error=str(exc))
        await asyncio.sleep(_TRY_AGAIN_SECONDS)


async def write_parked_notes(
    redis: ArqRedis, task_id: str, *, entity_manager: Any, relationship_manager: Any
) -> None:
    """Have the server write notes on this task itself again, and write those it has parked.

    Their authors were told that the notes are on their way, so one that fails is
    tried again for as long as the server would have kept it, unless that can't
    help.
    """
    await redis.delete(f"{PENDING_MARK}{task_id}")
    parked = f"{PARKED_NOTES}{task_id}"
    pause, deadline = _TRY_AGAIN_SECONDS, time.monotonic() + _PARKED_FOR_SECONDS
    while (queued := await redis.lindex(parked, 0)) is not None:
        note = json.loads(queued)["payload"]
        try:
            await write_task_note(
                await entity_manager.get(task_id),
                entity_manager=entity_manager,
                relationship_manager=relationship_manager,
                note_id=note["note_id"],
                content=note["content"],
                author_type=AuthorType(note["author_type"]),
                author_name=note["author_name"],
                created_at=datetime.fromisoformat(note["created_at"]),
                created_by=note["user_id"],
            )
        except Exception as exc:
            again = not isinstance(exc, EntityNotFoundError | KeyError | ValueError)
            if again and time.monotonic() + pause < deadline:
                log.warning("parked_note_retrying", note_id=note.get("note_id"), error=str(exc))
                await asyncio.sleep(pause)
                pause = min(pause * 2, _LONGEST_PAUSE_SECONDS)
                continue
            log.exception("parked_note_dropped", note_id=note.get("note_id"), task_id=task_id)
        await redis.lpop(parked)
