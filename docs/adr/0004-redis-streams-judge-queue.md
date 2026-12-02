# Dedicated `redis-mq` Redis Streams over Language-Bound Queues and RabbitMQ

Status: accepted

We decouple `apps/api` (Python) from `services/judge-engine` (Go) using Redis Streams hosted in a dedicated `redis-mq` Docker container (`maxmemory-policy noeviction`, AOF `appendfsync everysec`), with versioned JSON (`schema_version: "1.0"`) envelopes across three priority job streams (`high`/`normal`/`low`), a DLQ stream, and per-caller Result Streams, hidden behind a minimal `JobTransport` Go interface.

## Considered Options

- **Celery / Asynq / RQ**: Language-bound task protocols (Python task envelopes, `pickle`, or internal Go Protobuf + Lua scripts) break cross-language interoperability and prevent third-party projects from reusing `Judge Engine`.
- **RabbitMQ (AMQP 0-9-1)**: Mature native DLX and Management UI, but the Erlang/OTP BEAM runtime adds ~150–250+ MiB baseline RAM and heavier client reconnection complexity for a lightweight Docker Compose deployment.
- **NATS JetStream**: Very lightweight (~20 MiB) with native `WorkQueue` retention, `InProgress()` lease extension, `BackOff`, and `Nats-Msg-Id` deduplication; deferred in favor of zero additional broker technology on Day 1, while explicitly preserved as a drop-in `JobTransport` swap target.
- **Dedicated `redis-mq` Redis Streams (chosen)**: Zero new infrastructure stack beyond Redis (~20 MiB RAM), official `redis-py` and `go-redis` clients, strict eviction isolation from `redis-cache`, and transparent recovery mechanics.

## Consequences

- `redis-mq` must never be merged with `redis-cache` (`allkeys-lru`), preventing stream keys from being evicted under memory pressure.
- Because `XREADGROUP` applies `COUNT` independently per stream, strict priority and low-latency `Custom Run` isolation are enforced in Go via dedicated worker slot allocation: 1 Job = 1 Sandbox Slot, 1 reserved fast slot for `judge:jobs:high`, general slots polling `high → normal → low`, and `low` (`batch_run` / `Test Case Generator`) capped at `max(1, floor(N * 0.25))`.
- Workers renew active job leases every 15s using `XCLAIM <stream> <group> <self> 0 <id> IDLE 0 JUSTID` (which resets idle time without incrementing the delivery count), enabling a 45s `XAUTOCLAIM` crash recovery window without false redelivery of long `Submission`s; jobs exceeding 3 deliveries move to `judge:jobs:dlq` and emit a terminal `SE` event to `reply_to`.
