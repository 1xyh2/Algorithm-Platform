# Decoupled `Problem Importer` v1 Contract and Scoped Opaque Import API Tokens

Status: accepted

All external problem ingestion—whether uploaded through the Web UI (`.json` / `.zip`) or pushed by standalone Luogu, Codeforces, and AtCoder crawler scripts—passes through a single versioned `Problem Importer` contract (`schema_version: "1.0"`) with `(source_platform, external_id)` idempotency and partial-success batch semantics; automated crawlers authenticate to `POST /api/v1/import/problems` via revocable, database-hashed, scope-limited (`problems:import`) opaque Import API Tokens (`Authorization: Bearer <token>`), leaving browser authentication strictly on `ADR-0002` Redis HTTP-only Session Cookies.

## Considered Options

- **Coupling crawler scripts directly to MySQL tables or FastAPI internal ORM models**: Faster initial scripting, but bypasses statement XSS sanitization, local image asset rewriting, tag normalization, deduplication, and `Test Case Generator` queueing.
- **Reusing browser Session Cookies or introducing general-purpose JWTs for crawler automation**: Either forces headless login/cookie-jar hacks in CLI scripts or contradicts `ADR-0002` by introducing stateless JWTs across user endpoints.
- **Versioned `Problem Importer` contract + narrow opaque Import API Tokens (chosen)**: Gives Web UI uploads and monorepo crawler tools (`tools/crawlers/`) one validation, deduplication, and asset-ingestion boundary while keeping machine tokens strictly scoped, instantly revocable in DB, and isolated from browser auth.

## Consequences

- External crawler scripts (Luogu single-problem; Codeforces and AtCoder single-problem and full-contest with HTML-to-Markdown+LaTeX conversion) live outside `apps/api` and interact solely through `Problem Importer` v1 JSON/ZIP payloads (up to 100 problems per batch).
- Duplicate detection keys on `(source_platform, external_id)` with `on_conflict` defaulting to `skip` and optional `update_statement` (which updates statement, samples, and source metadata while preserving existing `Test Bundle`s, tags, and visibility); batch imports commit atomically per problem and return per-item `created`/`updated`/`skipped`/`failed` reports.
- Statements are stored as structured Markdown+LaTeX sections (`description`, `input_format`, `output_format`, `constraints_and_hints`) plus a separate `samples` array, supporting bundled local image rewrites (`assets/`) to avoid third-party hotlink breakage and strict XSS sanitization.
- Import API Tokens are issued only by `Super Admin` or `Org Admin`, inherit their issuer's default visibility boundary (`Platform Public` for `Super Admin`, `Org Only` for `Org Admin`), store only a cryptographic hash at rest, and cannot access non-import user endpoints.
