from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING

from app.core.config import Settings
from app.modules.translation.service import execute_translation_job
from app.modules.translation.store import TranslationJobMessage, pop_translation_job

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


class TranslationWorkerPool:
    def __init__(
        self,
        *,
        settings: Settings,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._settings = settings
        self._stop_event = stop_event or threading.Event()
        self._lock = threading.Lock()
        self._inflight_problem_ids: set[int] = set()
        self._futures: set[Future[None]] = set()
        self._pool = ThreadPoolExecutor(
            max_workers=settings.translate_max_concurrency,
            thread_name_prefix="translation-worker",
        )

    def _on_job_done(self, problem_id: int, future: Future[None]) -> None:
        with self._lock:
            self._inflight_problem_ids.discard(problem_id)
            self._futures.discard(future)
        exc = future.exception()
        if exc is not None:
            logger.error(
                "unhandled exception in translation worker thread",
                extra={"problem_id": problem_id, "error": str(exc)},
            )

    def _run_job(self, ctx: WorkerContext, job: TranslationJobMessage) -> None:
        execute_translation_job(
            job,
            settings=ctx.settings,
            session_factory=ctx.session_factory,
            redis_cache=ctx.redis_clients.cache,
            audit_recorder=getattr(ctx, "audit_recorder", None),
            stop_event=self._stop_event,
        )

    def poll_and_dispatch_once(self, ctx: WorkerContext) -> int:
        if self._stop_event.is_set():
            return 0

        max_concurrency = self._settings.translate_max_concurrency
        dispatched = 0

        while not self._stop_event.is_set():
            with self._lock:
                available = max_concurrency - len(self._inflight_problem_ids)
            if available <= 0:
                break

            job = pop_translation_job(ctx.redis_clients.mq)
            if job is None:
                break

            with self._lock:
                if self._stop_event.is_set():
                    break
                if job.problem_id in self._inflight_problem_ids:
                    continue
                self._inflight_problem_ids.add(job.problem_id)
                future = self._pool.submit(self._run_job, ctx, job)
                self._futures.add(future)
                future.add_done_callback(
                    lambda fut, pid=job.problem_id: self._on_job_done(pid, fut)
                )
                dispatched += 1

        return dispatched

    def shutdown(self, *, wait: bool = True) -> None:
        self._stop_event.set()
        self._pool.shutdown(wait=wait, cancel_futures=False)
