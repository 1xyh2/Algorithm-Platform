from __future__ import annotations

import json
import logging
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import ClockFn
from app.core.config import Settings, get_settings
from app.core.db import check_mysql, create_db_engine, create_session_factory
from app.core.logging import Redactor, configure_logging
from app.core.redis_clients import (
    RedisClients,
    check_redis,
    create_redis_clients,
    create_redis_mq_consumer_client,
)
from app.modules.audit.recorder import DatabaseAuditRecorder
from app.modules.auth.audit import AuditRecorder
from app.modules.contests.lifecycle import run_contest_lifecycle_once
from app.modules.contests.rejudge import drain_contest_rejudge_queues_once
from app.modules.custom_runs.result_handler import make_custom_run_result_handler
from app.modules.health.service import DependencyStatus, evaluate_readiness
from app.modules.judge_transport.consumer import (
    JudgeResultConsumer,
    ResultDispatcher,
    ResultHandler,
)
from app.modules.live_sessions.watchdog import (
    purge_expired_whiteboard_snapshots,
    run_live_session_watchdog_once,
    run_whiteboard_snapshot_gc_once,
    sweep_stale_live_sessions,
)
from app.modules.ops.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    HttpMetricsStore,
    render_prometheus_metrics,
)
from app.modules.ops.service import (
    AlertWebhookDispatcher,
    record_worker_heartbeat_in_redis,
    run_system_alert_evaluation_once,
)
from app.modules.org_exports.service import (
    OrgExportWorkerPool,
    purge_expired_org_exports,
    run_org_exports_gc_once,
)
from app.modules.problems.asset_gc import (
    run_orphan_asset_gc_once,
    sweep_orphan_pending_assets,
)
from app.modules.submissions.reconcile import (
    reconcile_platform_counters,
    run_nightly_counter_reconciliation_once,
)
from app.modules.submissions.result_handler import make_submission_result_handler
from app.modules.testcase_gen.batch_runner import make_batch_run_result_handler
from app.modules.testcase_gen.staging_store import (
    purge_expired_staging_dirs,
    run_staging_gc_once,
)
from app.modules.testcase_gen.worker_runner import TestcaseGenWorkerPool
from app.modules.translation.worker_runner import TranslationWorkerPool
from app.modules.workspace.trash_gc import (
    purge_expired_trash_nodes,
    run_workspace_trash_gc_once,
)

