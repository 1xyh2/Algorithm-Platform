# Phase 1 / 2 / 3 Architecture Handoff Blueprint

This document is the canonical handoff index bridging the completed Wayfinder architecture map ([Map: Algorithm Practice & Live Teaching Platform Architecture](https://github.com/1xyh2/Algorithm-Platform/issues/1)) to implementation specs (`$to-spec`) and vertical-slice execution tickets (`$to-tickets`).

All terminology follows [`GLOSSARY.md`](../../GLOSSARY.md). All irreversible architectural trade-offs live in [`docs/adr/`](../adr/) and are indexed rather than restated here.

---

## 1. Repository Isolation & Architecture Baseline

- **Monorepo Layout**:
  - `services/judge-engine`: Standalone reusable Go `Judge Engine` (**zero** dependency on `apps/api`, `apps/web`, MySQL, or platform domain entities).
  - `apps/api`: Python FastAPI backend (`api` HTTP/SSE/WS workers + single-replica `api-worker` for Result Stream consumption, AI pipelines, async exports, alerts, and GC) + exclusive Alembic migration ownership (`apps/api/alembic/`).
  - `apps/web`: Next.js / React + TypeScript frontend using **Option A (Top-Nav Community Stream · Light Clean)** shell + full-bleed dark coding split views.
  - `tools/crawlers`: Standalone two-stage Python CLI crawler toolchain (Luogu, Codeforces, AtCoder) communicating solely through the `Problem Importer` v1 HTTP contract.
  - `deploy`: Docker Compose standard (`8C/16G`) and compact (`4C/8G`, `compose.compact.yml`) topologies, host-first Nginx config template, preflight/env/backup-verification scripts, and optional `--profile proxy` / `--profile observability`.
- **Target Scale**: 30–200 concurrent classroom/contest users across multiple `Organization`s on lightweight single-host self-hosted servers (Linux `>= 5.19` with cgroup v2).

---

## 2. Canonical Decision & Artifact Index

### Architecture Decision Records (`docs/adr/0001`–`0016`)

| ADR | Scope | Decision Issue |
| --- | --- | --- |
| [`ADR-0001`](../adr/0001-multi-org-rbac-and-hybrid-sharing.md) | Multi-`Organization` 4-role RBAC & hybrid sharing (404 cross-org isolation) | [#5](https://github.com/1xyh2/Algorithm-Platform/issues/5) |
| [`ADR-0002`](../adr/0002-redis-session-cookies-over-jwt.md) | Redis HTTP-only session cookies (`session:{id}` + `user_sessions:{user_id}`) | [#5](https://github.com/1xyh2/Algorithm-Platform/issues/5) |
| [`ADR-0003`](../adr/0003-go-judge-sidecar-sandbox.md) | `criyle/go-judge` privileged sidecar + non-privileged Go orchestrator | [#6](https://github.com/1xyh2/Algorithm-Platform/issues/6) |
| [`ADR-0004`](../adr/0004-redis-streams-judge-queue.md) | Dedicated `redis-mq` Redis Streams (`high`/`normal`/`low`, DLQ, `JobTransport`) | [#6](https://github.com/1xyh2/Algorithm-Platform/issues/6) |
| [`ADR-0005`](../adr/0005-judge-engine-contract-and-test-bundles.md) | Domain-agnostic `Judge Engine` v1 contract & immutable `Test Bundle`s | [#6](https://github.com/1xyh2/Algorithm-Platform/issues/6) |
| [`ADR-0006`](../adr/0006-ai-testcase-generator-sandbox-pipeline.md) | AI `Test Case Generator` via `batch_run` (`<tier> <seed>`) & circuit breakers | [#7](https://github.com/1xyh2/Algorithm-Platform/issues/7) |
| [`ADR-0007`](../adr/0007-problem-importer-contract-and-token-auth.md) | `Problem Importer` v1 contract & scoped opaque Import API Tokens | [#7](https://github.com/1xyh2/Algorithm-Platform/issues/7) |
| [`ADR-0008`](../adr/0008-coding-workspace-storage-and-custom-run-flow.md) | Unified `Coding Workspace`, split MySQL storage & async SSE `Custom Run` | [#8](https://github.com/1xyh2/Algorithm-Platform/issues/8) |
| [`ADR-0009`](../adr/0009-contest-scoring-standings-and-isolation.md) | `Assignment` completion & unified `Contest` (`CF`/`ICPC`/`OI`/`IOI`, `Exam Mode`) | [#9](https://github.com/1xyh2/Algorithm-Platform/issues/9) |
| [`ADR-0010`](../adr/0010-unified-markdown-security-and-mysql-search.md) | Unified no-raw-HTML Markdown+LaTeX, `Code Template`s, `Discussion Thread`s & `ngram` search | [#10](https://github.com/1xyh2/Algorithm-Platform/issues/10) |
| [`ADR-0011`](../adr/0011-dual-track-attendance-and-profile-analytics-projection.md) | Dual-track `Daily Check-in` vs `Attendance Session` & `user_problem_status` projection | [#13](https://github.com/1xyh2/Algorithm-Platform/issues/13) |
| [`ADR-0012`](../adr/0012-multi-org-governance-and-problem-stewardship.md) | `Platform Public` stewardship, `start_at` bundle pinning, quotas & `X-Acting-Org-Id` | [#14](https://github.com/1xyh2/Algorithm-Platform/issues/14) |
| [`ADR-0013`](../adr/0013-mysql-schema-boundaries-and-indexing.md) | 44-table MySQL 8 schema boundaries, generated-column invariants & phased Alembic | [#16](https://github.com/1xyh2/Algorithm-Platform/issues/16) |
| [`ADR-0014`](../adr/0014-deployment-topology-observability-and-backup.md) | Single-host Compose presets, host-first Nginx, 4-network isolation, alerts & `restic` backup | [#17](https://github.com/1xyh2/Algorithm-Platform/issues/17) |
| [`ADR-0015`](../adr/0015-decoupled-crawler-pipeline-and-bilingual-ai-translation.md) | Standalone `tools/crawlers/` CLI & server-side DeepSeek bilingual translation | [#15](https://github.com/1xyh2/Algorithm-Platform/issues/15) |
| [`ADR-0016`](../adr/0016-teaching-board-realtime-sync-and-whiteboard.md) | `Teaching Board` (`Live Session`, `Broadcast Stage`, Floor Control) & `Live Whiteboard` | [#11](https://github.com/1xyh2/Algorithm-Platform/issues/11) |

### Reference Research & Validated Prototype Branches (Unmerged Archive Branches)

- **Judge Sandbox Research**: [`research/oj-judge-sandbox`](https://github.com/1xyh2/Algorithm-Platform/blob/research/oj-judge-sandbox/docs/research/oj-judge-sandbox.md) (Issue [#2](https://github.com/1xyh2/Algorithm-Platform/issues/2))
- **MQ Research**: [`research/mq-python-go-judge`](https://github.com/1xyh2/Algorithm-Platform/blob/research/mq-python-go-judge/docs/research/mq-python-go-judge.md) (Issue [#3](https://github.com/1xyh2/Algorithm-Platform/issues/3))
- **Realtime Code & Whiteboard Research**: [`research/realtime-code-whiteboard`](https://github.com/1xyh2/Algorithm-Platform/blob/research/realtime-code-whiteboard/docs/research/realtime-code-whiteboard.md) (Issue [#4](https://github.com/1xyh2/Algorithm-Platform/issues/4))
- **Platform App Shell Prototype (Option A)**: [`prototype/platform-shell-layout`](https://github.com/1xyh2/Algorithm-Platform/blob/prototype/platform-shell-layout/prototypes/platform-shell-prototype/index.html) (Issue [#18](https://github.com/1xyh2/Algorithm-Platform/issues/18))
- **Teaching Board Layout Prototype (Option A)**: [`prototype/teaching-board-layout`](https://github.com/1xyh2/Algorithm-Platform/blob/prototype/teaching-board-layout/prototypes/teaching-board-prototype/index.html) (Issue [#12](https://github.com/1xyh2/Algorithm-Platform/issues/12))

---

## 3. Delivery Phase & 44-Table Schema Boundaries

### Phase 1A — Core Classroom MVP (End-to-End Usable Milestone)
- **Capabilities**: Docker Compose + Nginx + preflight baseline; standalone `Judge Engine` (`custom_run`, `submission`, `batch_run`, 4 languages, `Special Judge`); 4-role multi-`Organization` RBAC + Redis session cookies + `Super Admin` `X-Acting-Org-Id` banner + cross-org 404 isolation; `Organization`/`Class`/`User` management + idempotent `seed` CLI; Problem Bank CRUD + safe Markdown/LaTeX + `media_assets` + manual/ZIP `Problem Importer` + `Test Bundle` upload & publish gate; unified `Coding Workspace` (`/workspace` & `/problems/[id]`) + SSE `Custom Run` + `Submission` grading; `Daily Check-in`, `Attendance Session`, incremental `user_problem_status`, `/profile/[username]` practice/attendance views, and modular role homepages (`/dashboard`, `/teach`, `/org`, `/admin`).
- **Tables (subset of Phase 1's 27 tables, landed via incremental Alembic revisions)**:
  `organizations`, `users`, `classes`, `class_teachers`, `class_students`, `problems`, `problem_statements`, `topic_tags`, `problem_topic_tags`, `test_bundles`, `media_assets`, `workspace_nodes`, `workspace_file_contents`, `submissions`, `submission_details`, `user_problem_status`, `user_daily_checkins`, `attendance_sessions`, `attendance_records`, `attendance_audit_logs` (20 tables).

### Phase 1B — Automated Problem Supply, Multi-Org Governance & Production Ops
- **Capabilities**: Revocable Import API Tokens; standalone `tools/crawlers/` CLI (Luogu/Codeforces/AtCoder two-stage cache + `SVG->PNG` rasterization); AI `Test Case Generator` (`batch_run` state machine + self-repair + brute-force check + circuit breaker); server-side DeepSeek bilingual translation; `Promotion Request`, `problem_edit_proposals`, `Data Issue Report` guarded downgrade; `Organization` `suspended`/`archived` draining + 24h async ZIP `org_exports` + per-org quotas/judge fairness + transparent `audit_logs`; `/admin/system` health panel + 30s Webhook alerts + `restic` daily DB-before-files backup & `verify-backup.sh` restore drill + optional `--profile observability`.
- **Tables (completing Phase 1's 27 tables)**:
  `import_api_tokens`, `audit_logs`, `org_exports`, `testcase_gen_jobs`, `data_issue_reports`, `promotion_requests`, `problem_edit_proposals` (7 tables; Phase 1 cumulative = **27 tables**).

### Phase 2 — `Assignment`s & `Contest`s (`Exam Mode`)
- **Capabilities**: `Assignment` dynamic class/student targeting, cross-entry-point completion matrix (reusing `user_problem_status`), soft/hard deadlines, CSV export; unified `Contest` engine (`CF`/`ICPC`/`OI`/`IOI`), `Scoreboard Freeze` dual-view Redis cache + 5s `ETag` polling, `start_at` `Test Bundle` version pinning, autonomous org `Rejudge`, finalized standings snapshots feeding `/profile/[username]`, `Upsolving`, and `Exam Mode` (workspace lock, hidden standings, Redis single-device handover with proctor alerts).
- **Tables (+7; cumulative = 34 tables)**:
  `assignments`, `assignment_problems`, `assignment_targets`, `contests`, `contest_target_classes`, `contest_problems`, `contest_participants`.

### Phase 3 — `Teaching Board`, `Live Whiteboard` & Community Knowledge
- **Capabilities**: `Live Session` (1 active per `Class`, FastAPI WS + Redis Pub/Sub multiplexing, bounded send queue `cap=32` + `4408` slow-consumer rehydrate); `Teaching Board` Option A (adaptive paginated grid `grid.subscribe`, Focus drawer with Monaco Decorations annotations, 60s sliding-lease Floor Control + teacher `Custom Run`, explicit 4-state `Broadcast Stage` with anonymous showcase); `@excalidraw/excalidraw` `Live Whiteboard` (up to 10 pages, polite viewport follow, 30-day snapshots); `Code Template` library (revisions, teacher verification, read-only workspace import); `Discussion Thread`s (`Problem Discussion` with active-contest auto-lock, `Org Forum`) + `Template Comment`s + MySQL `FULLTEXT (ngram)` search + `moderation_logs`.
- **Tables (+10; cumulative = 44 tables)**:
  `live_sessions`, `live_whiteboard_snapshots`, `code_templates`, `code_template_topic_tags`, `code_template_revisions`, `template_comments`, `discussion_threads`, `discussion_replies`, `content_upvotes`, `moderation_logs` (plus adding the FK on `attendance_sessions.live_session_id` -> `live_sessions.id`).

---

## 4. Mandatory Phase 1 Cross-Phase Seams (Locked)

Every Phase 1 spec and ticket must honor these seams so Phases 2 and 3 land without refactoring core code or locking hot tables:

1. **Schema Seams (`ADR-0013`)**:
   - `submissions` ships in Phase 1A with `context_type` (`practice | contest | upsolving`, writing `practice` only in Phase 1), nullable `context_id`, and all 4 composite indexes (including `(context_type, context_id, problem_id, user_id, created_at)`).
   - `attendance_sessions` ships in Phase 1A with nullable `live_session_id` (FK constraint attached in Phase 3).
   - `media_assets` and the zero-raw-HTML Markdown+LaTeX renderer (`remark`/`rehype` + `KaTeX`) ship in Phase 1A as shared platform primitives reused directly in Phase 3.
   - Alembic migrations land incrementally per vertical slice (standardized `MetaData(naming_convention=...)`, explicit DDL review for generated columns/`CHECK`/`ngram`, idempotent CLI seeding outside migrations).
2. **Editor & App Shell Seams (`ADR-0008`, Issue #18)**:
   - The Phase 1A Monaco wrapper exposes a no-op `LiveShareAdapter` interface (`onContentChange`, `onCursorChange`, `applyRemoteAnnotations`, `setRemoteEditLock`, remote edit application) plus extension hooks for `Code Template` import and `Exam Mode` workspace tree locking.
   - Unshipped Phase 2/3 navigation items and homepage widgets are **hidden** behind explicit feature flags (no disabled/placeholder "Coming Soon" chrome in production builds).
3. **Auth & Edge Proxy Seams (`ADR-0002`, `ADR-0014`)**:
   - Redis sessions always maintain both `session:{id}` and `user_sessions:{user_id}` so Phase 2 `Exam Mode` single-device handover requires zero auth-protocol change.
   - `deploy/nginx/algorithm-platform.conf` ships in Phase 1A with `client_max_body_size 128m`, SSE unbuffered proxy rules, and `/api/v1/live-sessions/` WebSocket `3600s` upgrade rules preconfigured.

---

## 5. Spec Slicing Strategy & S0–S9 Vertical Build Order

### Five-Spec Slicing Plan (Rolling Cadence)

Execute `$to-spec` → `$to-tickets` in rolling order: **author and execute Spec 1 → Spec 2 → Spec 3 first**, then expand **Spec 4** and **Spec 5** once Phase 1 operational feedback is banked.

| # | Spec Track | Slices | Primary Testing Seams |
| --- | --- | --- | --- |
| 1 | `judge-engine` (standalone reusable contract) | S0 (sandbox/mq), S1 | `redis-mq` Streams v1 JSON contract + `go-judge` gRPC container + read-only `/data/testcases` volume (zero API/DB) |
| 2 | `phase-1a-core-mvp` | S0 (full base), S2, S3, S4 | FastAPI HTTP/SSE endpoints against real MySQL + Redis + `Judge Engine` containers; Playwright critical-path flows |
| 3 | `phase-1b-supply-and-governance` | S5, S6 | `Problem Importer` v1 HTTP endpoint + CLI offline fixture cache; OpenAI-compatible mock server for AI `batch_run`/translation; backup/restore script verification |
| 4 | `phase-2-assignments-and-contests` | S7 | Contest lifecycle & `Exam Mode` API/Redis integration tests (clock injection + multi-session device handover + Rejudge) |
| 5 | `phase-3-live-classroom-and-community` | S8, S9 | FastAPI WebSocket + Redis Pub/Sub multi-client session tests (grid pagination, 60s lease, `4408` slow consumer) + MySQL `ngram` search & active-contest discussion lock tests |

### Ordered Vertical Slices (`S0`–`S9`)

- **S0 — Base Infra & Reproducible Dev/Prod Topology**: Monorepo isolation skeleton, `preflight-check.sh`, `init-env.sh`, standard/compact Compose files (`mysql` with `ngram_token_size=2`, `redis-cache`, `redis-mq`, `judge-sandbox`, 4-tier networks), Nginx config template.
- **S1 — Standalone `Judge Engine`**: Go worker (`custom_run`/`submission`/`batch_run`), 4 language profiles, `Test Bundle` reader, sandboxed `Special Judge`, slot isolation, `XCLAIM` lease renewal, DLQ.
- **S2 — Auth, Multi-Org RBAC & App Shell**: Redis session cookies, 4-role enforcement, cross-org 404 isolation, `Super Admin` `X-Acting-Org-Id` banner, `Organization`/`Class`/`User` CRUD, `seed` CLI, Option A top-nav shell.
- **S3 — Problem Bank, Manual/ZIP Importer & Dual-Track Attendance**: Problem CRUD, safe Markdown+LaTeX, `media_assets`, manual/ZIP `Problem Importer`, `Test Bundle` upload + publish gate, `Daily Check-in`, `Attendance Session`, role homepages.
- **S4 — `Coding Workspace`, SSE `Custom Run` & `Submission` Loop**: `/workspace` + `/problems/[id]` split editor (with no-op `LiveShareAdapter`), optimistic lock + 30-day Trash, SSE `Custom Run`, `Submission` pipeline, `user_problem_status` projection, `/profile/[username]`. *(Phase 1A MVP Gate)*
- **S5 — Automated Problem Supply & AI Pipelines**: Import API Token, `tools/crawlers/` (Luogu/CF/AtCoder + `SVG->PNG`), AI `Test Case Generator`, DeepSeek bilingual translation.
- **S6 — Multi-Org Governance & Production Ops**: `Promotion Request`, `problem_edit_proposals`, `Data Issue Report` downgrade, org `suspended`/`archived` drain + 24h ZIP `org_exports`, `audit_logs`, `/admin/system` + 30s Webhook alerts, `restic` backup & `verify-backup.sh`. *(Phase 1B Gate)*
- **S7 — `Assignment` & `Contest` / `Exam Mode`**: `Assignment` matrix/CSV, 4-format `Contest` engine, `Scoreboard Freeze`, `start_at` bundle pinning, `Upsolving`, `Exam Mode` handover + proctor alerts. *(Phase 2 Gate)*
- **S8 — `Teaching Board` & `Live Whiteboard`**: WS + Redis Pub/Sub `Live Session`, Option A paginated grid + Focus drawer + 60s Floor Control + `Broadcast Stage`, Excalidraw `Live Whiteboard`, `attendance_sessions.live_session_id` FK.
- **S9 — `Code Template` Library & `Discussion Thread`s**: `Code Template` CRUD/revisions/workspace import, `Problem Discussion` (contest auto-lock) + `Org Forum` + `Template Comment`, `FULLTEXT (ngram)` search, `moderation_logs`. *(Phase 3 Gate)*

### Universal Slice Definition of Done (DoD)

Every vertical slice is done only when all three gates pass:
1. **Automated Unit & Real-Container Integration Tests**: Verified against real MySQL / Redis / `go-judge` containers (no mocking of tenant authorization, DB constraints, or sandbox boundaries); every tenant-scoped endpoint includes cross-`Organization` `404` authorization tests; S1 includes Go contract tests covering all `Verdict`s, `Special Judge`, crash recovery (`XAUTOCLAIM`), and `internal: true` network isolation.
2. **Critical-Path E2E Smoke**: Every UI-bearing slice adds Playwright smoke coverage for its primary user journey (full cross-module regression runs at each phase gate).
3. **Migration, Health & Isolation Checks**: Alembic `upgrade head` succeeds cleanly from both an empty database and the prior slice's schema; `docker compose up` passes `/healthz` and `/readyz` across all active services; `services/judge-engine` retains zero imports or runtime coupling to platform code or MySQL.

---

## 6. Explicitly Out of Scope

- Live audio/video streaming or conferencing inside `Teaching Board`.
- Billing, payments, or commercial subscription tiers.
- Open-internet self-registration and public community moderation.
- Interactive Judge (`交互题`) bidirectional judging.
- Client-side webcam/screen-lock exam proctoring, Codeforces Pretests/Hacks/Rooms, and personal Virtual Contests.
- Cross-organization joint `Contest`s.

---

## 7. Next-Step `$to-spec` → `$to-tickets` Workflow

1. **Start with Spec 1 (`judge-engine`)**: Open a fresh session referencing this blueprint + `ADR-0003`, `ADR-0004`, `ADR-0005`, `ADR-0014` and run `$to-spec`, then `$to-tickets` on the published spec issue.
2. **Follow with Spec 2 (`phase-1a-core-mvp`)**: Reference this blueprint + `ADR-0001`, `ADR-0002`, `ADR-0007`, `ADR-0008`, `ADR-0010` (Markdown/assets), `ADR-0011`, `ADR-0013`, `ADR-0014`, and `prototype/platform-shell-layout`; run `$to-spec` → `$to-tickets`.
3. **Continue to Spec 3 (`phase-1b-supply-and-governance`)**: Reference `ADR-0006`, `ADR-0007`, `ADR-0012`, `ADR-0014`, `ADR-0015`; run `$to-spec` → `$to-tickets`.
4. **Expand Spec 4 (`phase-2`) and Spec 5 (`phase-3`) after Phase 1 validation**: Keep the locked seams above intact so Phase 2 and Phase 3 drop in cleanly.
