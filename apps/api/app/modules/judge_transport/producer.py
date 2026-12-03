from __future__ import annotations

import json
from typing import Any

from redis import Redis

from app.modules.judge_transport.contract import JOBS_STREAM_MAXLEN, STREAM_PAYLOAD_FIELD


def enqueue_judge_job(
    redis_mq: Redis,
    stream: str,
    envelope: dict[str, Any],
    *,
    maxlen: int = JOBS_STREAM_MAXLEN,
) -> str:
    encoded = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
    msg_id = redis_mq.xadd(
        stream,
        {STREAM_PAYLOAD_FIELD: encoded},
        maxlen=maxlen,
        approximate=True,
    )
    return str(msg_id)
