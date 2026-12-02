from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.logging import configure_logging
from app.core.redis_clients import create_redis_clients
from app.modules.health.router import router as health_router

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

        app.state.settings = resolved_settings
        app.state.redactor = redactor
        app.state.db_engine = engine
        app.state.session_factory = session_factory
        app.state.redis_clients = redis_clients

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
    app.include_router(health_router)
    return app
