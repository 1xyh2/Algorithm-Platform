# 调研报告：Teaching Board 实时代码共享与 Live Whiteboard 技术选型

- **对应议题**：[Issue #4 — Research: Real-time Code Sharing & Interactive Whiteboard Stack](https://github.com/1xyh2/Algorithm-Platform/issues/4)
- **调研日期**：2026-12-01
- **目标技术栈**：React / Next.js（前端）+ Python FastAPI（后端）+ Redis（缓存与消息总线）
- **目标规模**：单教室 30–200 名并发用户，其中 `Teaching Board` 可能同时存在 20+ 个学生开启实时代码共享

---

## 执行摘要（TL;DR）

| 能力模块 | 推荐方案 | 核心理由 | 备选 / 演进路径 |
| :--- | :--- | :--- | :--- |
| **Part A：实时学生-教师代码共享** | **FastAPI WebSocket + Redis Pub/Sub 复用信道 + 分层节流快照/增量同步 + 独占编辑锁（Floor Control）** | 100% 契合 Python + Redis 栈；教师单条 WS 即可巡屏 20+ 学生（避免 Yjs 每文档 1 连接的膨胀）；算法代码体积小（1.5–5 KB）；远程批注走 Monaco Decorations 独立层无文本冲突；教师接管通过服务端独占锁（`readOnly` 切换）保证零覆盖且更符合课堂演示习惯。 | 若未来明确需要“师生同时编辑同一行代码”的自由协同，保留复用 WS 做 20 路巡屏，仅对 **1 个当前 Focus 窗口**按需挂载 `y-monaco` + `pycrdt-websocket`（或 Node.js Hocuspocus）。 |
| **Part B：嵌入式 `Live Whiteboard`** | **`@excalidraw/excalidraw`（MIT）+ FastAPI WebSocket / Redis Pub/Sub 增量元素同步** | **MIT 协议无商用/水印/License Key 限制**；纯 npm 包可完全自托管；原生 React 组件（Next.js `ssr: false`）；内置激光笔、`onPointerUpdate` 光标流、`viewModeEnabled` 只读模式与 `version` 增量对账，对 30–200 学生可实现 <100 ms 无闪烁实时广播，并复用 Part A 的同一条教室 WS 信道。 | 通过预置自定义算法图形库（`.excalidrawlib`，含 DP 表/数组/树节点模板）补足结构化表格短板；若未来需复杂正式流程图/题解配图，可另行自托管 Apache-2.0 的 `jgraph/drawio` 静态包作为**离线/异步精绘工具**导出 SVG。**明确排除 `tldraw`**（生产环境强制 License Key 与商业授权）。 |

---

## Part A：实时学生-教师代码共享（Live Code Sharing）

### 1. 场景与交互模型拆解

结合 `GLOSSARY.md` 中 `Teaching Board` 的定义，实时代码共享包含四种典型数据流，其写者数量与实时性需求并不相同：

1. **多生巡屏网格（Grid View，20+ 共享者 → 1 名教师）**：高扇入（20+ 路写者）、低频率（每 300–500 ms 刷新即可满足肉眼巡查）、只读消费。
2. **单生聚焦与远程批注（Focus & Remote Annotation，1 名学生 ↔ 1 名教师）**：学生写代码，教师叠加高亮、行内批注或光标指示，**不修改学生源码文本**。
3. **教师接管编辑（Teacher Takeover，教师 → 学生编辑器）**：教师需要直接帮学生改几行代码（如修边界条件或调试 bug），再交还给学生。
4. **全班投屏展示（Class-wide Showcase，1 份代码 → 30–200 名学生）**：高扇出（1 → 200），学生端严格只读。

### 2. 候选方案一手调研分析

#### 方案 A1：轻量级 WebSocket 节流快照/补丁广播（FastAPI WebSocket + Redis Pub/Sub）

- **前端（Monaco Editor 原生 API）**：
  - 通过 `editor.getModel().onDidChangeContent(listener)` 捕获每次编辑事件的 `changes`（`IModelContentChange[]`）与 `versionId`，或按节流窗口读取 `model.getValue()` 发送快照（见 [Monaco Editor API 文档](https://microsoft.github.io/monaco-editor/docs.html) 与 [microsoft/monaco-editor](https://github.com/microsoft/monaco-editor)）。
  - 远程批注、行高亮、教师光标位置通过 `editor.createDecorationsCollection()` 渲染在独立装饰层，不触碰文本缓冲区，也不污染学生 Undo/Redo 栈（[Monaco Editor API 文档](https://microsoft.github.io/monaco-editor/docs.html)）。
  - 教师接管与全班投屏时，通过 `editor.updateOptions({ readOnly: true })` 锁定只读，并用 `model.applyEdits()` / `setValue()` 应用远端更新。
- **后端（FastAPI + Redis）**：
  - FastAPI 基于 Starlette 原生提供异步 WebSocket 支持，可直接复用现有 JWT/Cookie 鉴权与教室角色权限（[FastAPI WebSockets 官方文档](https://fastapi.tiangolo.com/advanced/websockets/)）。
  - 配合 `redis.asyncio` 的 Redis Pub/Sub（[Redis Pub/Sub 官方文档](https://redis.io/docs/latest/develop/pubsub/)、[redis-py Asyncio 示例](https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html)），多个 Uvicorn Worker 进程或容器实例之间可毫秒级广播状态；同时用 Redis Hash 缓存每个共享学生的最新快照与修订号（`revision`），保证教师切页、学生重连或中途加入全班投屏时**零等待冷启动**。
- **并发编辑安全性（关键边界）**：
  - 若允许学生和教师**同时自由输入**，单纯靠节流快照或原始 `rangeOffset` 补丁会触发 Last-Write-Wins 互相覆盖、光标跳动或偏移错位，**绝对不安全**。
  - 解决方式是引入**服务端独占编辑锁（Exclusive Edit Lock / Floor Control）**：在 Redis 中为每个共享会话维护 `edit_owner`（`student` | `teacher`）与单调递增 `revision`（带短 TTL 防止教师断网死锁）。教师点击“接管编辑”后，后端原子切换 `edit_owner = teacher`，立即通知学生端 Monaco 切换 `readOnly: true` 并展示“老师正在演示修改”横幅；教师释放控制权后，学生端拉齐最新 `revision` 并恢复可写。该模式完全消除写冲突，同时避免课堂上“师生抢光标”的混乱体验。

#### 方案 A2：Yjs CRDT + `y-monaco` + `y-websocket`（Node.js 协作后端）

- **核心组件与协议**：
  - **Yjs**（MIT 协议，[yjs/yjs](https://github.com/yjs/yjs)、[LICENSE](https://github.com/yjs/yjs/blob/main/LICENSE)、[docs.yjs.dev](https://docs.yjs.dev/)）：成熟的二进制 CRDT 引擎，天然保证多端并发编辑最终一致（Strong Eventual Consistency）并内置 `Awareness` 协议同步光标与选区。
  - **`y-monaco`**（MIT 协议，[yjs/y-monaco](https://github.com/yjs/y-monaco)）：通过 `new MonacoBinding(ytext, model, new Set([editor]), awareness)` 将 `Y.Text` 绑定至 Monaco `ITextModel`，自动渲染 `.yRemoteSelection` 与 `.yRemoteSelectionHead` 远程光标（见 [src/y-monaco.js](https://github.com/yjs/y-monaco/blob/master/src/y-monaco.js)）。**维护现状需注意**：截至 2026 年 12 月，GitHub 仓库 `yjs/y-monaco` 最近一次提交停留在 **2024-07-31**，版本为 `0.1.6`，`peerDependencies` 锁定 `yjs: ^13.3.1`（而 Yjs 官方正在推进 v14 `@y/y`）。
  - **`y-websocket` / `@y/websocket-server`**（MIT 协议，[yjs/y-websocket](https://github.com/yjs/y-websocket)、[yjs/y-websocket-server](https://github.com/yjs/y-websocket-server)）：官方文档明确指出其内置服务端为**单机内存实现，不易水平扩展**（*"contains a simple in-memory backend that can persist to databases, but it can't be scaled easily"*，[y-websocket README](https://github.com/yjs/y-websocket)）。
  - 若需要多实例 Redis 水平扩展与鉴权钩子，通常需引入 **Hocuspocus**（MIT 协议，[ueberdosis/hocuspocus](https://github.com/ueberdosis/hocuspocus)）及其 Redis 扩展（[`@hocuspocus/extension-redis`](https://github.com/ueberdosis/hocuspocus/tree/main/packages/extension-redis)），但这要求在 Python 后端之外**额外维护一套 Node.js 协作微服务**并打通跨服务鉴权。
- **连接拓扑瓶颈（针对 20+ 共享巡屏）**：
  - 标准 `WebsocketProvider`（[src/y-websocket.js](https://github.com/yjs/y-websocket/blob/master/src/y-websocket.js)）的设计是**每个 `roomname`（即每个学生文档 `Y.Doc`）建立 1 条独立 WebSocket 连接**。
  - 在 `Teaching Board` 20+ 路网格巡屏场景下，若直接用标准 Yjs 方案，教师浏览器需同时维持 **20+ 条 WebSocket 连接、20+ 个 `Y.Doc` 实例以及 20+ 个 Monaco 绑定**；若自行魔改单 WS 多路复用房间协议，则会丧失 `y-websocket` 开箱即用的优势。

#### 方案 A3：Yjs CRDT + `y-monaco` + `pycrdt-websocket`（Python 原生 FastAPI 集成）

- **核心组件**：
  - **`pycrdt`**（MIT 协议，[y-crdt/pycrdt](https://github.com/y-crdt/pycrdt)）：基于 Rust `yrs` 的 Python 绑定，兼容 Yjs v13 线协议，活跃维护（最近提交 2026-11）。
  - **`pycrdt-websocket`**（MIT 协议，[y-crdt/pycrdt-websocket](https://github.com/y-crdt/pycrdt-websocket)、[官方文档](https://y-crdt.github.io/pycrdt-websocket/)）：提供 `ASGIServer`（[asgi_server.py](https://github.com/y-crdt/pycrdt-websocket/blob/main/src/pycrdt/websocket/asgi_server.py)），可直接挂载到 FastAPI 的 `@app.websocket` 路由中，无需单独部署 Node.js 服务。
- **关键局限**：
  - 查阅源码 [`websocket_server.py`](https://github.com/y-crdt/pycrdt-websocket/blob/main/src/pycrdt/websocket/websocket_server.py) 可见，`WebsocketServer.rooms: dict[str, YRoom]` 是**单进程内存字典**（依托 `anyio` 内存流分发），**不内置面向 FastAPI 多 Worker 的 Redis Pub/Sub 跨进程同步**（其内置跨进程适配仅面向 Django Channels 的 `django_channels_consumer.py`）。若 Uvicorn 启动多 Worker 或多副本，需自行实现基于 Redis 的 `Channel`/`Provider` 桥接或配置基于房间号的粘性会话（Sticky Sessions）。
  - 前端仍依赖更新停滞的 `y-monaco`（`0.1.6`），且同样面临“20 路巡屏 = 20 条独立 WebSocket”的连接拓扑问题。

---

### 3. Part A 方案横向对比表

| 评估维度 | A1：FastAPI WS + Redis Pub/Sub（节流快照/补丁 + 独占锁） | A2：Yjs + `y-monaco` + `y-websocket` / Hocuspocus | A3：Yjs + `y-monaco` + `pycrdt-websocket`（FastAPI ASGI） |
| :--- | :--- | :--- | :--- |
| **开源协议** | MIT（FastAPI/Monaco）/ BSD（redis-py） | MIT（Yjs / `y-monaco` / `y-websocket` / Hocuspocus） | MIT（`y-monaco` / `pycrdt` / `pycrdt-websocket`） |
| **实现与运维复杂度** | **低**：纯 Python + Redis，零新增运行时，协议直观易排查 | **高**：需额外部署 Node.js 服务（Hocuspocus + Redis 扩展）与跨服务鉴权 | **中**：免 Node.js，但需处理 CRDT 房间生命周期、二进制协议调试与多 Worker 同步 |
| **教师接管并发编辑安全** | 自由并发写**不安全**；采用**独占编辑锁（Floor Control）**后**完全安全**（零冲突、不丢字），远程批注走 Decorations 层天然无冲突 | **原生安全**：CRDT 数学保证任意并发输入无冲突合并，自带实时多光标 | **原生安全**：同 A2（Yjs/Yrs 协议兼容） |
| **20+ 共享编辑器连接数（教师端）** | **1 条 WebSocket**（单连接多路复用全教室频道） | **20+ 条 WebSocket**（标准 `WebsocketProvider` 每房间 1 连接，除非自研复用层） | **20+ 条 WebSocket**（每 `YRoom` 1 连接） |
| **20+ 路巡屏 + 200 人投屏带宽** | **极低且可控**（见下方估算：20 路活跃打字峰值 ~80 KB/s；200 人投屏 ~0.4–2 MB/s；闲置 0 流量） | 单路增量极小（几十字节/键），但 20 路叠加 Awareness 心跳与初始状态向量开销略高；200 人投屏若都加入 Yjs 房间会有 200 路 Awareness 广播噪声（需关闭学生端 Awareness） | 同 A2 |
| **Python 后端与业务集成** | **极佳**：Redis 中直接存明文源码快照，可直接触发 `Judge Engine` 的 `Custom Run`、代码静态检查、课后归档与细粒度 RBAC | **一般**：文档状态在 Node.js 侧，Python 业务端要读取源码或触发 `Custom Run` 需经 Webhook/RPC 或解析二进制 YDoc | **较好**：可在 Python 中通过 `pycrdt.Doc` 直接读取文本，但原生 `WebsocketServer` 不带 Redis 多 Worker 扩展 |
| **生态维护风险** | **极低**：仅依赖 Monaco 官方稳定 API | **中**：`y-monaco` 自 2024-07 后未更新，仅支持 Yjs v13 | **中**：`y-monaco` 风险同左；`pycrdt-websocket` 社区规模较小（~50 stars） |

### 4. 20+ 并发共享编辑器与 200 人投屏的带宽定量估算

以典型算法竞赛/课堂代码文件（50–150 行 C++/Python，约 **1.5–5 KB** 原文，均值按 **2 KB** 计）为例：

- **学生上行（单生共享）**：客户端 `onDidChangeContent` 触发后做 **400–500 ms 节流（throttle）** 且内容哈希未变则不发送。单名持续打字学生上行速率 ≤ 2 msg/s × 2 KB = **4 KB/s**；暂停思考时为 **0 KB/s**。
- **教师下行（20+ 路网格巡屏）**：
  - 极端场景（20 名学生同一秒同时高速连续打字）：20 × 2 msg/s × 2 KB = **80 KB/s（~0.64 Mbps）**；若巡屏仅渲染当前分页可见的 9–12 个卡片（服务端按教师订阅列表过滤推送），实际常态带宽仅 **10–30 KB/s**。
  - 若进一步在单生 Focus 模式下对小改采用 `IModelContentChange` 增量或行 diff（每包 <200 B），带宽可再降一个数量级。
- **全班投屏广播（1 份 Focus 代码 → 200 名学生）**：
  - 1 份源码按 2–5 Hz 经 Redis Pub/Sub 扇出至 200 条 WebSocket：200 × 3 msg/s × 2 KB ≈ **1.2 MB/s（~9.6 Mbps）** 峰值出口带宽，在单台普通 2C4G 云主机 + FastAPI/Uvicorn + Redis 上完全轻松承载。

### 5. Part A 结论与工程推荐

1. **首选推荐：方案 A1（FastAPI WebSocket + Redis Pub/Sub 复用信道 + 分层节流 + 独占编辑锁）**。
   - **巡屏网格（Grid）**：学生共享开启后，前端每 500 ms 节流上报代码快照与光标行号至 FastAPI，后端写入 Redis（`HSET classroom:{id}:shares {student_id} <json>` + TTL）并推送给教师端的**单条教室 WebSocket**。教师网格卡片优先使用轻量只读代码预览组件（如 Shiki / Prism 或延迟挂载只读 Monaco），避免浏览器同时实例化 20+ 个完整 Monaco 编辑器导致主线程卡顿与内存飙升。
   - **单生聚焦（Focus）与远程批注**：教师点击某学生卡片进入 Focus 视图后，将推送频率提升至 100–200 ms；教师选区高亮、行注释与光标以独立 JSON 事件广播，在学生与投屏端通过 Monaco `createDecorationsCollection()` 渲染，零冲突且不干扰学生输入。
   - **教师接管编辑（Takeover）**：采用 Redis 原子锁实现**显式控制权交接（Floor Control）**。教师接管时自动锁定学生编辑器为 `readOnly: true`，修改完成后一键交还；后端校验 `edit_owner` 与单调 `revision`，彻底杜绝并发覆盖。
   - **全班投屏（Showcase）**：教师点击“投屏到全班”后，后端仅将当前 Focus 学生的代码流与批注流通过 Redis Pub/Sub 广播给所有学生只读视图，学生零写权限。
2. **演进预留（混合架构）**：仅当后续真实课堂反馈强烈要求“学生和教师必须在同一秒同时修改同一段代码”时，再引入 `pycrdt-websocket` + `y-monaco`，且**严格限定只对 1 个 Focus 协同窗口建立 Yjs 房间**，20+ 路网格巡屏与 200 人只读投屏继续沿用轻量级 FastAPI WS 通道。

---

## Part B：嵌入式 `Live Whiteboard`（实时交互白板）

### 1. 场景与核心约束

`Live Whiteboard` 是 `Teaching Board` 内嵌的实时讲解画布：教师在课堂上动态绘制树、图、流程图、递归树、数组与 DP 状态转移表，**30–200 名学生端以只读方式实时同步观看**。平台面向学校/培训机构或自建部署，因此**开源协议合规（无隐藏商用付费墙或强制水印）**、**内网/私有化自托管**与**Python/Redis 后端低延迟广播**是硬性考量。

### 2. 候选方案一手调研分析

#### 方案 B1：`diagrams.net` / draw.io 嵌入模式（`embed.diagrams.net` 或自托管 `jgraph/drawio`）

- **协议与授权（一手源码核验）**：
  - 核心仓库 [`jgraph/drawio`](https://github.com/jgraph/drawio) 源码采用 **Apache License 2.0**（[`LICENSE`](https://github.com/jgraph/drawio/blob/dev/LICENSE)），允许免费商用与私有化自托管且无水印。
  - **两项重要合规细节**：
    1. [`jgraph/drawio` README](https://github.com/jgraph/drawio/blob/dev/README.md) 明确附加了图标/模具库限制条款：内置图标集与模具不得用于 Atlassian 产品或 Atlassian Marketplace 插件（**不影响本算法平台**，且用户导出的图表产物无限制）。
    2. 官方 Docker 镜像仓库 [`jgraph/docker-drawio`](https://github.com/jgraph/docker-drawio) 的构建脚本采用 **GPL-3.0** 协议；若需规避 GPL-3.0，应直接从 Apache-2.0 的 `jgraph/drawio` 仓库提取静态前端产物（`src/main/webapp/`）自行通过 Nginx/静态站点托管，而非直接衍生其 Docker 仓库。
  - 官方 README 同时明确声明：*"Note that draw.io does not support real-time collaborative editing in this version, currently."*（[jgraph/drawio README](https://github.com/jgraph/drawio/blob/dev/README.md)）。
- **集成与通信机制**：
  - 采用 `<iframe>` 嵌入（官方托管地址 `https://embed.diagrams.net/?embed=1&proto=json&spin=1&libraries=1` 或自托管地址加 `?offline=1`，见 [draw.io Embed Mode 官方文档](https://www.drawio.com/docs/reference/embed-mode/) 与 [Supported URL Parameters](https://www.drawio.com/docs/reference/supported-url-parameters/)、[jgraph/drawio-integration](https://github.com/jgraph/drawio-integration)）。
  - 宿主页面与 iframe 只能通过 HTML5 `window.postMessage` 异步交互：收到 `init` 后发 `load`（携带 `autosave: 1` 及可选 `diffSync: true`），后续每次模型变更由 iframe 发出 `autosave` 事件返回 mxGraph XML（或启用 `diffSync` 时返回差异 `patch`）。
- **实时只读同步到 30–200 学生的痛点**：
  - **离散提交而非连续流畅同步**：draw.io 的 `autosave` 在图形操作**落笔提交后**触发，无法广播拖拽中间帧、自由画笔实时笔迹、教师实时激光笔或视口跟随（Pan/Zoom Follow）。
  - **学生端渲染两难**：
    - 方式 1（推送 XML → 学生端 `viewer-static.min.js` `GraphViewer` 或 `chrome=0` iframe，见 [Embed HTML Options](https://www.drawio.com/doc/faq/embed-html-options)）：每次更新重新加载整段 XML 易引发重绘闪烁或学生缩放视口重置；每学生挂一个 `chrome=0` iframe 资源开销也偏重。
    - 方式 2（教师端触发 `action: 'export', format: 'svg'` → 广播 SVG）：学生端渲染轻量，但导出本身有数百毫秒延迟，且完整 SVG 体积较大（10–100 KB/帧 × 200 学生 = 2–20 MB 突发流量）。
- **算法绘图适配度**：
  - **强项**：结构化绘图能力最强——原生支持**二维表格/矩阵（非常适合 DP 表、邻接矩阵、数组）**、自动避障正交连线（树、有向图、流程图）、丰富的内置模具库及 MathJax 数学公式渲染。
  - **弱项**：交互偏“鼠标拖拽+属性面板配置”，课堂即兴板书节奏较慢，且缺少实时激光笔指示。

#### 方案 B2：Excalidraw（`@excalidraw/excalidraw` 原生 React 组件）

- **协议与授权（一手源码核验）**：
  - 完整采用 **MIT License**（[`excalidraw/excalidraw` LICENSE](https://github.com/excalidraw/excalidraw/blob/master/LICENSE)），免费用于商业、开源与自托管生产环境，**无水印、无 License Key、可完全白标定制**。
- **自托管与 React/Next.js 集成**：
  - 纯客户端 npm 包（`@excalidraw/excalidraw`），不依赖任何外部 SaaS 服务；字体与本地化等静态资源可通过 `window.EXCALIDRAW_ASSET_PATH` 指向自有 CDN/静态目录，实现 100% 离线/内网自托管（[Excalidraw 安装与集成文档](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/installation)、[Integration 文档](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/integration)）。
  - 在 Next.js 中因依赖浏览器 DOM/Canvas API，官方推荐通过 `next/dynamic(..., { ssr: false })` 加载客户端组件包装器（[Excalidraw Next.js 集成文档](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/integration)）。
- **实时只读同步到 30–200 学生的机制（高度契合 FastAPI + Redis）**：
  - **教师端**：通过 `<Excalidraw excalidrawAPI={...} onChange={...} onPointerUpdate={...} />` 监听画布变化与指针移动（[Props API 文档](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/api/props)、[Imperative API 文档](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/api/props/excalidraw-api)）。
  - **增量同步原理**：Excalidraw 的每个图形元素均为扁平 JSON 对象，携带 `id`、`version`、`versionNonce`、`isDeleted` 字段。参考官方协作实现（[`excalidraw-app/collab/Collab.tsx`](https://github.com/excalidraw/excalidraw/blob/master/excalidraw-app/collab/Collab.tsx) 与 [`packages/excalidraw/data/reconcile.ts`](https://github.com/excalidraw/excalidraw/blob/master/packages/excalidraw/data/reconcile.ts)），教师端只需维护 `lastBroadcastedVersion` 映射，按 **50–100 ms 节流仅发送 `version` 递增的变更元素（通常 0.5–3 KB）**，以及按 **30–60 ms 节流发送 `onPointerUpdate` 光标/激光笔坐标（~100 B）** 和可选的教师视口状态（`scrollX`、`scrollY`、`zoom`）。
  - **学生端**：渲染 `<Excalidraw viewModeEnabled={true} ... />`（官方只读视图模式，禁止编辑但允许学生自由平移/缩放，或一键开启“跟随老师视角”），收到增量消息后调用 `excalidrawAPI.updateScene({ elements, collaborators, appState })` 与 `reconcileElements` 平滑合入，**60fps 无闪烁**，且内置的 `collaborators` 渲染层可直接展示教师实时光标与**激光笔轨迹**。
  - **后端（FastAPI + Redis）**：Redis 保存当前白板完整元素字典与最新版本号（支持学生晚到/刷新秒级同步全量场景），增量补丁与指针流通过 Redis Pub/Sub 广播至 30–200 名学生（峰值 200 × 10 msg/s × 1 KB ≈ **2 MB/s**，静置时 0 流量）。
- **算法绘图适配度**：
  - **强项**：极适合课堂实时讲解节奏——节点（圆/矩形）绑定箭头可自动随拖动重连（非常适合树、图、链表、递归调用树、流程图）；支持自由画笔手写标注与**原生激光笔工具**；支持导入自定义 `.excalidrawlib` 图形库（平台可预装“算法教学模具库”：1D 数组格子、4×4 / 6×6 DP 表模板、二叉树节点、栈/队列容器等）。
  - **弱项**：没有原生的电子表格/矩阵组件（DP 表需靠预置网格模板或矩形组合实现），且无原生 LaTeX 公式渲染（需依赖纯文本 Unicode 上下标或外挂图片插入）。

#### 方案 B3：tldraw（`tldraw` SDK）

- **协议与授权（一手源码核验 — 关键红线）**：
  - 查阅官方仓库 [`tldraw/tldraw` `LICENSE.md`](https://github.com/tldraw/tldraw/blob/main/LICENSE.md) 与 [tldraw 定价页](https://tldraw.dev/pricing)：
    - **非 OSI 开源协议**，而是定制商业/源码可用协议。
    - 默认协议**明确禁止用于任何生产环境**（*"Not to use the Software in Production Environments"*），并内置**技术强制校验机制**（*"The Software includes technical measures to verify License Key validity, detect deployment environments, enforce usage restrictions"*），无有效 License Key 在生产域名下会停止渲染。
    - 生产环境仅有三条路径：① 100 天免费试用 Key；② 申请审批制的 Hobby Key（**严格限于非商业个人项目**且强制保留 `"made with tldraw"` 水印）；③ 签署付费商业授权协议（需联系销售报价，去除水印）。
- **自托管与实时同步**：
  - 前端为原生 React 组件 `<Tldraw />`，支持 `isReadonly: true` 与 `editor.store.listen()` 监听文档增删改记录并通过 `store.mergeRemoteChanges()` 同步。
  - 官方多人同步方案 **`@tldraw/sync`** 明确面向 **Cloudflare Durable Objects（推荐）或 Node.js (`@tldraw/sync-core`)**，不提供原生 Python 服务端实现（[tldraw sync 官方文档](https://tldraw.dev/docs/sync)、[tldraw collaboration 文档](https://tldraw.dev/docs/collaboration)）。
- **算法绘图适配度**：
  - 矢量渲染细腻、箭头吸附与镜头跟随体验极佳，甚至支持编写自定义 React Shape（如原生可编辑 DP 表格组件）；但**生产环境强制 License Key 与商业付费门槛**使其极不适合作为自建/低成本/开源算法教学平台的基础依赖。

---

### 3. Part B 方案横向对比表

| 评估维度 | B1：draw.io / `diagrams.net` Embed Mode | B2：Excalidraw（`@excalidraw/excalidraw`） | B3：tldraw（`tldraw` SDK） |
| :--- | :--- | :--- | :--- |
| **开源协议与商用合规** | 源码 **Apache-2.0**（[LICENSE](https://github.com/jgraph/drawio/blob/dev/LICENSE)），免费商用无水印；注意图标限非 Atlassian 产品，且 `docker-drawio` 为 **GPL-3.0**（自托管应直取静态包） | **MIT**（[LICENSE](https://github.com/excalidraw/excalidraw/blob/master/LICENSE)），完全免费商用、无水印、无 License Key、完全白标 | **定制非开源协议**（[LICENSE.md](https://github.com/tldraw/tldraw/blob/main/LICENSE.md)）：**默认禁止生产部署**，内置 License Key 技术拦截；非商用 Hobby Key 强制水印；商用需付费采购 |
| **私有化自托管可行性** | **中高**：可自托管静态 `webapp`（`?offline=1`），但包体较大且为独立 iframe 应用，主题/权限融合度一般 | **极高**：纯 npm 前端包 + 本地静态字体（`EXCALIDRAW_ASSET_PATH`），零外部依赖 | **受限**：前端可自打包，但生产受 License Key 域名与有效期约束；`@tldraw/sync` 偏 Cloudflare/Node.js |
| **React / Next.js 集成** | **较弱**：仅支持 `<iframe>` + `postMessage` JSON 协议，难以深度定制 UI 与联动状态 | **极佳**：原生 `<Excalidraw />` 组件，Next.js 通过 `dynamic(..., { ssr: false })` 无缝集成，完整 Imperative API | **极佳**：原生 `<Tldraw />` 组件，支持自定义 React Shape 与精细 API |
| **算法绘图适配（树/图/流程图/DP表）** | **结构化最强**：原生表格/矩阵（DP 表）、自动避障连线、MathJax 公式；但课堂即兴手绘慢、无激光笔 | **课堂讲解最强**：节点绑定箭头画树/图/流程图极快，内置手绘+激光笔；DP 表可用预置 `.excalidrawlib` 网格模板弥补（无原生表格/LaTeX） | **综合很强**：清晰矢量图形 + 可自研 React DP 表格 Shape + 丝滑镜头控制 |
| **30–200 学生只读实时同步** | **较差**：无内置实时协作；`autosave` 仅在落笔后发 XML/patch，学生端重载 `viewer-static.min.js` 易闪烁或丢视口，导 SVG 延迟高且带宽大；**无实时光标/激光笔** | **极佳**：JSON 元素按 `version` 50–100 ms 增量同步 + 30–60 ms `onPointerUpdate` 激光笔/光标流 + 教师视口跟随；学生端 `viewModeEnabled={true}` 60fps 无闪烁，直接复用 FastAPI + Redis | **良好（技术上）**：`store.listen` 增量 Diff 同步流畅，`isReadonly` 完善；但受限于授权与非 Python 官方 sync 栈 |

### 4. Part B 结论与工程推荐

1. **首选推荐：方案 B2（`@excalidraw/excalidraw`，MIT）+ FastAPI WebSocket / Redis Pub/Sub**。
   - **合规零风险**：MIT 协议无任何商用授权、域名校验或强制水印隐患，完全满足学校/机构私有化内网部署。
   - **实时教学体验最优**：支持 50–100 ms 级无闪烁增量广播、教师激光笔实时轨迹与“跟随老师视角”开关，学生端以 `viewModeEnabled={true}` 消费，兼顾“跟着看”和“自由回看局部”两种听课需求。
   - **算法教学短板补齐策略**：在平台侧内置一份只读默认加载的**算法教学图形库（`.excalidrawlib`）**，预置 1D 数组条、常见尺寸（4×4 / 5×6 / 8×8）二维 DP 状态表框架、二叉树/链表节点与图顶点模板，让教师一键拖出使用，规避手画网格的繁琐。
2. **可选辅助定位（非实时白板）**：若后续题库/题解模块需要高质量的静态结构化配图（如带 LaTeX 公式的复杂状态机或大尺寸 DP 推导图），可单独自托管 Apache-2.0 的 `jgraph/drawio` 静态构建用于**课前/异步制图并导出 SVG/PNG**，再贴入题面或导入 Excalidraw 作为背景底图。
3. **明确不推荐 `tldraw`**：在其现行 `LICENSE.md` 下，生产部署的 License Key 强制校验与商业授权成本对本平台构成明显风险，且在 MIT 协议的 Excalidraw 已充分覆盖实时白板需求的前提下无必要引入商业闭源锁定。

---

## 统一实时通信架构建议（Part A + Part B 融合）

因为 Part A 与 Part B 均推荐采用 **FastAPI WebSocket + Redis Pub/Sub**，两者在 `Teaching Board` 中可以直接复用**同一条教室 WebSocket 连接**（每人每教室仅 1 条 WS，200 人教室仅 200 条长连接），通过消息 `channel` / `type` 路由多路复用：

```mermaid
flowchart LR
    subgraph Clients["客户端（React / Next.js）"]
        T["教师端 Teaching Board<br/>1 条 WebSocket<br/>Grid巡屏 / Focus批注 / Excalidraw写"]
        S1["共享代码学生 (1..20+)<br/>1 条 WebSocket<br/>Monaco 节流上报 / Excalidraw 只读"]
        S2["听课学生 (1..200)<br/>1 条 WebSocket<br/>Showcase 只读 / Excalidraw 只读"]
    end

    subgraph Backend["Python FastAPI (多 Uvicorn Workers)"]
        WS["Classroom WS Gateway<br/>JWT 鉴权 + 角色 RBAC + 频道多路复用"]
    end

    subgraph Redis["Redis"]
        PUB["Pub/Sub 频道<br/>code:grid / code:focus / wb:delta / wb:pointer"]
        KV["状态缓存 Hash/String (TTL)<br/>最新代码快照 / 编辑锁 lease / 白板全量元素"]
    end

    T <-->|单条复用 WS| WS
    S1 <-->|单条复用 WS| WS
    S2 <-->|单条复用 WS| WS
    WS <--> PUB
    WS <--> KV
```

### 关键工程落地要点

1. **连接与鉴权**：在 WebSocket 握手阶段复用现有 FastAPI 鉴权校验教室成员身份与角色（`teacher` / `student`），严格在服务端拦截越权写操作（如学生伪造白板写包或伪造教师接管指令）。
2. **迟到与断线重连（State Hydration）**：Redis Pub/Sub 是“发后即忘（At-most-once）”的实时广播通道（[Redis Pub/Sub 官方文档](https://redis.io/docs/latest/develop/pubsub/)），因此**必须**同时在 Redis KV/Hash 中维护最新状态（各共享学生最新代码快照、当前 Focus 锁状态、白板全量元素集合），任何用户加入或重连时先拉一次全量基线再订阅实时增量流。
3. **按需订阅与背压控制**：
   - 教师端在 Grid 分页切换时上报可见 `student_ids`，后端仅推送可见页代码更新，进一步压缩下行带宽。
   - Excalidraw 指针/激光笔流属于易失态（Ephemeral），不落 Redis KV，直接 Pub/Sub 转发，队列拥堵时可安全丢弃旧帧。
   - 若单教室白板嵌入图片（`files` 二进制 Base64），应先走 HTTP 上传对象存储/临时缓存返回 `fileId`，**禁止**通过 WebSocket 反复广播大体积 Base64 图片。

---

## 一手参考来源（Primary Sources）

### Part A：实时代码共享与协同编辑
- FastAPI WebSockets 官方文档：https://fastapi.tiangolo.com/advanced/websockets/
- Redis Pub/Sub 官方文档：https://redis.io/docs/latest/develop/pubsub/
- `redis-py` Asyncio 官方示例（含 Pub/Sub）：https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html
- Monaco Editor 官方仓库与 API 文档：https://github.com/microsoft/monaco-editor 、https://microsoft.github.io/monaco-editor/docs.html
- Yjs 官方仓库、MIT 协议与文档：https://github.com/yjs/yjs 、https://github.com/yjs/yjs/blob/main/LICENSE 、https://docs.yjs.dev/
- `y-monaco` 官方仓库与源码：https://github.com/yjs/y-monaco 、https://github.com/yjs/y-monaco/blob/master/src/y-monaco.js
- `y-websocket` 与 `@y/websocket-server` 官方仓库：https://github.com/yjs/y-websocket 、https://github.com/yjs/y-websocket/blob/master/src/y-websocket.js 、https://github.com/yjs/y-websocket-server
- `pycrdt` 与 `pycrdt-websocket` 官方仓库、文档与 ASGI/Server 源码：https://github.com/y-crdt/pycrdt 、https://github.com/y-crdt/pycrdt-websocket 、https://y-crdt.github.io/pycrdt-websocket/ 、https://github.com/y-crdt/pycrdt-websocket/blob/main/src/pycrdt/websocket/asgi_server.py 、https://github.com/y-crdt/pycrdt-websocket/blob/main/src/pycrdt/websocket/websocket_server.py
- Hocuspocus 官方仓库与 Redis 扩展：https://github.com/ueberdosis/hocuspocus 、https://github.com/ueberdosis/hocuspocus/tree/main/packages/extension-redis

### Part B：嵌入式 `Live Whiteboard`
- `jgraph/drawio` 官方仓库、Apache-2.0 协议与 README（含图标限制与非实时协同声明）：https://github.com/jgraph/drawio 、https://github.com/jgraph/drawio/blob/dev/LICENSE 、https://github.com/jgraph/drawio/blob/dev/README.md
- `jgraph/docker-drawio` 官方仓库（GPL-3.0）：https://github.com/jgraph/docker-drawio
- draw.io Embed Mode、HTML Viewer 选项、URL 参数与集成示例：https://www.drawio.com/docs/reference/embed-mode/ 、https://www.drawio.com/doc/faq/embed-html-options 、https://www.drawio.com/docs/reference/supported-url-parameters/ 、https://github.com/jgraph/drawio-integration
- Excalidraw 官方仓库、MIT 协议与开发者文档（安装、Props、Imperative API、Next.js 集成）：https://github.com/excalidraw/excalidraw 、https://github.com/excalidraw/excalidraw/blob/master/LICENSE 、https://docs.excalidraw.com/docs/@excalidraw/excalidraw/installation 、https://docs.excalidraw.com/docs/@excalidraw/excalidraw/api/props 、https://docs.excalidraw.com/docs/@excalidraw/excalidraw/api/props/excalidraw-api 、https://docs.excalidraw.com/docs/@excalidraw/excalidraw/integration
- Excalidraw 官方协作同步与对账实现源码：https://github.com/excalidraw/excalidraw/blob/master/excalidraw-app/collab/Collab.tsx 、https://github.com/excalidraw/excalidraw/blob/master/packages/excalidraw/data/reconcile.ts
- tldraw 官方仓库、License 原文、定价与同步文档：https://github.com/tldraw/tldraw 、https://github.com/tldraw/tldraw/blob/main/LICENSE.md 、https://tldraw.dev/pricing 、https://tldraw.dev/docs/sync 、https://tldraw.dev/docs/collaboration
