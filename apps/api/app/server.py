from __future__ import annotations

import os

import uvicorn

from app.core.config import get_settings
from app.core.logging import build_uvicorn_log_config


def main() -> None:
    settings = get_settings()
    host = os.environ.get("API_BIND_HOST", "0.0.0.0")
    port = int(os.environ.get("API_BIND_PORT", "8000"))
    log_config = build_uvicorn_log_config(
        service_name=settings.service_name,
        level=settings.api_log_level,
        secrets=settings.secret_values(),
    )
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=host,
        port=port,
        workers=settings.uvicorn_workers,
        log_config=log_config,
        access_log=True,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )


if __name__ == "__main__":
    main()
