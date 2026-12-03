from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.db import check_mysql
from app.core.redis_clients import check_redis
from app.modules.health.service import evaluate_readiness

router = APIRouter(tags=["health"])


def _healthz_payload(request: Request) -> dict[str, str]:
    service_name: str = request.app.state.settings.service_name
    return {"status": "ok", "service": service_name}


def _readyz_response(request: Request) -> JSONResponse:
    engine = request.app.state.db_engine
    redis_clients = request.app.state.redis_clients
    redactor = request.app.state.redactor
    status_code, report = evaluate_readiness(
        probes={
            "mysql": lambda: check_mysql(engine),
            "redis_cache": lambda: check_redis(redis_clients.cache),
            "redis_mq": lambda: check_redis(redis_clients.mq),
        },
        redactor=redactor,
    )
    return JSONResponse(status_code=status_code, content=report.to_dict())


@router.get("/healthz")
def healthz(request: Request) -> dict[str, str]:
    return _healthz_payload(request)


@router.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    return _readyz_response(request)


@router.get("/api/v1/healthz")
def api_v1_healthz(request: Request) -> dict[str, str]:
    return _healthz_payload(request)


@router.get("/api/v1/readyz")
def api_v1_readyz(request: Request) -> JSONResponse:
    return _readyz_response(request)
