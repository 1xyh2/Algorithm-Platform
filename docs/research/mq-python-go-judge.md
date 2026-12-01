# 跨语言消息队列调研：Python API (`apps/api`) 至独立 Go `Judge Engine` (`services/judge-engine`)

> **对应研究议题**：[`1xyh2/Algorithm-Platform#3`](https://github.com/1xyh2/Algorithm-Platform/issues/3)  
> **目标场景**：将主后端 Python API（`apps/api`）与独立、领域无关的 Go `Judge Engine`（`services/judge-engine`）解耦；基础设施已包含 MySQL 与 Redis，部署目标为轻量级 Docker Compose（单机/小集群，~30–200 并发教学与 `Contest` 场景），且 `Judge Engine` 需允许未来任意语言的第三方项目直接复用。

---

## 1. 结论先行（Executive Summary）

1. **排除语言绑定型任务队列（Celery / Asynq / RQ）**：这类框架在协议层或存储结构上深度绑定特定语言生态，违背 `Judge Engine` 独立复用、多语言接入的边界要求。
2. **三款语言无关 Broker 定位对比**：
   - **Redis Streams**：栈内已有技术，运维心智负担最低；配合独立 `redis-mq` 容器（关闭淘汰策略 `noeviction` + 开启 AOF 持久化）、三条优先级 Stream + 专用 worker 槽位、以及约 200 行 Go 代码封装 `XAUTOCLAIM` 恢复与 DLQ，即可在 30–200 并发规模下提供远超需求的吞吐与极低部署成本。
   - **NATS JetStream**：单 Go 静态二进制（极低内存占用），拥有最贴合长耗时评测任务的原语——`WorkQueue` 自动清理、`AckProgress`/`InProgress` 动态续租心跳（避免长 `Submission` 误重投）、原生 `BackOff` 重试与 `Nats-Msg-Id` 去重、以及开箱即用的 `:8222` HTTP 监控端点。
   - **RabbitMQ (AMQP 0-9-1)**：最成熟的原生死信交换机（DLX）、Quorum Queue `x-delivery-limit` 毒丸保护与内置 Web Management UI（`:15672`），但引入 Erlang/OTP BEAM 运行时带来更高的常驻内存开销与客户端重连复杂度，对当前轻量级 Docker Compose 场景偏重。
3. **本平台推荐方案**：
   - **默认首选：Redis Streams（独立 `redis-mq` 容器）**——零新增中间件技术栈，团队只需维护一套 Redis 运维体系；同时在 `services/judge-engine` 内抽象极简 `Transport` 接口，将传输层与评测核心解耦。
   - **明确备选 / Day-1 替代触发条件：NATS JetStream**——如果团队愿意在 Docker Compose 中引入一个轻量的 `nats:2-alpine` 容器，以换取原生 `InProgress` 租约续期、`WorkQueue` 自动删除与零手写 `XAUTOCLAIM`/重试退避逻辑，NATS JetStream 是工程体验最优雅的替代方案。
4. **评测结果回传模式推荐**：主链路采用 **Result Stream / 队列（异步解耦）**，确保 `apps/api` 重启期间不丢结果且天然支持逐测试点进度流式推送；对 `Custom Run` 可借助同一结果通道（或按 `job_id` 订阅）实现亚秒级交互体验；HTTP Callback Webhook 作为可选适配层，仅在未来外部第三方项目不愿维护 Broker 消费者时按需启用。

---

## 2. 为什么排除语言绑定型任务队列（Celery / Asynq / RQ）

`GLOSSARY.md` 明确要求 `Judge Engine` 是一个独立、可复用的编译与执行服务，不感知业务侧的用户、班级、题目或 `Contest`。如果选择语言绑定型任务队列，会在跨语言协作与第三方复用上产生结构性摩擦：

- **Celery（Python 生态）**：尽管 Celery Message Protocol Version 2 定义了基于 JSON 的 `headers` / `properties` / `body` 信封格式，但其核心语义仍围绕 Python 任务名（`task`）、Python 位置/关键字参数序列化（`args` / `kwargs` / `argsrepr` / `kwargsrepr`）及 `lang: "py"` 字段构建（[Celery Message Protocol 官方规范](https://docs.celeryq.dev/en/stable/internals/protocol.html)）。Go 侧没有官方维护的 worker 实现，社区移植库在协议演进、重试、Canvas 工作流（chain/chord）上长期存在兼容性缺口；未来若由 TypeScript/Java/Rust 服务调用 `Judge Engine`，也被迫拼接 Celery 私有信封。
- **Asynq（Go 生态）**：`hibiken/asynq` 是优秀的 Go + Redis 任务队列，但其内部消息体使用自有的 Protobuf 定义（[`internal/proto/asynq.proto` 中的 `TaskMessage`](https://github.com/hibiken/asynq/blob/master/internal/proto/asynq.proto)），且队列调度、重试、租约状态依赖内部硬编码的 Redis Keyspace 与大量自定义 Lua 脚本（[`internal/rdb/rdb.go`](https://github.com/hibiken/asynq/blob/master/internal/rdb/rdb.go)）。`apps/api`（Python）或其他语言的调用方没有官方客户端可用，若要入队必须依赖非官方移植库或逆向复刻内部 Lua 逻辑，升级风险极高。
- **RQ（Python 生态）**：默认面向 Python 函数对象与 `pickle` 序列化（[RQ 官方仓库](https://github.com/rq/rq)），天然无法被 Go 消费者安全解析。

**结论**：必须采用**标准化的语言无关消息中间件（Broker） + 显式版本化的跨语言消息契约（JSON / Protobuf）**。

---

## 3. 跨语言互操作性与消息契约分析

### 3.1 客户端生态与人体工学（Python 生产者 + Go 消费者 + 多语言扩展）

| 维度 | Redis Streams | RabbitMQ (AMQP 0-9-1) | NATS JetStream |
| :--- | :--- | :--- | :--- |
| **底层协议** | RESP（纯文本/二进制安全），各语言生态极度普及 | AMQP 0-9-1 开放标准二进制协议（[AMQP Concepts](https://www.rabbitmq.com/tutorials/amqp-concepts)） | 极简文本控制协议 + 二进制载荷 + 原生 Header |
| **Python 官方/主流客户端** | [`redis/redis-py`](https://github.com/redis/redis-py)（官方维护，同时原生支持同步与 `redis.asyncio`，无缝适配 FastAPI） | [`pika/pika`](https://github.com/pika/pika)（同步且**明确非线程安全**，见 [Pika FAQ](https://pika.readthedocs.io/en/stable/faq.html)）；异步推荐社区 [`mosquito/aio-pika`](https://github.com/mosquito/aio-pika)（支持 `asyncio` 与自动重连） | [`nats-io/nats.py`](https://github.com/nats-io/nats.py)（官方维护，原生 `asyncio`，天然适配 FastAPI / 现代异步 Python） |
| **Go 官方客户端** | [`redis/go-redis`](https://github.com/redis/go-redis)（官方维护 v9，内置连接池、自动重连、`context.Context` 完备） | [`rabbitmq/amqp091-go`](https://github.com/rabbitmq/amqp091-go)（官方维护，但 API 偏底层，断线重连与 Channel 恢复需应用层自行封装） | [`nats-io/nats.go`](https://github.com/nats-io/nats.go)（官方维护，与 Go 编写的 [`nats-server`](https://github.com/nats-io/nats-server) 同源，内置自动重连与现代 `jetstream` API） |
| **消息元数据/信封能力** | Stream 条目为扁平 `field -> value` 映射（[Redis Streams](https://redis.io/docs/latest/develop/data-types/streams/)），可将结构化载荷序列化到单一 `payload` 字段并辅以少量顶层路由字段 | 原生支持丰富的 `basic.properties`（`message_id`、`correlation_id`、`reply_to`、`content_type`、`priority`、`headers` 等） | 原生支持 Subject 路由、自定义 Header（含去重头 `Nats-Msg-Id`）与任意二进制载荷 |
| **未来第三方语言接入成本** | **极低**——几乎所有主流语言（JS/TS、Java、Rust、C#、PHP）均有官方或工业级 Redis 客户端 | **中等**——AMQP 0-9-1 客户端普及，但调用方需理解 Exchange / Binding / Queue / Channel 生命周期 | **极低**——NATS 官方统一维护 Go、Python、JS/TS、Rust、Java、C#、C 等多语言客户端，发布一条消息仅需指定 Subject + Payload |

### 3.2 跨语言契约建议：版本化 JSON（优先）+ 可选 Protobuf

无论底层选择哪种 Broker，建议 `services/judge-engine` 对外暴露**版本化 JSON（v1）** 作为默认载荷格式：

- **可读性与调试效率**：在 30–200 并发教学规模下，单条评测任务 JSON 载荷仅数 KB（源码 + 限制参数 + 测试集引用），JSON 编解码在 Go 和 Python 侧均为微秒级，非性能瓶颈；且用 `redis-cli` / `nats` CLI / RabbitMQ UI 可直接肉眼排查问题。
- **第三方零代码生成接入**：未来外部项目（例如某 Node.js 或 Java 工具）无需引入 `protoc` 工具链即可直接构造 JSON 入队。
- **演进预留**：在消息信封中保留 `schema_version`（如 `"1.0"`）与 `content_type`（默认 `"application/json"`），若未来需要极致紧凑传输，可平滑扩展 `"application/x-protobuf"`。

示例跨语言任务信封（领域无关，不含用户/班级/竞赛概念）：

```json
{
  "schema_version": "1.0",
  "job_id": "01J...",
  "caller_id": "algorithm-platform",
  "job_type": "custom_run",
  "priority": "high",
  "reply_to": "judge:results:algorithm-platform",
  "created_at": "2026-12-01T02:00:00Z",
  "payload": {
    "language": "cpp17",
    "source_code": "...",
    "time_limit_ms": 1000,
    "memory_limit_kb": 262144,
    "stdin": "1 2\n"
  }
}
```

---

## 4. 优先级隔离与流量防饿死设计

本平台存在三类延迟敏感度截然不同的 `Judge Engine` 工作负载：

1. **高优交互通道（High）**：`Custom Run`——学生在 Coding Workspace 点击运行自定义样例，期望在 **1–3 秒内**看到 stdout/stderr，对排队延迟极度敏感。
2. **标准评测通道（Normal）**：`Submission`——日常刷题、`Assignment` 与 `Contest` 提交；在 `Contest` 开赛/封榜前/交卷前易出现突发洪峰（Burst），单次评测可能包含 10–50 个测试点（总耗时数秒至十余秒）。
3. **低优批量通道（Low）**：`Test Case Generator`——批量运行标程生成测试数据，吞吐大但完全不敏感，绝不能阻塞 `Custom Run` 或 `Contest` `Submission`。

### 4.1 关键架构洞察：队列优先级 ≠ Worker 延迟隔离

一个极易被忽略的并发陷阱是：**仅靠单队列内的消息优先级（如 RabbitMQ Priority Queue），无法彻底保证 `Custom Run` 的低延迟。**

假设 `Judge Engine` 共有 4 个并发评测槽位（受限于宿主机 CPU 核数）。当 `Contest` 突发到来或 `Test Case Generator` 启动时，若 4 个槽位全部被正在执行 20 个测试点（每个耗时 5–10 秒）的 `Submission` 占满，即使新到达的 `Custom Run` 在队列中排在最前面，也必须**干等至少一个长耗时任务结束**才能开始执行。

因此，无论选用哪种 Broker，真正有效的隔离需要**双层保障**：
1. **队列/通道分离**（避免队头阻塞，且便于独立观测各车道积压）；
2. **Worker 槽位预留 / 并发配额**（例如总并发 $N$ 个槽位中，预留至少 1 个**快车道槽位**优先消费 `high`，仅在 `high` 为空时可短暂协助 `normal`；同时限制 `low` 通道的最大并发数不超过总槽位的 25%–30%）。

### 4.2 三大 Broker 的优先级实现对比

- **Redis Streams**：
  - 原生不支持单 Stream 内按消息优先级排序，需拆分为三条独立 Stream：`judge:jobs:high`、`judge:jobs:normal`、`judge:jobs:low`。
  - **关键陷阱**：根据 [Redis `XREADGROUP` 官方文档](https://redis.io/docs/latest/commands/xreadgroup/)，`COUNT` 参数作用于**每个 Stream 独立计数**。因此，一条 `XREADGROUP GROUP judge w1 COUNT 1 BLOCK 5000 STREAMS high normal low > > >` 在三条流均有消息时会**同时各取 1 条**，无法实现严格优先级！
  - **正确实现**：在 Go `Judge Engine` 中为不同通道启动独立 goroutine 池（如 Fast Pool 专职阻塞读 `high`，General Pool 采用「先非阻塞轮询 `high` → 再读 `normal` → 最后配额内读 `low`，全空则短阻塞」策略），既简单又能落实槽位隔离。
- **RabbitMQ (AMQP 0-9-1)**：
  - **单队列原生优先级**：根据 [RabbitMQ Priority Queues 官方文档](https://www.rabbitmq.com/docs/priority)，**Classic Queues** 支持通过声明参数 `x-max-priority`（范围 `1–255`，官方强烈建议设为 `2–4` 以控制内部多优先级子队列的 CPU/内存开销）按消息 `priority` 字段调度；自 **RabbitMQ 4.3** 起，**Quorum Queues** 也原生提供 32 级严格优先级（`0–31`），无需声明 `x-max-priority`。
  - **推荐做法**：即便支持单队列优先级，为配合上述 Worker 槽位隔离与 `basic.qos(prefetch_count=1)` 公平分发（[RabbitMQ Consumers](https://www.rabbitmq.com/docs/consumers)），仍建议拆分 `judge.high`、`judge.normal`、`judge.low` 三个队列，分别绑定对应消费者并发池。
- **NATS JetStream**：
  - **单 `WorkQueue` Stream + 多不相交（Disjoint）Pull Consumer**：在 JetStream 中，可创建单个 `RetentionPolicy: WorkQueue` 的 Stream `JUDGE_JOBS`，监听通配 Subject `judge.jobs.>`（[NATS Streams 文档](https://docs.nats.io/nats-concepts/jetstream/streams)）。在此之上，创建三个 `FilterSubject` 互不重叠的持久化 Pull Consumer，分别过滤 `judge.jobs.high`、`judge.jobs.normal`、`judge.jobs.low`（[NATS Consumers 文档](https://docs.nats.io/nats-concepts/jetstream/consumers)）。每个 Consumer 独立设置 `MaxAckPending`（即该车道的精确并发上限），天然实现「单一存储流 + 多车道独立配额与背压」。
  - **进阶能力**：NATS 2.11+ 通过 [ADR-42](https://github.com/nats-io/nats-architecture-and-design/blob/main/adr/ADR-42.md) 引入了 **Pull Consumer Priority Groups**（支持 `overflow`、`prioritized`、`pinned_client` 三种策略），可用于跨节点溢出扩容或主备 worker 调度。

---

## 5. 投递语义、容错恢复与结果回传

### 5.1 消费者组、确认机制、卡死任务恢复与死信处理（DLQ）

评测任务的一个显著特征是：**单个任务执行时间高度不确定**（`Custom Run` 可能 50ms 完成，而 50 个测试点且含多个 TLE 的 `Submission` 可能持续 30–60 秒，且沙箱异常可能导致 worker OOM / SIGKILL 崩溃）。

#### 1) Redis Streams
- **消费组与确认**：通过 `XGROUP CREATE <stream> <group> $ MKSTREAM` 创建消费组（[`XGROUP CREATE`](https://redis.io/docs/latest/commands/xgroup-create/)），Worker 使用 `XREADGROUP` 拉取消息后进入 **PEL（Pending Entries List）**，评测完成并写出结果后再执行 [`XACK`](https://redis.io/docs/latest/commands/xack/)。
- **卡死任务恢复**：若某 Go worker 崩溃，未 `XACK` 的消息会保留在 PEL 中。其他存活 worker 定时执行 [`XAUTOCLAIM`](https://redis.io/docs/latest/commands/xautoclaim/)（Redis 6.2+ 引入），自动接管空闲时间超过 `min-idle-time` 的消息；若部署 Redis 8.4+，[`XREADGROUP ... CLAIM <min-idle-time>`](https://redis.io/docs/latest/commands/xreadgroup/) 甚至可在一次往返中同时完成旧消息接管与新消息拉取。
- **关键短板（无原生心跳续租）**：Redis Streams 没有内建的「任务进行中续期」原语。如果合法的长 `Submission` 耗时超过 `min-idle-time`，`XAUTOCLAIM` 会误判其卡死并触发重复评测。**缓解措施**：将 `min-idle-time` 设置为略大于单任务最大硬超时（例如硬超时 90s，则 `min-idle-time = 120000ms`），或由 worker 定期对正在执行的 ID 刷新持有权（通过 `XCLAIM ... IDLE 0` 归零空闲计时器），同时确保结果写入侧按 `job_id` 幂等。
- **重试与死信（DLQ）**：Redis Streams **无原生 DLQ 与退避重试**。接管消息时可通过 [`XPENDING`](https://redis.io/docs/latest/commands/xpending/) 查询投递次数（delivery count）；当超过上限（如 3 次）时，应用代码将其 `XADD` 写入 `judge:jobs:dlq` 并对原消息执行 `XACK`。
- **内存裁剪与淘汰雷区（必读）**：
  - `XACK` 只会从 PEL 移除待确认记录，**不会删除 Stream 本体消息**（除非使用 Redis 8.2+ 新增的 `XACKDEL` 或显式裁剪），因此生产者每次 `XADD` 时必须配合近似裁剪 `MAXLEN ~ 10000`（[`XTRIM`](https://redis.io/docs/latest/commands/xtrim/)）。
  - **严重隐患**：若与业务缓存共用同一个 Redis 实例且配置了 `maxmemory-policy allkeys-lru`，内存吃紧时 Redis 可能**直接淘汰整个 Stream Key**（[Redis Eviction 文档](https://redis.io/docs/latest/develop/reference/eviction/)）！作为消息队列使用时，**强烈建议**在 Docker Compose 中单独起一个 `redis-mq` 容器，配置 `maxmemory-policy noeviction` 与 `appendonly yes` + `appendfsync everysec`（[Redis Persistence 文档](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)）。

#### 2) RabbitMQ (AMQP 0-9-1)
- **消费与确认**：竞争消费者模式 + 手动 `basic.ack` + `basic.qos(prefetch_count=1)` + 生产者端 Publisher Confirms（[RabbitMQ Confirms & Acknowledgements](https://www.rabbitmq.com/docs/confirms)）。
- **卡死任务恢复**：
  - **进程崩溃/网络断开**：基于 TCP 连接断开或 AMQP [Heartbeats](https://www.rabbitmq.com/docs/heartbeats)（默认 60s）检测，Broker **立即**将未确认消息重新入队，恢复速度极快。
  - **进程僵死（连接未断但不 ACK）**：由 `consumer_timeout`（默认 30 分钟，可通过队列参数 `x-consumer-timeout` 或策略按队列调短至如 3 分钟）强制回收并重投（[RabbitMQ Consumers](https://www.rabbitmq.com/docs/consumers)）。
- **重试与死信（DLQ）——业界标杆**：
  - 使用 [Quorum Queues](https://www.rabbitmq.com/docs/quorum-queues) 时，内置毒丸消息防护 `x-delivery-limit`（RabbitMQ 4.0+ 默认值 20，可设为 3），自动在消息头维护 `x-delivery-count`。
  - 达到重投上限或消费者显式 `basic.nack(requeue=false)` 后，Broker 自动将消息路由至配置的 **Dead Letter Exchange (DLX)**（[RabbitMQ Dead Lettering](https://www.rabbitmq.com/docs/dlx)），并支持 Quorum Queue 的 at-least-once dead-lettering 与延迟重试，应用层几乎零样板代码。

#### 3) NATS JetStream
- **消费与确认**：`WorkQueue` 保留策略的 Stream 在消息被显式 `Ack()` 后**自动从存储中删除**（[NATS Streams](https://docs.nats.io/nats-concepts/jetstream/streams)），无需手动 `XTRIM`。Pull Consumer 通过 `MaxAckPending` 精确限制在途任务数（[Developing with JetStream Consumers](https://docs.nats.io/using-nats/developer/develop_jetstream/consumers#pull-consumer)）。
- **卡死任务恢复——最契合评测场景**：
  - 设置较短的 `AckWait`（例如 15–30s），worker 崩溃后 15–30s 内即可快速重投，无需像 Redis Streams 那样被动等待 120s 硬超时！
  - 对于合法的长耗时 `Submission`，Go worker 后台协程每隔 10s 调用一次 **`msg.InProgress()`**（发送 `+WPI` 协议信号），即可**动态重置 `AckWait` 计时器**（[NATS JetStream Consumers](https://docs.nats.io/nats-concepts/jetstream/consumers)）——完美兼顾「快速故障感知」与「长任务零误重投」。
- **重试、去重与死信（DLQ）**：
  - 原生支持 `MaxDeliver`（如 3 次）与 **`BackOff` 退避数组**（如 `[5s, 15s, 30s]`），避免故障瞬间高频重试打爆沙箱。
  - 原生支持基于 `Nats-Msg-Id` 请求头的**发布侧窗口去重**（防 API 重试导致同一提交被重复评测）。
  - **死信处理**：JetStream 没有自动转储至 DLQ Stream 的开关；达到 `MaxDeliver` 后会停止重投并向系统主题 `$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.<STREAM>.<CONSUMER>` 实时推送 JSON Advisory 事件（[NATS Advisories](https://docs.nats.io/nats-concepts/jetstream/advisories) / [Advisory 协议参考](https://docs.nats.io/reference/reference-protocols/nats_advisories)）。实践中可在 Go worker 检测到 `meta.NumDelivered == maxDeliver` 时显式转发至 `JUDGE_DLQ` Stream 并调用 `msg.Term()`，或监听 Advisory 统一归档。

### 5.2 评测结果回传模式对比：Result Stream/Queue vs HTTP Callback Webhook

`Judge Engine` 独立部署且不访问业务 MySQL，因此评测完成后必须将结果安全送回调用方（`apps/api` 或未来的第三方服务）。常见两种模式对比如下：

| 对比维度 | 模式 A：Result Stream / Reply Queue（经由 Broker 回传） | 模式 B：HTTP Callback Webhook（`Judge Engine` 主动 POST 回调） |
| :--- | :--- | :--- |
| **故障缓冲与解耦** | **极强**：即使 `apps/api` 在 `Contest` 期间重启或升级，结果仍安全暂存于结果流中，恢复后自动消费落库，零丢单 | **较弱**：若回调时 `apps/api` 不可达，`Judge Engine` 必须自建异步 Webhook 重试队列与指数退避机制 |
| **流式进度推送** | **极佳**：可按测试点逐条发出 `testcase_progress` 与最终 `final_verdict` 事件，前端实时展示「Running on test 7/20」 | 频繁触发 HTTP POST 开销较大，且乱序风险更高 |
| **网络与安全边界** | **安全简单**：无需调用方暴露回调端口，天然免疫 SSRF 攻击 | 需校验 `callback_url` 白名单防 SSRF，并实现 HMAC-SHA256 签名与防重放 |
| **第三方轻量集成** | 第三方需连接同一 Broker 并订阅各自 `reply_to` 通道 | **极低门槛**：外部项目若已通过 HTTP 提交，只需提供一个 Webhook URL，无需连入 Broker |
| **`Custom Run` 低延迟响应** | 可复用结果流，或配合短连接等待机制（Redis 按 `job_id` 订阅/读、NATS [Core Request-Reply](https://docs.nats.io/nats-concepts/core-nats/reqreply)、RabbitMQ [Direct Reply-To](https://www.rabbitmq.com/docs/direct-reply-to)）实现亚秒级直返 | 仍需调用方把 Webhook 回调再转推到前端 WebSocket/SSE |

**推荐回传策略**：
- **核心默认路径（`apps/api` ↔ `services/judge-engine`）**：采用 **Result Stream / 队列**（例如 Redis Stream `judge:results:<caller_id>` 或 NATS Subject `judge.results.<caller_id>`）。`apps/api` 启动后台消费协程，收到结果后按 `job_id` 幂等更新 MySQL（`Submission`）并通过 WebSocket/SSE 推送给前端；`Custom Run` 则直接通过内存/Redis 通知通道唤醒等待中的前端连接，不污染 `Submission` 表。
- **未来外部扩展**：保持信封中 `reply_to` 的抽象，未来若有第三方系统希望纯 HTTP 无 Broker 接入，可在 `Judge Engine` 外围按需加挂一个薄的 HTTP Gateway + Webhook 转发适配器，核心评测 worker 无需改动。

---

## 6. Docker Compose 运维复杂度、内存占用与可观测性

在 30–200 并发教学与 `Contest` 场景下，轻量级服务器（典型配置如 2C4G / 4C8G VPS 或校内单机）的内存预算非常宝贵，需把尽可能多的 RAM 留给 MySQL、Next.js、Python API 与 Go `Judge Engine` 的并发编译/沙箱执行（例如 C++ `g++ -O2` 编译瞬时就需要 200–500 MiB RAM）。

| 运维维度 | Redis Streams（独立 `redis-mq` 容器） | NATS JetStream（`nats:2-alpine`） | RabbitMQ（`rabbitmq:4-management-alpine`） |
| :--- | :--- | :--- | :--- |
| **新增中间件技术栈** | **0 种**（沿用现有 Redis 技能栈；仅在 Compose 中多声明一个轻量 `redis-mq` 实例做故障与淘汰隔离） | **1 种**（单 Go 静态二进制，无虚拟机/运行时依赖） | **1 种**（Erlang/OTP BEAM 运行时，概念与配置项较多） |
| **容器镜像体量与空载内存** | 极轻：Alpine 镜像小，空载常驻内存通常仅 **~15–30 MiB** | 极轻：静态二进制镜像极小，开启 `-js` 空载常驻内存通常仅 **~15–30 MiB** | 偏重：含 Erlang/OTP 与管理插件，空载常驻内存通常 **~150–250+ MiB**；默认内存告警水位 `vm_memory_high_watermark` 为宿主机可用内存的 60%（[RabbitMQ Memory 文档](https://www.rabbitmq.com/docs/memory)） |
| **数据持久化方式** | 内存为主 + AOF (`appendfsync everysec`) / RDB 快照（[Redis Persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)） | 原生磁盘 File Store（`-sd /data`）或 Memory Store，天然以磁盘顺序日志为主，大积压也不爆内存 | 磁盘持久化（Quorum Queue Raft WAL + 消息体落盘），大积压不爆内存 |
| **日常排障与监控** | CLI 命令直观（[`XINFO GROUPS`](https://redis.io/docs/latest/commands/xinfo-groups/)、`XPENDING`），配合 [`oliver006/redis_exporter`](https://github.com/oliver006/redis_exporter) 接入 Prometheus/Grafana；但无内置 Web 队列管理界面 | **开箱即用的 HTTP 监控端口 `:8222`**（`/varz`、`/jsz` 返回 JSON 状态，见 [NATS Monitoring](https://docs.nats.io/running-a-nats-service/nats_admin/monitoring) 与 [Monitoring JetStream](https://docs.nats.io/running-a-nats-service/nats_admin/monitoring/monitoring_jetstream)），配套 `nats` CLI 与 [`nats-io/prometheus-nats-exporter`](https://github.com/nats-io/prometheus-nats-exporter) | **最佳开箱 Web UI**（`:15672` Management UI，可视化查看积压、消费速率、检查并手动重投 DLQ 消息），内置 [`rabbitmq_prometheus`](https://www.rabbitmq.com/docs/prometheus) 插件（`:15692/metrics`） |

---

## 7. 综合权衡对比表

| 评估维度 | Redis Streams（独立 `redis-mq`） | NATS JetStream | RabbitMQ (AMQP 0-9-1) | Celery / Asynq（对照） |
| :--- | :--- | :--- | :--- | :--- |
| **Python + Go 跨语言体验** | ★★★★★（官方 `redis-py` + `go-redis`） | ★★★★★（官方 `nats.py` + `nats.go`） | ★★★☆☆（`pika` 非线程安全需用 `aio-pika`；`amqp091-go` 需手写重连） | ★☆☆☆☆（强绑定单一语言协议/内部 Lua） |
| **任意第三方语言复用 `Judge Engine`** | ★★★★★（全语言通用） | ★★★★★（官方全语言 SDK） | ★★★★☆（协议通用但概念较重） | ★☆☆☆☆（几乎不可行） |
| **优先级隔离（`Custom Run` 低延迟）** | ★★★★☆（3 条 Stream + 预留槽位；避开单 `XREADGROUP` 多流陷阱） | ★★★★★（单 `WorkQueue` Stream + 3 个不相交 Pull Consumer + 独立 `MaxAckPending`） | ★★★★★（原生优先级队列 + 多队列隔离 + `prefetch=1`） | ★★★☆☆（支持多队列但跨语言受限） |
| **长任务崩溃恢复与防误重投** | ★★★☆☆（`XAUTOCLAIM` 有效，但无原生心跳续租，`min-idle-time` 需设较宽或自刷新） | ★★★★★（短 `AckWait` + `msg.InProgress()` 动态续租，完美匹配评测） | ★★★★☆（断连秒级重投 + `consumer_timeout` 兜底） | ★★★☆☆ |
| **重试退避与死信队列（DLQ）** | ★★★☆☆（需应用层查 `XPENDING` 投递次数并转发 DLQ Stream，约 50 行 Go） | ★★★★☆（原生 `MaxDeliver` + `BackOff` + `MAX_DELIVERIES` Advisory；转存 DLQ 需极薄逻辑） | ★★★★★（Quorum Queue `x-delivery-limit` + 原生 DLX 开箱即用） | ★★★★☆（仅限原生语言生态内） |
| **发布幂等/去重** | ★★☆☆☆（需应用层结合 Redis `SET NX` / DB 唯一键） | ★★★★★（原生 `Nats-Msg-Id` 去重窗口） | ★★☆☆☆（需插件或应用层去重） | ★★☆☆☆ |
| **Docker Compose 轻量度与内存** | ★★★★★（零新中间件，~15–30 MiB） | ★★★★★（单 Go 二进制，~15–30 MiB） | ★★★☆☆（Erlang VM ~150–250+ MiB） | ★★★★☆（依赖底层 Broker） |
| **可观测性与排障便利度** | ★★★☆☆（CLI + `redis_exporter`） | ★★★★☆（内置 `:8222` `/jsz` + `nats` CLI） | ★★★★★（内置 Web UI `:15672` + Prometheus 插件） | ★★★☆☆ |

---

## 8. 架构选型建议与落地蓝图

### 8.1 推荐决策：默认采用 **Redis Streams（独立 `redis-mq` 容器）**，预留 **NATS JetStream** 替换缝隙

在当前项目约束（MySQL + Redis 已在栈内、30–200 并发、`Contest` 突发峰值通常 < 30 提交/秒、轻量级 Docker Compose、且作者希望透彻理解队列底层原理）下，**Redis Streams** 的性价比最高：

1. **零新增基础设施技术栈**：团队无需同时学习与维护两套有状态存储中间件的备份、安全与升级；通过 Docker Compose 拆分出独立的 `redis-mq` 容器（仅占 ~20 MiB RAM，开启 `appendonly yes`、`appendfsync everysec` 与 `maxmemory-policy noeviction`），既享受零新栈优势，又根除了与业务缓存 `redis-cache` 共用时的内存淘汰风险。
2. **吞吐与延迟绰绰有余**：200 名学生同时在 `Contest` 交题的瞬时吞吐远低于 Redis Streams 的处理上限，瓶颈始终在 `Judge Engine` 的编译与沙箱 CPU，而非 Broker。
3. **透明且可控的工程与学习收益**：在 `services/judge-engine` 中显式实现 Consumer Group、PEL、`XAUTOCLAIM` 接管、`XPENDING` 次数检查与 DLQ 转发，总共约 150–250 行清晰可读的 Go 代码，没有任何黑盒魔法，非常适合阶段性学习与排障。

> **何时应在 Day 1 直接改选 NATS JetStream？**  
> 如果在进入详细设计（Grilling / ADR）时，团队认为：
> - 不愿在 Go 侧维护 `XAUTOCLAIM` / `XPENDING` / 手动 `XTRIM` / DLQ 样板代码；
> - 非常看重 `msg.InProgress()` 动态续租（希望 worker 崩溃后 15 秒内即刻重投，同时允许 60 秒长 `Submission` 永不误重投）以及原生 `BackOff` 和 `Nats-Msg-Id` 去重；
> - 愿意在 `docker-compose.yml` 中增加一个仅占 ~20 MiB RAM 的 `nats:2-alpine` 容器；
>
> 则**可以直接选择 NATS JetStream 替代 Redis Streams**。只要在 `services/judge-engine` 中定义薄薄一层 `JobTransport` Go 接口，两者的业务评测逻辑完全一致，迁移成本极低。

### 8.2 推荐拓扑与数据流图

```mermaid
flowchart LR
    API["apps/api (Python / FastAPI)"]
    EXT["Future 3rd-Party Callers (Any Language)"]

    subgraph MQ["Broker: Redis Streams (redis-mq, noeviction + AOF)"]
        QH["judge:jobs:high (Custom Run)"]
        QN["judge:jobs:normal (Submission)"]
        QL["judge:jobs:low (Test Case Generator)"]
        DLQ["judge:jobs:dlq (Dead Letter Stream)"]
        RES["judge:results:platform (Result Stream)"]
    end

    subgraph JE["services/judge-engine (Standalone Go Workers)"]
        FAST["Fast Pool (Reserved Slots for High)"]
        GEN["General Pool (Priority Poll: High -> Normal -> Capped Low)"]
        REC["Recovery Loop (XAUTOCLAIM + XPENDING -> Retry or DLQ)"]
    end

    DB[("MySQL (Submissions / Standings)")]
    WS["WebSocket / SSE Push to apps/web"]

    API -->|"XADD (v1 JSON)"| QH
    API -->|"XADD (v1 JSON)"| QN
    API -->|"XADD (v1 JSON)"| QL
    EXT -.->|"XADD (v1 JSON, custom reply_to)"| QN

    QH -->|"XREADGROUP"| FAST
    QH -->|"XREADGROUP"| GEN
    QN -->|"XREADGROUP"| GEN
    QL -->|"XREADGROUP"| GEN

    REC -->|"delivery > 3: XADD + XACK"| DLQ
    FAST -->|"XADD verdict + XACK"| RES
    GEN -->|"XADD verdict + XACK"| RES

    RES -->|"XREADGROUP (idempotent by job_id)"| API
    API --> DB
    API --> WS
```

### 8.3 落地实施清单（供后续 ADR 与 Spec 直接复用）

1. **容器隔离**：在 `docker-compose.yml` 中区分 `redis-cache`（缓存/会话，可用 `allkeys-lru`）与 `redis-mq`（队列专用，强制 `maxmemory-policy noeviction` + `appendonly yes` + `appendfsync everysec`）。
2. **三车道流与槽位隔离**：
   - `judge:jobs:high`（`Custom Run`）、`judge:jobs:normal`（`Submission`）、`judge:jobs:low`（`Test Case Generator`），写入均带 `MAXLEN ~ 10000` 防止无限增长。
   - Go `Judge Engine` 至少预留 1 个高优快车道槽位优先处理 `high`，并限制 `low` 最大并发不超过总评测槽位的 25%–30%。
3. **容错与幂等**：
   - 后台每 15s 执行 `XAUTOCLAIM` 扫描空闲超时消息（默认 `min-idle-time` 大于单任务最大硬超时，或在长评测中定期刷新持有权）；投递次数 > 3 则写入 `judge:jobs:dlq` 并 `XACK`，同时向 `reply_to` 发出 `System Error (SE)` 终态事件，避免前端永久停留在 `Judging`。
   - `apps/api` 消费结果流 `judge:results:algorithm-platform` 时，以 `job_id` 作为幂等键更新数据库（终态不可被重复消息覆盖）。
4. **传输层抽象**：在 `services/judge-engine/internal/transport` 定义最小接口（`Consume` / `Ack` / `PublishResult` / `MoveToDLQ`），使核心评测逻辑完全不依赖 Redis 客户端细节，未来可零侵入切换至 NATS JetStream。

---

## 9. 参考文献（Primary Sources）

### Redis Streams & 客户端
- Redis Streams 官方指南：<https://redis.io/docs/latest/develop/data-types/streams/>
- `XREADGROUP` 命令参考（含按流 `COUNT` 语义与 8.4+ `CLAIM`）：<https://redis.io/docs/latest/commands/xreadgroup/>
- `XAUTOCLAIM` 命令参考（6.2+）：<https://redis.io/docs/latest/commands/xautoclaim/>
- `XPENDING` 命令参考：<https://redis.io/docs/latest/commands/xpending/>
- `XACK` / `XGROUP CREATE` / `XTRIM` / `XINFO GROUPS` 命令参考：<https://redis.io/docs/latest/commands/xack/>、<https://redis.io/docs/latest/commands/xgroup-create/>、<https://redis.io/docs/latest/commands/xtrim/>、<https://redis.io/docs/latest/commands/xinfo-groups/>
- Redis 持久化（RDB / AOF）：<https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/>
- Redis 内存淘汰策略（`noeviction` vs `allkeys-lru`）：<https://redis.io/docs/latest/develop/reference/eviction/>
- 官方 Python 客户端 `redis/redis-py`：<https://github.com/redis/redis-py>
- 官方 Go 客户端 `redis/go-redis`：<https://github.com/redis/go-redis>
- Prometheus `redis_exporter`：<https://github.com/oliver006/redis_exporter>

### NATS JetStream & 客户端
- NATS JetStream 官方概览：<https://docs.nats.io/nats-concepts/jetstream>
- JetStream Streams 与 `WorkQueue` 保留策略：<https://docs.nats.io/nats-concepts/jetstream/streams>
- JetStream Pull Consumers（`AckWait`、`InProgress`、`MaxDeliver`、`BackOff`）：<https://docs.nats.io/nats-concepts/jetstream/consumers>
- JetStream Consumer 开发者指南：<https://docs.nats.io/using-nats/developer/develop_jetstream/consumers#pull-consumer>
- NATS Pull Consumer Priority Groups 架构设计（ADR-42）：<https://github.com/nats-io/nats-architecture-and-design/blob/main/adr/ADR-42.md>
- JetStream Advisories（含 `MAX_DELIVERIES` 事件）：<https://docs.nats.io/nats-concepts/jetstream/advisories>、<https://docs.nats.io/reference/reference-protocols/nats_advisories>
- Core NATS Request-Reply：<https://docs.nats.io/nats-concepts/core-nats/reqreply>
- NATS 监控端点（`:8222` `/varz`、`/jsz`）：<https://docs.nats.io/running-a-nats-service/nats_admin/monitoring>、<https://docs.nats.io/running-a-nats-service/nats_admin/monitoring/monitoring_jetstream>
- 官方 Server 与多语言客户端：`nats-io/nats-server`（<https://github.com/nats-io/nats-server>）、`nats-io/nats.go`（<https://github.com/nats-io/nats.go>）、`nats-io/nats.py`（<https://github.com/nats-io/nats.py>）、`prometheus-nats-exporter`（<https://github.com/nats-io/prometheus-nats-exporter>）

### RabbitMQ (AMQP 0-9-1) & 客户端
- AMQP 0-9-1 核心概念：<https://www.rabbitmq.com/tutorials/amqp-concepts>
- Priority Queues（Classic `x-max-priority` 与 Quorum Queue 4.3+ 32 级严格优先级）：<https://www.rabbitmq.com/docs/priority>
- Quorum Queues（Raft、毒丸防护 `x-delivery-limit`、at-least-once DLX）：<https://www.rabbitmq.com/docs/quorum-queues>
- Dead Letter Exchanges (DLX)：<https://www.rabbitmq.com/docs/dlx>
- Consumers（`prefetch`、`consumer_timeout`）：<https://www.rabbitmq.com/docs/consumers>
- Consumer Acknowledgements & Publisher Confirms：<https://www.rabbitmq.com/docs/confirms>
- Heartbeats 检测：<https://www.rabbitmq.com/docs/heartbeats>
- Direct Reply-To（RPC 优化）：<https://www.rabbitmq.com/docs/direct-reply-to>
- Memory Alarms & 高水位默认配置：<https://www.rabbitmq.com/docs/memory>
- Prometheus 监控插件：<https://www.rabbitmq.com/docs/prometheus>
- 客户端仓库：`rabbitmq/amqp091-go`（<https://github.com/rabbitmq/amqp091-go>）、`pika/pika`（<https://github.com/pika/pika>）与 [Pika FAQ 线程安全说明](https://pika.readthedocs.io/en/stable/faq.html)、`mosquito/aio-pika`（<https://github.com/mosquito/aio-pika>）

### 语言绑定型任务队列（对照参考）
- Celery Message Protocol v2 官方规范：<https://docs.celeryq.dev/en/stable/internals/protocol.html>
- Asynq 官方仓库与内部实现：`hibiken/asynq`（<https://github.com/hibiken/asynq>）、[`internal/proto/asynq.proto`](https://github.com/hibiken/asynq/blob/master/internal/proto/asynq.proto)、[`internal/rdb/rdb.go`](https://github.com/hibiken/asynq/blob/master/internal/rdb/rdb.go)
- RQ 官方仓库：<https://github.com/rq/rq>
