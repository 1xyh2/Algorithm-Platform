# Unified Problem-Bound `Coding Workspace`, Split-Table MySQL Storage, and Async SSE `Custom Run`

Status: accepted

We back the shared `/workspace` route (`Coding Workspace`) and `/problems/[id]` editor with a single unified personal file model stored in MySQL using split metadata (`workspace_nodes`) and content (`workspace_file_contents`) tables with optimistic locking (`expected_version`) and 30-day soft-delete Trash, while delivering asynchronous `Custom Run` results from `Judge Engine` (`judge:jobs:high`) to the browser via `POST` + Server-Sent Events (SSE) with Redis 30-minute ephemeral caching and polling fallback.

## Considered Options

- **Separate `/problems/[id]` drafts and `/workspace` files**: Simpler initial coupling, but fragments student code across two stores and forces manual copy-paste between problem solving and topic-organized practice folders.
- **Object storage (MinIO/S3) or single wide MySQL table for workspace files**: Object storage adds another stateful container for a tiny dataset (~100–200 MiB across 30–200 active users) and loses transactional tree moves/renames; storing `MEDIUMTEXT` directly inside the tree-node table slows full-tree listing queries with unnecessary content I/O.
- **Synchronous blocking HTTP or WebSocket-only `Custom Run` delivery**: Blocking HTTP risks reverse-proxy timeouts and hides queue states under burst load; requiring WebSockets for `Custom Run` pulls real-time connection state management into Phase 1 ahead of `Teaching Board` (Phase 3), whereas pure short polling adds 300–500 ms latency and wasted requests.
- **Unified problem-bound file model + split MySQL tables + async SSE `Custom Run` (chosen)**: Keeps single-file execution aligned with `Judge Engine` (`ADR-0005`), ensures fast tree queries and transactional directory edits with zero extra infrastructure, prevents silent multi-tab overwrites, and streams `Custom Run` completion in milliseconds over existing HTTP-only session cookies.

## Consequences

- `Coding Workspace` folders are purely organizational (max depth 5, single-file execution only); problem binding is maintained by `problem_id` rather than file path, and `/problems/[id]` lazily materializes a bound file under `Problems/` on first edit/save.
- File extensions bind strictly to language families (`.cpp` with `cpp17`/`cpp20` toggle, `.py`, `.java`, `.go`), while workspace filenames remain display-only when dispatched to `Judge Engine` (e.g., Java files still compile as `Main.java`).
- Per-user quotas cap single files at `128 KiB` (matching `Judge Engine`), `300` files, and `10 MiB` total; deleting a workspace file soft-deletes it to a 30-day Trash without ever affecting historical `Submission` snapshots.
- `Custom Run` records live strictly in `redis-cache` (30-minute TTL) and never write to MySQL `submissions`, enforcing 1 in-flight run per user and a 10 runs/min (+ 2s cooldown) sliding-window rate limit.
- The Phase 1 Monaco wrapper exposes a `LiveShareAdapter` seam (`onContentChange`, `onCursorChange`, `applyRemoteAnnotations`, `setRemoteEditLock`, remote edit application) initialized as a no-op so Phase 3 `Teaching Board` (`Live Session`) attaches without refactoring the editor.
