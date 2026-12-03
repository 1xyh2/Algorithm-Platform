from __future__ import annotations

import pytest

from app.core.config import Settings, get_settings


@pytest.fixture
def base_env() -> dict[str, str]:
    return {
        "APP_ENV": "test",
        "SERVICE_NAME": "api",
        "API_LOG_LEVEL": "info",
        "MYSQL_HOST": "mysql",
        "MYSQL_PORT": "3306",
        "MYSQL_DATABASE": "algorithm_platform",
        "MYSQL_USER": "algo_app",
        "MYSQL_PASSWORD": "test-mysql-password-secret",
        "REDIS_CACHE_HOST": "redis-cache",
        "REDIS_CACHE_PORT": "6379",
        "REDIS_CACHE_PASSWORD": "test-redis-cache-secret",
        "REDIS_MQ_HOST": "redis-mq",
        "REDIS_MQ_PORT": "6379",
        "REDIS_MQ_PASSWORD": "test-redis-mq-secret",
        "SESSION_SECRET_SALT": "test-session-salt-secret",
        "FORTUNE_SECRET_SALT": "test-fortune-salt-secret",
    }


@pytest.fixture
def sample_settings(base_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    get_settings.cache_clear()
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    settings = Settings()
    yield settings
    get_settings.cache_clear()
