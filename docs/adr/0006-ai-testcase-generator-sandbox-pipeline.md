# AI-Automated `Test Case Generator` on `Judge Engine` `batch_run` with Circuit Breakers

Status: accepted

Because most imported problems from Luogu, Codeforces, and AtCoder arrive with statements and samples but without official private test data, `Test Case Generator` defaults to an asynchronous, AI-driven state machine that executes all LLM-generated and manually authored `Input Generator`s, `Reference Solution`s, and `hard`-problem brute-force cross-checks inside the existing `Judge Engine` `batch_run` (`low` priority lane) using a standardized `<tier> <seed>` `stdin` protocol, auto-materializing an immutable `Test Bundle` and publishing the problem only when every safety gate passes—and circuit-breaking back to `draft` otherwise.

## Considered Options

- **Execute Python generator scripts directly inside `apps/api` or a Celery worker**: Simpler to invoke, but creates an immediate remote code execution (RCE) and host resource-exhaustion surface whenever LLM-generated or teacher-authored scripts run.
- **Mandatory manual teacher review before publishing every generated `Test Bundle`**: High assurance, but creates an operational bottleneck when importing entire Codeforces/AtCoder contests or large Luogu problem sets.
- **Blind AI generation without multi-solution interception or brute-force cross-checking**: Fast, but silently publishes broken test suites on constructive/multi-solution problems (requiring `Special Judge`) or subtle algorithm bugs on `hard` problems.
- **AI-automated `batch_run` pipeline + `<tier> <seed>` protocol + circuit breakers (chosen)**: Reuses `ADR-0005`'s `batch_run` and `/data/staging` contract with zero `Judge Engine` changes, isolates all untrusted code inside `go-judge`, catches constructive/multi-solution problems up front, cross-checks `hard` solutions against brute-force on small cases (`n <= 10`), and lets teachers take over any tripped `draft` problem without blocking bulk onboarding.

## Consequences

- `apps/api` consumes LLM providers through an OpenAI-compatible HTTP abstraction on a low-concurrency async queue (1–2 concurrent generation jobs) with bounded self-repair retries (at most 2 repair attempts feeding `Judge Engine` compile/sample feedback back to the LLM) before tripping to `draft`.
- Every `Input Generator` reads `<tier> <seed>` (`small` / `edge` / `large`) from `stdin` and writes one `.in` file to `stdout`; default suites generate 20 cases (`5 small + 5 edge + 10 large`, configurable up to 50, `<= 16 MiB` per file, `<= 64 MiB` per `Test Bundle`), and `Reference Solution` runtime on `large` cases must stay within `<= 0.8 × time_limit_ms`.
- Problems without a valid `Test Bundle` remain strictly in `draft` (invisible in the student problem bank); constructive/multi-solution problems needing `Special Judge` halt immediately into `draft` for manual authoring.
- Every published `Test Bundle` records `provenance` (`imported` | `ai_generated` | `manual`) and optional `verified_by`. Student `Data Issue Report`s always notify maintainers for one-click downgrade to `draft`; automatic downgrade is restricted strictly to unverified `ai_generated` problems not referenced by an active `Contest` once `>= 3` distinct students report faulty data, preventing single-student griefing across `Organization`s.
- `/data/staging/<job_id>/` artifacts are retained for 24 hours for failure inspection and cleaned up automatically afterward.