__all__ = [
    "WorkerContext",
    "WorkerRuntime",
    "WorkerTask",
    "build_default_result_dispatcher",
    "build_default_worker_tasks",
    "main",
    "purge_expired_org_exports",
    "purge_expired_staging_dirs",
    "purge_expired_trash_nodes",
    "purge_expired_whiteboard_snapshots",
    "reconcile_platform_counters",
    "sweep_orphan_pending_assets",
    "sweep_stale_live_sessions",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerContext:
    settings: Settings
    db_engine: Engine
    session_factory: sessionmaker[Session]
    redis_clients: RedisClients
    redactor: Redactor
    audit_recorder: AuditRecorder | None = None
    clock: ClockFn | None = None


@dataclass(frozen=True)
class WorkerTask:
    name: str
    interval_seconds: float
    run_once: Callable[[WorkerContext], None]


def build_default_worker_tasks(
    settings: Settings,
    *,
    testcase_gen_pool: TestcaseGenWorkerPool | None = None,
    translation_pool: TranslationWorkerPool | None = None,
    org_export_pool: OrgExportWorkerPool | None = None,
    alert_webhook_dispatcher: AlertWebhookDispatcher | None = None,
) -> list[WorkerTask]:
    pool_holder: list[TestcaseGenWorkerPool] = (
        [testcase_gen_pool] if testcase_gen_pool is not None else []
    )
    translation_pool_holder: list[TranslationWorkerPool] = (
        [translation_pool] if translation_pool is not None else []
    )
    export_pool_holder: list[OrgExportWorkerPool] = (
        [org_export_pool] if org_export_pool is not None else []
    )
    alert_dispatcher_holder: list[AlertWebhookDispatcher] = (
        [alert_webhook_dispatcher] if alert_webhook_dispatcher is not None else []
    )

    def _run_testcase_gen_dispatch(ctx: WorkerContext) -> None:
        if not pool_holder:
            pool_holder.append(TestcaseGenWorkerPool(settings=ctx.settings))
        pool_holder[0].poll_and_dispatch_once(ctx)

    def _run_translation_dispatch(ctx: WorkerContext) -> None:
        if not translation_pool_holder:
            translation_pool_holder.append(TranslationWorkerPool(settings=ctx.settings))
        translation_pool_holder[0].poll_and_dispatch_once(ctx)

    def _run_org_exports_dispatch(ctx: WorkerContext) -> None:
        if not export_pool_holder:
            export_pool_holder.append(OrgExportWorkerPool())
        export_pool_holder[0].poll_and_dispatch_once(ctx)

    def _run_system_alert_evaluation(ctx: WorkerContext) -> None:
        dispatcher = alert_dispatcher_holder[0] if alert_dispatcher_holder else None
        run_system_alert_evaluation_once(ctx, webhook_dispatcher=dispatcher)

    return [
        WorkerTask(
            name="orphan_media_asset_gc",
            interval_seconds=settings.orphan_asset_gc_interval_seconds,
            run_once=run_orphan_asset_gc_once,
        ),
        WorkerTask(
            name="workspace_trash_gc",
            interval_seconds=settings.workspace_trash_gc_interval_seconds,
            run_once=run_workspace_trash_gc_once,
        ),
        WorkerTask(
            name="nightly_counter_reconciliation",
            interval_seconds=settings.counter_reconciliation_interval_seconds,
            run_once=run_nightly_counter_reconciliation_once,
        ),
        WorkerTask(
            name="testcase_gen_dispatcher",
            interval_seconds=settings.testgen_poll_interval_seconds,
            run_once=_run_testcase_gen_dispatch,
        ),
        WorkerTask(
            name="testcase_gen_staging_gc",
            interval_seconds=settings.testgen_staging_gc_interval_seconds,
            run_once=run_staging_gc_once,
        ),
        WorkerTask(
            name="translation_dispatcher",
            interval_seconds=settings.translate_poll_interval_seconds,
            run_once=_run_translation_dispatch,
        ),
        WorkerTask(
            name="org_exports_builder",
            interval_seconds=settings.org_export_poll_interval_seconds,
            run_once=_run_org_exports_dispatch,
        ),
        WorkerTask(
            name="org_exports_gc",
            interval_seconds=settings.org_export_gc_interval_seconds,
            run_once=run_org_exports_gc_once,
        ),
        WorkerTask(
            name="system_alert_evaluator",
            interval_seconds=settings.alert_eval_interval_seconds,
            run_once=_run_system_alert_evaluation,
        ),
        WorkerTask(
            name="contest_lifecycle_manager",
            interval_seconds=settings.contest_lifecycle_interval_seconds,
            run_once=run_contest_lifecycle_once,
        ),
        WorkerTask(
            name="contest_rejudge_dispatcher",
            interval_seconds=settings.contest_rejudge_poll_interval_seconds,
            run_once=drain_contest_rejudge_queues_once,
        ),
        WorkerTask(
            name="live_session_watchdog",
            interval_seconds=settings.live_session_watchdog_interval_seconds,
            run_once=run_live_session_watchdog_once,
        ),
        WorkerTask(
            name="whiteboard_snapshot_gc",
            interval_seconds=settings.whiteboard_snapshot_gc_interval_seconds,
            run_once=run_whiteboard_snapshot_gc_once,
        ),
    ]


def build_default_result_dispatcher(
    redis_clients: RedisClients,
    settings: Settings,
    session_factory: sessionmaker[Session] | None = None,
    *,
    clock: ClockFn | None = None,
) -> ResultDispatcher:
    dispatcher = ResultDispatcher()
    dispatcher.register(
        "custom_run",
        make_custom_run_result_handler(
            redis_clients.cache,
            result_ttl_seconds=settings.custom_run_result_ttl_seconds,
        ),
    )
    dispatcher.register(
        "batch_run",
        make_batch_run_result_handler(
            redis_clients.cache,
            result_ttl_seconds=settings.testgen_batch_result_ttl_seconds,
        ),
    )
    if session_factory is not None:
        dispatcher.register(
            "submission",
            make_submission_result_handler(
                session_factory,
                redis_clients.cache,
                settings=settings,
                clock=clock,
            ),
        )
    return dispatcher


class WorkerRuntime:
    def __init__(
        self,
        settings: Settings,
        tasks: list[WorkerTask] | None = None,
        result_dispatcher: ResultDispatcher | None = None,
        enable_judge_result_consumer: bool = True,
    ) -> None:
        self._settings = settings
        self._service_name = settings.service_name or "api-worker"
        self._redactor = configure_logging(
            service_name=self._service_name,
            level=settings.api_log_level,
            secrets=settings.secret_values(),
        )
        self._db_engine = create_db_engine(settings)
        self._session_factory = create_session_factory(self._db_engine)
        self._redis_clients = create_redis_clients(settings)
        self._audit_recorder = DatabaseAuditRecorder(
            session_factory=self._session_factory,
            redactor=self._redactor,
        )
        self._context = WorkerContext(
            settings=settings,
            db_engine=self._db_engine,
            session_factory=self._session_factory,
            redis_clients=self._redis_clients,
            redactor=self._redactor,
            audit_recorder=self._audit_recorder,
        )
        self._stop_event = threading.Event()
        self._testcase_gen_pool = (
            TestcaseGenWorkerPool(settings=settings, stop_event=self._stop_event)
            if tasks is None
            else None
        )
        self._translation_pool = (
            TranslationWorkerPool(settings=settings, stop_event=self._stop_event)
            if tasks is None
            else None
        )
        self._org_export_pool = (
            OrgExportWorkerPool(stop_event=self._stop_event)
            if tasks is None
            else None
        )
        self._alert_webhook_dispatcher = (
            AlertWebhookDispatcher(stop_event=self._stop_event)
            if tasks is None
            else None
        )
        self._http_metrics = HttpMetricsStore(
            service_name=self._service_name,
            redis_cache=self._redis_clients.cache,
        )
        self._tasks: list[WorkerTask] = (
            list(tasks)
            if tasks is not None
            else build_default_worker_tasks(
                settings,
                testcase_gen_pool=self._testcase_gen_pool,
                translation_pool=self._translation_pool,
                org_export_pool=self._org_export_pool,
                alert_webhook_dispatcher=self._alert_webhook_dispatcher,
            )
        )
        self._task_next_run: dict[str, float] = {}
        self._heartbeat_lock = threading.Lock()
        self._last_heartbeat: float | None = None
        self._last_consumer_heartbeat: float | None = None
        self._enable_judge_result_consumer = enable_judge_result_consumer
        self._result_dispatcher = (
            result_dispatcher
            if result_dispatcher is not None
            else build_default_result_dispatcher(
                self._redis_clients,
                settings,
                session_factory=self._session_factory,
                clock=self._context.clock,
            )
        )
        self._consumer_mq_client = (
            create_redis_mq_consumer_client(
                settings,
                block_ms=settings.judge_result_block_ms,
            )
            if enable_judge_result_consumer
            else None
        )
        self._result_consumer = (
            JudgeResultConsumer(
                redis_mq=self._consumer_mq_client,
                stream=settings.judge_result_stream,
                group=settings.judge_result_consumer_group,
                dispatcher=self._result_dispatcher,
                stop_event=self._stop_event,
                on_heartbeat=self._record_consumer_heartbeat,
                block_ms=settings.judge_result_block_ms,
                autoclaim_idle_ms=settings.judge_result_autoclaim_idle_ms,
                autoclaim_interval_seconds=settings.judge_result_autoclaim_interval_seconds,
            )
            if self._consumer_mq_client is not None
            else None
        )
        self._consumer_thread: threading.Thread | None = None
        self._http_server: ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None

    def register_task(self, task: WorkerTask) -> None:
        self._tasks.append(task)

    def register_result_handler(self, job_type: str, handler: ResultHandler) -> None:
        self._result_dispatcher.register(job_type, handler)

    def stop(self) -> None:
        self._stop_event.set()

    def _record_heartbeat(self) -> None:
        with self._heartbeat_lock:
            self._last_heartbeat = time.monotonic()
        record_worker_heartbeat_in_redis(
            self._redis_clients.cache,
            service_name=self._service_name,
        )

    def _current_heartbeat_age_seconds(self) -> float | None:
        with self._heartbeat_lock:
            hb = self._last_heartbeat
        if hb is None:
            return None
        return max(0.0, time.monotonic() - hb)

    def render_metrics(self) -> str:
        return render_prometheus_metrics(
            service_name=self._service_name,
            db_engine=self._db_engine,
            redis_cache=self._redis_clients.cache,
            http_collector=self._http_metrics,
            worker_heartbeat_age_seconds=self._current_heartbeat_age_seconds(),
        )

    def _record_consumer_heartbeat(self) -> None:
        with self._heartbeat_lock:
            self._last_consumer_heartbeat = time.monotonic()

    def _check_heartbeat(self) -> DependencyStatus:
        max_age_ms = int(self._settings.api_worker_heartbeat_max_age_seconds * 1000)
        with self._heartbeat_lock:
            hb = self._last_heartbeat
        if hb is None:
            return DependencyStatus(
                status="error",
                max_age_ms=max_age_ms,
                error="worker loop has not started",
            )
        age_ms = max(0, int((time.monotonic() - hb) * 1000))
        if age_ms > max_age_ms:
            return DependencyStatus(
                status="error",
                age_ms=age_ms,
                max_age_ms=max_age_ms,
                error=f"worker heartbeat stale ({age_ms}ms > {max_age_ms}ms)",
            )
        return DependencyStatus(status="ok", age_ms=age_ms, max_age_ms=max_age_ms)

    def _check_consumer_heartbeat(self) -> DependencyStatus:
        max_age_ms = int(self._settings.api_worker_heartbeat_max_age_seconds * 1000)
        if self._consumer_thread is not None and not self._consumer_thread.is_alive():
            return DependencyStatus(
                status="error",
                max_age_ms=max_age_ms,
                error="judge result consumer thread is not alive",
            )
        with self._heartbeat_lock:
            hb = self._last_consumer_heartbeat
        if hb is None:
            return DependencyStatus(
                status="error",
                max_age_ms=max_age_ms,
                error="judge result consumer loop has not started",
            )
        age_ms = max(0, int((time.monotonic() - hb) * 1000))
        if age_ms > max_age_ms:
            return DependencyStatus(
                status="error",
                age_ms=age_ms,
                max_age_ms=max_age_ms,
                error=f"judge result consumer heartbeat stale ({age_ms}ms > {max_age_ms}ms)",
            )
        return DependencyStatus(status="ok", age_ms=age_ms, max_age_ms=max_age_ms)

    def evaluate_ready(self) -> tuple[int, dict[str, Any]]:
        extra_checks: dict[str, Callable[[], DependencyStatus]] = {
            "worker_loop": self._check_heartbeat,
        }
        if self._enable_judge_result_consumer:
            extra_checks["judge_result_consumer"] = self._check_consumer_heartbeat
        status_code, report = evaluate_readiness(
            probes={
                "mysql": lambda: check_mysql(self._db_engine),
                "redis_cache": lambda: check_redis(self._redis_clients.cache),
                "redis_mq": lambda: check_redis(self._redis_clients.mq),
            },
            redactor=self._redactor,
            extra_checks=extra_checks,
        )
        return status_code, report.to_dict()

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        runtime = self

        class WorkerHealthHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/metrics":
                    body = runtime.render_metrics().encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", PROMETHEUS_CONTENT_TYPE)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                started = time.monotonic()
                status_code = int(HTTPStatus.INTERNAL_SERVER_ERROR)
                label_path = "/__unmatched__"
                try:
                    if path == "/healthz":
                        label_path = "/healthz"
                        status_code = int(HTTPStatus.OK)
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "service": runtime._service_name},
                        )
                    elif path == "/readyz":
                        label_path = "/readyz"
                        code, payload = runtime.evaluate_ready()
                        status_code = int(code)
                        self._send_json(code, payload)
                    else:
                        status_code = int(HTTPStatus.NOT_FOUND)
                        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not found"})
                finally:
                    runtime._http_metrics.observe_http_request(
                        method="GET",
                        path=label_path,
                        status_code=status_code,
                        duration_seconds=time.monotonic() - started,
                    )

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                logger.debug(
                    "worker http request",
                    extra={"http_message": format % args},
                )

        return WorkerHealthHandler

    def _start_http_server(self) -> None:
        host, port = self._settings.worker_bind_address()
        server = ThreadingHTTPServer((host, port), self._build_handler())
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="api-worker-http",
            daemon=True,
        )
        thread.start()
        self._http_server = server
        self._http_thread = thread
        logger.info("api-worker health server started", extra={"bind_addr": f"{host}:{port}"})

    def _run_due_tasks(self) -> None:
        now = time.monotonic()
        for task in self._tasks:
            if self._stop_event.is_set():
                break
            due_at = self._task_next_run.get(task.name, 0.0)
            if now < due_at:
                continue
            try:
                task.run_once(self._context)
            except Exception:
                logger.exception("worker task failed", extra={"task_name": task.name})
            self._task_next_run[task.name] = time.monotonic() + task.interval_seconds

    def _start_result_consumer(self) -> None:
        if self._result_consumer is None:
            return
        thread = threading.Thread(
            target=self._result_consumer.run_forever,
            name="api-worker-judge-results",
            daemon=True,
        )
        thread.start()
        self._consumer_thread = thread

    def run_forever(self) -> None:
        self._start_result_consumer()
        self._start_http_server()
        self._record_heartbeat()
        logger.info("api-worker started", extra={"task_count": len(self._tasks)})
        interval = self._settings.api_worker_heartbeat_interval_seconds
        try:
            while not self._stop_event.is_set():
                self._run_due_tasks()
                self._record_heartbeat()
                wait_timeout = interval
                if self._task_next_run:
                    now = time.monotonic()
                    next_due = min(self._task_next_run.values())
                    wait_timeout = min(interval, max(0.2, next_due - now))
                self._stop_event.wait(timeout=wait_timeout)
        finally:
            self._shutdown()

    def _shutdown(self) -> None:
        self._stop_event.set()
        if self._alert_webhook_dispatcher is not None:
            self._alert_webhook_dispatcher.shutdown(wait=True, cancel_futures=True)
        if self._testcase_gen_pool is not None:
            self._testcase_gen_pool.shutdown(wait=True)
        if self._translation_pool is not None:
            self._translation_pool.shutdown(wait=True)
        if self._org_export_pool is not None:
            self._org_export_pool.shutdown(wait=True)
        if self._consumer_thread is not None:
            self._consumer_thread.join(timeout=5.0)
        if self._consumer_mq_client is not None:
            self._consumer_mq_client.close()
        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()
        if self._http_thread is not None:
            self._http_thread.join(timeout=5.0)
        self._redis_clients.close()
        self._db_engine.dispose()
        logger.info("api-worker stopped cleanly")


def main() -> None:
    settings = get_settings()
    if settings.service_name == "api":
        settings = settings.model_copy(update={"service_name": "api-worker"})

    runtime = WorkerRuntime(settings=settings)

    def _handle_signal(signum: int, _frame: Any) -> None:
        logger.info("shutdown signal received", extra={"signal": signal.Signals(signum).name})
        runtime.stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    runtime.run_forever()


if __name__ == "__main__":
    main()
