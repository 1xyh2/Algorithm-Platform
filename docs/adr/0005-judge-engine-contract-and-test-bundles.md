# Domain-Agnostic Judge Engine Contract and Immutable `Test Bundle` Storage

Status: accepted

`services/judge-engine` exposes a strictly domain-agnostic, unified asynchronous MQ contract supporting three job primitives (`custom_run`, `submission`, `batch_run`), separates caller-supplied business limits from engine-owned language runtime profiles, and reads test cases via an immutable `Test Bundle` (`bundle_id` + `version`) contract behind a `TestCaseStore` interface—defaulting in Phase 1 to a shared read-only volume (`/data/testcases:ro`) with an isolated `/data/staging` volume for large `batch_run` outputs.

## Considered Options

- **Problem-aware `Judge Engine` querying MySQL directly**: Couples the Go service to platform schemas and makes standalone reuse in external projects impossible.
- **Synchronous HTTP/gRPC path for `Custom Run` alongside MQ for `Submission`**: Splits admission control and backpressure across two entrypoints and risks saturating the sandbox outside the slot scheduler.
- **MinIO/S3 object storage on Day 1**: Adds another stateful container and memory footprint for a single-host/small-cluster Docker Compose setup, losing `go-judge` `-src-prefix` local-fd zero-copy reads.
- **Unified async MQ + immutable `Test Bundle` + `TestCaseStore` (chosen)**: Keeps one scheduling/observability model, eliminates read/write races on updated test cases, avoids pushing multi-megabyte test suites through Redis Streams, and lets multi-host deployments add an HTTP/S3 `TestCaseStore` adapter without changing the public contract.

## Consequences

- `Judge Engine` never accesses business databases and never mutates `/data/testcases`; updating a problem's test data always publishes a new immutable `<version>` directory containing `manifest.json`, `cases/`, and optional `spj/`.
- Callers (`apps/api` or external projects) compute final `time_limit_ms` and `memory_limit_kb` per their own fairness policy (e.g., OI vs practice multipliers), while `Judge Engine` owns compiler flags, runtime guardrails, `standard` / `float_tolerance` / Testlib-compatible sandboxed `Special Judge` execution (caching compiled SPJ `fileId`s by `bundle_id:version`), and raw per-case/subtask evaluation.
- Result Stream events carry `job_id`, monotonic `seq`, and `is_final`; callers enforce terminal-state idempotency (never overwriting a terminal `Verdict`) while keeping `Contest`/`Assignment` business scoring rules inside `apps/api`.
- Bidirectional interactive judging (`Interactive Judge`) is explicitly out of scope.
