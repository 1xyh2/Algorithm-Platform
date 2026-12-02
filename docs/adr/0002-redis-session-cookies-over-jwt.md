# Redis-Backed HTTP-Only Session Cookies over Stateless JWT

Status: accepted

We authenticate Next.js (`apps/web`) and FastAPI (`apps/api`) using opaque session tokens stored in `HttpOnly`, `SameSite=Lax`, `Secure` cookies backed by Redis (`session:{id}` with a 7-day sliding TTL and a `user_sessions:{user_id}` index set), rather than stateless Bearer JWTs in `localStorage`.

## Considered Options

- **Stateless JWT in `localStorage` + `Authorization: Bearer`**: Avoids a Redis lookup per request, but cannot immediately revoke active sessions on password reset or account disablement, exposes tokens to XSS, and complicates Next.js SSR guards and WebSocket authentication.
- **HTTP-only cookie + Redis server-side session (chosen)**: Costs one sub-millisecond Redis lookup per request (negligible at 30–200 concurrent users) while delivering instant multi-device revocation, XSS protection, native SSR cookie forwarding, and clean cookie-based FastAPI WebSocket handshakes for `Teaching Board`.

## Consequences

- Multi-device concurrent login is allowed by default (e.g., teacher viewing `Teaching Board` student grid on desktop while drawing on `Live Whiteboard` on a tablet), tracked via `user_sessions:{user_id}`.
- Password resets and account disablement delete all keys in `user_sessions:{user_id}` for immediate logout across devices.
- Phase 2 exam-mode `Contest`s can enforce optional single-session/device locking directly on the Redis session store without changing the auth protocol.
