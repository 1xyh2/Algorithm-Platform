from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.clock import get_clock_now
from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.logging import configure_logging
from app.core.redis_clients import (
    create_async_redis_cache,
    create_async_redis_realtime,
    create_redis_clients,
)
from app.models.org_user import utc_now
from app.modules.assignments.router import router as assignments_router
from app.modules.attendance.router import router as attendance_router
from app.modules.audit.context import AuditContextMiddleware
from app.modules.audit.recorder import DatabaseAuditRecorder
from app.modules.audit.router import router as audit_router
from app.modules.auth.audit import StructuredLogAuditRecorder
from app.modules.auth.context_router import router as rbac_context_router
from app.modules.auth.errors import register_api_error_handlers
from app.modules.auth.rbac import (
    MustChangePasswordMiddleware,
    SessionCookieRefreshMiddleware,
)
from app.modules.auth.router import router as auth_router
from app.modules.contests.router import router as contests_router
from app.modules.custom_runs.router import router as custom_runs_router
from app.modules.discussions.router import router as discussions_router
from app.modules.governance.router import router as governance_router
from app.modules.health.router import router as health_router
from app.modules.homepages.router import router as homepages_router
from app.modules.import_tokens.router import router as import_tokens_router
from app.modules.importer.router import router as importer_router
from app.modules.live_sessions.hub import SessionHub
from app.modules.live_sessions.router import router as live_sessions_router
from app.modules.moderation.router import router as moderation_router
from app.modules.ops.metrics import HttpMetricsStore, MetricsMiddleware
from app.modules.ops.router import router as ops_router
from app.modules.org_exports.router import router as org_exports_router
from app.modules.orgs.admin_router import router as admin_orgs_router
from app.modules.orgs.org_router import router as org_provisioning_router
from app.modules.orgs.teach_router import router as teach_classes_router
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.assets_router import router as media_assets_router
from app.modules.problems.router import router as problems_router
from app.modules.problems.tags_router import router as topic_tags_router
from app.modules.profiles.router import router as profiles_router
from app.modules.submissions.router import router as submissions_router
from app.modules.templates.router import router as templates_router
from app.modules.testcase_gen.router import router as testcase_gen_router
from app.modules.translation.router import router as translation_router
from app.modules.workspace.router import router as workspace_router

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        redactor = configure_logging(
            service_name=resolved_settings.service_name,
            level=resolved_settings.api_log_level,
            secrets=resolved_settings.secret_values(),
        )
        engine = create_db_engine(resolved_settings)
        session_factory = create_session_factory(engine)
        redis_clients = create_redis_clients(resolved_settings)
        async_redis_cache = create_async_redis_cache(resolved_settings)
        async_redis_realtime = create_async_redis_realtime(resolved_settings)
        live_session_hub = SessionHub(
            async_redis_realtime=async_redis_realtime,
            async_redis_cache=async_redis_cache,
            sync_redis_cache=redis_clients.cache,
            session_factory=session_factory,
            settings=resolved_settings,
            clock=lambda: get_clock_now(app_state=app.state),
        )

        app.state.settings = resolved_settings
        app.state.redactor = redactor
        app.state.db_engine = engine
        app.state.session_factory = session_factory
        app.state.redis_clients = redis_clients
        app.state.async_redis_cache = async_redis_cache
        app.state.async_redis_realtime = async_redis_realtime
        app.state.live_session_hub = live_session_hub
        app.state.audit_recorder = DatabaseAuditRecorder(
            session_factory=session_factory,
            redactor=redactor,
        )
        app.state.asset_storage = AssetStorage(resolved_settings.assets_dir)
        await live_session_hub.start()

        logger.info(
            "api startup complete",
            extra={
                "app_env": resolved_settings.app_env,
                "db_pool_size": resolved_settings.db_pool_size,
                "db_max_overflow": resolved_settings.db_max_overflow,
            },
        )
        try:
            yield
        finally:
            logger.info("api shutting down")
            await live_session_hub.close()
            await async_redis_realtime.aclose()
            await async_redis_cache.aclose()
            redis_clients.close()
            engine.dispose()

    app = FastAPI(
        title="Algorithm Platform API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if resolved_settings.app_env == "production" else "/docs",
        redoc_url=None if resolved_settings.app_env == "production" else "/redoc",
    )
    app.state.settings = resolved_settings
    app.state.clock = utc_now
    app.state.audit_recorder = StructuredLogAuditRecorder()
    app.state.asset_storage = AssetStorage(resolved_settings.assets_dir)
    app.state.metrics_collector = HttpMetricsStore(service_name=resolved_settings.service_name)
    register_api_error_handlers(app)
    app.add_middleware(SessionCookieRefreshMiddleware)
    app.add_middleware(MustChangePasswordMiddleware)
    app.add_middleware(AuditContextMiddleware)
    app.add_middleware(MetricsMiddleware)
    app.include_router(health_router)
    app.include_router(ops_router)
    app.include_router(auth_router)
    app.include_router(rbac_context_router)
    app.include_router(audit_router)
    app.include_router(admin_orgs_router)
    app.include_router(org_provisioning_router)
    app.include_router(org_exports_router)
    app.include_router(teach_classes_router)
    app.include_router(media_assets_router)
    app.include_router(topic_tags_router)
    app.include_router(importer_router)
    app.include_router(import_tokens_router)
    app.include_router(problems_router)
    app.include_router(governance_router)
    app.include_router(assignments_router)
    app.include_router(contests_router)
    app.include_router(attendance_router)
    app.include_router(live_sessions_router)
    app.include_router(moderation_router)
    app.include_router(templates_router)
    app.include_router(discussions_router)
    app.include_router(homepages_router)
    app.include_router(workspace_router)
    app.include_router(custom_runs_router)
    app.include_router(submissions_router)
    app.include_router(testcase_gen_router)
    app.include_router(translation_router)
    app.include_router(profiles_router)
    return app
