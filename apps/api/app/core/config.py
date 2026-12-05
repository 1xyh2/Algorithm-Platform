from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import unquote, urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.connection import parse_url as parse_redis_url
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "production"
    app_base_url: str | None = None
    service_name: str = "api"
    api_log_level: Literal["debug", "info", "warn", "warning", "error"] = "info"
    uvicorn_workers: int = Field(default=4, ge=1, le=32)

    mysql_host: str = "mysql"
    mysql_port: int = Field(default=3306, ge=1, le=65535)
    mysql_database: str = "algorithm_platform"
    mysql_user: str = "algo_app"
    mysql_password: SecretStr
    database_url: SecretStr | None = None

    db_pool_size: int = Field(default=8, ge=1, le=100)
    db_max_overflow: int = Field(default=8, ge=0, le=100)
    db_pool_recycle: int = Field(default=1800, ge=60)
    db_connect_timeout_seconds: float = Field(default=3.0, gt=0.0, le=30.0)

    redis_cache_host: str = "redis-cache"
    redis_cache_port: int = Field(default=6379, ge=1, le=65535)
    redis_cache_password: SecretStr
    redis_cache_db: int = Field(default=0, ge=0, le=15)

    redis_mq_host: str = "redis-mq"
    redis_mq_port: int = Field(default=6379, ge=1, le=65535)
    redis_mq_password: SecretStr
    redis_mq_db: int = Field(default=0, ge=0, le=15)

    redis_realtime_url: SecretStr | None = None

    redis_socket_timeout_seconds: float = Field(default=2.0, gt=0.0, le=30.0)

    session_secret_salt: SecretStr
    fortune_secret_salt: SecretStr
    cookie_secure: bool = True
    session_cookie_name: str = "algo_session"
    session_ttl_seconds: int = Field(default=7 * 24 * 60 * 60, ge=60, le=30 * 24 * 60 * 60)
    forwarded_allow_ips: str = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    bootstrap_super_admin_username: str = "admin"
    bootstrap_super_admin_display_name: str = "Platform Super Admin"
    bootstrap_super_admin_password: SecretStr | None = None
    bootstrap_super_admin_must_change_password: bool = False

    testcases_dir: str = "/data/testcases"
    assets_dir: str = "/data/assets"
    staging_dir: str = "/data/staging"
    exports_dir: str = "/data/exports"
    backups_dir: str = "/backups"
    data_disk_path: str = "/data"

    backup_alert_enabled: bool = False
    backup_max_age_hours: float = Field(default=26.0, gt=0.0, le=720.0)
    restic_password: SecretStr | None = None
    restic_remote_password: SecretStr | None = None
    alert_webhook_url: SecretStr | None = None
    alert_webhook_format: Literal["json", "slack", "feishu", "dingtalk", "wecom"] = "json"
    alert_webhook_timeout_seconds: float = Field(default=5.0, gt=0.5, le=30.0)
    alert_webhook_max_retries: int = Field(default=2, ge=0, le=5)
    alert_eval_interval_seconds: float = Field(default=30.0, gt=0.5, le=3600.0)
    alert_cooldown_seconds: int = Field(default=900, ge=1, le=86400)
    alert_se_min_samples: int = Field(default=10, ge=1, le=10000)
    alert_normal_backlog_sustained_seconds: float = Field(default=120.0, ge=0.0, le=3600.0)
    alert_ws_4408_delta_threshold: int = Field(default=5, ge=1, le=100000)
    alert_ws_4408_window_seconds: int = Field(default=300, ge=10, le=86400)
    judge_engine_http_url: str = "http://judge-engine:8080"
    api_worker_internal_url: str = "http://api-worker:8001"

    org_export_ttl_hours: int = Field(default=24, ge=1, le=720)
    org_export_poll_interval_seconds: float = Field(default=2.0, gt=0.1, le=60.0)
    org_export_gc_interval_seconds: float = Field(default=3600.0, gt=1.0, le=86400.0)
    org_judge_inflight_ttl_seconds: int = Field(default=180, ge=10, le=3600)

    asset_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    asset_upload_rate_limit: int = Field(default=30, ge=1, le=10000)
    asset_upload_rate_window_seconds: int = Field(default=3600, ge=60, le=86400)
    orphan_asset_max_age_hours: int = Field(default=24, ge=1, le=720)
    orphan_asset_gc_interval_seconds: float = Field(default=3600.0, gt=1.0, le=86400.0)
    workspace_trash_retention_days: int = Field(default=30, ge=1, le=365)
    workspace_trash_gc_interval_seconds: float = Field(default=3600.0, gt=1.0, le=86400.0)

    api_worker_http_addr: str = "0.0.0.0:8001"
    api_worker_heartbeat_interval_seconds: float = Field(default=5.0, gt=0.1, le=60.0)
    api_worker_heartbeat_max_age_seconds: float = Field(default=20.0, gt=0.5, le=300.0)

    judge_result_stream: str = "judge:results:algorithm-platform"
    judge_result_consumer_group: str = "api-worker"
    judge_result_block_ms: int = Field(default=1000, ge=50, le=10000)
    judge_result_autoclaim_idle_ms: int = Field(default=30000, ge=1000, le=300000)
    judge_result_autoclaim_interval_seconds: float = Field(default=10.0, gt=0.1, le=300.0)

    custom_run_result_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    custom_run_inflight_ttl_seconds: int = Field(default=45, ge=5, le=300)
    custom_run_rate_limit_max_runs: int = Field(default=10, ge=1, le=1000)
    custom_run_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    custom_run_cooldown_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    custom_run_sse_keepalive_seconds: float = Field(default=10.0, gt=0.1, le=60.0)
    custom_run_sse_timeout_seconds: float = Field(default=60.0, gt=1.0, le=300.0)

    submission_rate_limit_max_submissions: int = Field(default=10, ge=1, le=1000)
    submission_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    submission_cooldown_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    submission_sse_keepalive_seconds: float = Field(default=10.0, gt=0.1, le=60.0)
    submission_sse_timeout_seconds: float = Field(default=150.0, gt=1.0, le=300.0)
    counter_reconciliation_interval_seconds: float = Field(default=86400.0, gt=1.0, le=604800.0)
    contest_lifecycle_interval_seconds: float = Field(default=5.0, gt=0.1, le=300.0)
    contest_rejudge_poll_interval_seconds: float = Field(default=1.0, gt=0.1, le=60.0)
    contest_rejudge_inflight_ttl_seconds: int = Field(default=300, ge=30, le=3600)

    live_session_watchdog_interval_seconds: float = Field(default=30.0, gt=0.5, le=3600.0)
    live_session_max_duration_seconds: int = Field(default=4 * 3600, ge=60, le=86400)
    live_session_teacher_idle_seconds: int = Field(default=30 * 60, ge=30, le=86400)
    live_session_student_grace_seconds: float = Field(default=30.0, gt=0.1, le=300.0)
    live_session_ws_ping_interval_seconds: float = Field(default=20.0, gt=0.5, le=300.0)
    live_session_ws_idle_timeout_seconds: float = Field(default=45.0, gt=1.0, le=600.0)
    live_session_ws_send_timeout_seconds: float = Field(default=3.0, gt=0.1, le=60.0)
    whiteboard_snapshot_retention_days: int = Field(default=30, ge=1, le=365)
    whiteboard_snapshot_gc_interval_seconds: float = Field(default=3600.0, gt=1.0, le=86400.0)

    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_testgen_model: str = "deepseek-chat"
    llm_translate_model: str = "deepseek-chat"
    llm_timeout_seconds: float = Field(default=60.0, gt=1.0, le=300.0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    testgen_max_concurrency: int = Field(default=2, ge=1, le=8)
    testgen_poll_interval_seconds: float = Field(default=1.0, gt=0.1, le=60.0)
    testgen_staging_dir: str | None = None
    testgen_staging_ttl_hours: int = Field(default=24, ge=1, le=720)
    testgen_staging_gc_interval_seconds: float = Field(default=3600.0, gt=1.0, le=86400.0)
    testgen_default_org_max_low_inflight: int = Field(default=2, ge=1, le=16)
    testgen_batch_result_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    testgen_batch_wait_timeout_seconds: float = Field(default=300.0, gt=5.0, le=600.0)

    translate_max_concurrency: int = Field(default=2, ge=1, le=8)
    translate_poll_interval_seconds: float = Field(default=0.5, gt=0.1, le=60.0)
    translate_lock_ttl_seconds: int = Field(default=180, ge=30, le=600)
    translate_status_ttl_seconds: int = Field(default=7 * 24 * 60 * 60, ge=300, le=30 * 24 * 60 * 60)

    @field_validator("alert_webhook_format", mode="before")
    @classmethod
    def _normalize_alert_webhook_format(cls, value: object) -> object:
        if value is None:
            return "json"
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "json"
        return value

    @field_validator(
        "mysql_password",
        "redis_cache_password",
        "redis_mq_password",
        "session_secret_salt",
        "fortune_secret_salt",
    )
    @classmethod
    def _reject_blank_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("secret setting must not be blank")
        return value

    @field_validator("app_base_url", mode="before")
    @classmethod
    def _normalize_optional_app_base_url(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("app_base_url", mode="after")
    @classmethod
    def _validate_app_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("APP_BASE_URL must be a valid http:// or https:// URL with a hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("APP_BASE_URL must not contain credentials")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("APP_BASE_URL has an invalid port") from exc
        if port is not None and not (1 <= port <= 65535):
            raise ValueError("APP_BASE_URL port out of range")
        return value

    @field_validator("redis_realtime_url", mode="before")
    @classmethod
    def _normalize_optional_redis_realtime_url(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        if isinstance(value, SecretStr):
            cleaned = value.get_secret_value().strip()
            return SecretStr(cleaned) if cleaned else None
        return value

    @model_validator(mode="after")
    def _validate_redis_realtime_isolation(self) -> Settings:
        raw_url = self.effective_redis_realtime_url()
        if not raw_url:
            return self
        url_parts = urlparse(raw_url)
        scheme = url_parts.scheme.lower()
        if scheme not in ("redis", "rediss", "unix"):
            raise ValueError(
                "REDIS_REALTIME_URL must be a valid redis://, rediss://, or unix:// URL"
            )
        try:
            parsed_kwargs = parse_redis_url(raw_url)
        except ValueError as exc:
            raise ValueError(f"REDIS_REALTIME_URL is invalid: {exc}") from exc

        raw_db = parsed_kwargs.get("db", 0)
        try:
            rt_db = int(raw_db) if raw_db is not None else 0
        except (TypeError, ValueError) as exc:
            raise ValueError("REDIS_REALTIME_URL database index must be an integer") from exc
        if not (0 <= rt_db <= 15):
            raise ValueError("REDIS_REALTIME_URL database index out of range")

        rt_path: str | None = None
        rt_host = ""
        rt_port: int | None = None
        if scheme == "unix":
            raw_path = parsed_kwargs.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("REDIS_REALTIME_URL unix:// URL must specify a socket path")
            rt_path = raw_path.strip()
        else:
            raw_host = parsed_kwargs.get("host")
            if not isinstance(raw_host, str) or not raw_host.strip():
                raise ValueError(
                    "REDIS_REALTIME_URL must be a valid redis:// or rediss:// URL with a hostname"
                )
            raw_path_db = unquote(url_parts.path or "").replace("/", "").strip()
            if raw_path_db and not raw_path_db.isdigit():
                raise ValueError("REDIS_REALTIME_URL database index must be an integer")
            rt_host = raw_host.strip().lower()
            raw_port = parsed_kwargs.get("port", 6379)
            try:
                rt_port = int(raw_port) if raw_port is not None else 6379
            except (TypeError, ValueError) as exc:
                raise ValueError("REDIS_REALTIME_URL has an invalid port") from exc
            if not (1 <= rt_port <= 65535):
                raise ValueError("REDIS_REALTIME_URL port out of range")

        mq_host = unquote(self.redis_mq_host).strip().lower()
        cache_host = unquote(self.redis_cache_host).strip().lower()
        mq_path = mq_host if mq_host.startswith("/") else None
        same_unix_as_mq = rt_path is not None and mq_path is not None and rt_path == mq_path
        same_host_port_as_mq = (
            rt_path is None and rt_host == mq_host and rt_port == self.redis_mq_port
        )
        mq_distinct_from_cache = mq_host != cache_host or self.redis_mq_port != self.redis_cache_port
        if (
            rt_host == "redis-mq"
            or (same_host_port_as_mq and (mq_distinct_from_cache or rt_db == self.redis_mq_db))
            or (same_unix_as_mq and (mq_distinct_from_cache or rt_db == self.redis_mq_db))
        ):
            raise ValueError(
                "REDIS_REALTIME_URL must not target redis-mq (ADR-0004 isolation boundary)"
            )
        return self

    def trusted_ws_origins(self) -> tuple[str, ...]:
        raw = (self.app_base_url or "").strip()
        if not raw:
            return ()
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.hostname:
            return ()
        host = parsed.hostname.lower()
        host_part = f"[{host}]" if ":" in host else host
        origin = f"{parsed.scheme.lower()}://{host_part}"
        if parsed.port is not None:
            origin = f"{origin}:{parsed.port}"
        return (origin,)

    def effective_redis_realtime_url(self) -> str | None:
        if self.redis_realtime_url is None:
            return None
        cleaned = self.redis_realtime_url.get_secret_value().strip()
        return cleaned or None

    def sqlalchemy_url(self) -> URL:
        if self.database_url is not None and self.database_url.get_secret_value().strip():
            return make_url(self.database_url.get_secret_value().strip())
        return URL.create(
            drivername="mysql+pymysql",
            username=self.mysql_user,
            password=self.mysql_password.get_secret_value(),
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        )

    def secret_values(self) -> tuple[str, ...]:
        values: list[str] = []
        for secret in (
            self.mysql_password,
            self.redis_cache_password,
            self.redis_mq_password,
            self.session_secret_salt,
            self.fortune_secret_salt,
        ):
            raw = secret.get_secret_value()
            if raw:
                values.append(raw)
        if self.bootstrap_super_admin_password is not None:
            raw_admin_pw = self.bootstrap_super_admin_password.get_secret_value()
            if raw_admin_pw:
                values.append(raw_admin_pw)
        if self.llm_api_key is not None:
            raw_llm_key = self.llm_api_key.get_secret_value()
            if raw_llm_key:
                values.append(raw_llm_key)
        if self.alert_webhook_url is not None:
            raw_webhook_url = self.alert_webhook_url.get_secret_value().strip()
            if raw_webhook_url:
                values.append(raw_webhook_url)
        if self.restic_password is not None:
            raw_restic_pw = self.restic_password.get_secret_value()
            if raw_restic_pw:
                values.append(raw_restic_pw)
        if self.restic_remote_password is not None:
            raw_restic_remote_pw = self.restic_remote_password.get_secret_value()
            if raw_restic_remote_pw:
                values.append(raw_restic_remote_pw)
        if self.database_url is not None:
            raw_url = self.database_url.get_secret_value().strip()
            if raw_url:
                parsed = make_url(raw_url)
                if parsed.password:
                    values.append(parsed.password)
        raw_rt_url = self.effective_redis_realtime_url()
        if raw_rt_url:
            values.append(raw_rt_url)
            parsed_rt = urlparse(raw_rt_url)
            if parsed_rt.password:
                values.append(parsed_rt.password)
            try:
                decoded_pw = parse_redis_url(raw_rt_url).get("password")
            except ValueError:
                decoded_pw = None
            if isinstance(decoded_pw, str) and decoded_pw:
                values.append(decoded_pw)
        return tuple(dict.fromkeys(values))

    def worker_bind_address(self) -> tuple[str, int]:
        return parse_host_port(self.api_worker_http_addr)

    def is_llm_configured(self) -> bool:
        base_url = (self.llm_base_url or "").strip()
        api_key = self.llm_api_key.get_secret_value().strip() if self.llm_api_key is not None else ""
        return bool(base_url and api_key)

    def effective_testgen_staging_dir(self) -> str:
        override = (self.testgen_staging_dir or "").strip()
        return override or self.staging_dir

    def effective_alert_webhook_url(self) -> str:
        if self.alert_webhook_url is None:
            return ""
        return self.alert_webhook_url.get_secret_value().strip()

    def is_alert_webhook_configured(self) -> bool:
        return bool(self.effective_alert_webhook_url())


def parse_host_port(addr: str) -> tuple[str, int]:
    raw = addr.strip()
    if ":" not in raw:
        raise ValueError(f"expected host:port, got {addr!r}")
    host_part, port_part = raw.rsplit(":", 1)
    host = host_part.strip() or "0.0.0.0"
    port = int(port_part.strip())
    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range: {port}")
    return host, port


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
