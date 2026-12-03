from __future__ import annotations

from dataclasses import dataclass

from redis import Redis

from app.core.config import Settings


@dataclass(frozen=True)
class RedisClients:
    cache: Redis
    mq: Redis

    def close(self) -> None:
        self.cache.close()
        self.mq.close()


def create_redis_clients(settings: Settings) -> RedisClients:
    timeout = settings.redis_socket_timeout_seconds
    cache = Redis(
        host=settings.redis_cache_host,
        port=settings.redis_cache_port,
        db=settings.redis_cache_db,
        password=settings.redis_cache_password.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
    )
    mq = Redis(
        host=settings.redis_mq_host,
        port=settings.redis_mq_port,
        db=settings.redis_mq_db,
        password=settings.redis_mq_password.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
    )
    return RedisClients(cache=cache, mq=mq)


def check_redis(client: Redis) -> None:
    if not client.ping():
        raise RuntimeError("redis ping returned falsy response")
