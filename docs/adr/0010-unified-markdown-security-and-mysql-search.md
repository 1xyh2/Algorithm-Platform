# Unified No-Raw-HTML Markdown+LaTeX Pipeline, Tenant-Scoped Media Assets, and MySQL `ngram` Search

Status: accepted

We standardize all platform Markdown authoring (problems, `Discussion Thread`s, `Template Comment`s, and `Code Template` notes) on a single raw-Markdown split-preview editor and a strict no-raw-HTML rendering pipeline (`remark` + `rehype` + `KaTeX` with `trust: false` and macro expansion caps + syntax highlighting + safe URL scheme allowlist), pair it with tenant-authenticated media uploads (`PNG`/`JPEG`/`WebP`/`GIF` only, `SVG` explicitly rejected, abstracted over a local Docker volume with 24-hour orphan GC), and back `Code Template` and `Discussion Thread` search with MySQL 8 `FULLTEXT (ngram)` plus structured B-Tree indexes rather than a dedicated search engine.

## Considered Options

- **WYSIWYG block editor (TipTap / Milkdown) and raw HTML passthrough (`rehype-raw`)**: Friendlier for non-technical prose, but fragile when OI users paste raw `$...$`/`$$...$$` LaTeX and nested code blocks, and enabling raw HTML expands the stored-XSS attack surface across multi-organization user-generated content.
- **External image hotlinks only, or allowing `SVG` uploads**: Zero local storage overhead, but external URLs break behind campus networks and leak viewer IPs via tracking pixels, while user-uploaded `SVG` files can embed executable `<script>` payloads causing stored XSS under the platform origin.
- **Dedicated search engine (Meilisearch / Elasticsearch)**: Stronger typo tolerance and ranking, but adds another stateful memory-resident container and MySQL-to-search dual-write synchronization overhead for a lightweight Docker Compose deployment serving 30–200 concurrent users.
- **Strict no-raw-HTML Markdown pipeline + controlled binary media assets + MySQL 8 `FULLTEXT (ngram)` (chosen)**: Protects all Markdown surfaces with one uniform XSS boundary, keeps image assets tenant-isolated and self-cleaning without extra infrastructure, and handles mixed Chinese/English algorithm queries (e.g., `线段树`, `Dijkstra`) natively inside MySQL.

## Consequences

- **Uniform XSS & DoS boundary**: Frontend rendering disables raw HTML passthrough, restricts link/image URLs to `http:`, `https:`, `mailto:`, and safe relative paths (blocking `javascript:` and `data:`), enforces `KaTeX` `trust: false` and `maxExpand` limits, and applies equally across Problem Bank statements (`ADR-0007`), `Discussion Thread`s, `Template Comment`s, and `Code Template` notes.
- **Controlled media asset lifecycle**: User-uploaded Markdown images are validated by magic bytes (rejecting `SVG`), capped at `5 MiB` per file, `10` images per post/template, and `30` uploads/hour/user via Redis rate limiting, served through `/api/v1/assets/{asset_id}` with `Organization` + `Private`-resource authorization checks (returning `404` cross-org) and `X-Content-Type-Options: nosniff`; unattached `pending` uploads are garbage-collected after 24 hours.
- **Zero-extra-infra search**: `Code Template` and `Discussion Thread` tables maintain MySQL 8 `FULLTEXT` indexes using the built-in `ngram` parser alongside composite B-Tree indexes (`org_id`, `language`, `status`, `updated_at`) and shared `topic_tags` join tables; external image URLs remain disabled by default for user-generated discussions/templates (while `Problem Importer` retains its local asset rewrite pipeline per `ADR-0007`).
