#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec5-s8-t94-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s8-t94-$$"
WEB_IMAGE="algorithm-platform-web:s8-t94-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s8-t94-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s8t94-XXXXXX)"
ENV_FILE="$TMP_ROOT/s8t94.env"
COMPOSE_OVERRIDE="$TMP_ROOT/compose.override.yml"

cleanup_stack() {
  if [[ -f "$ENV_FILE" && -f "$COMPOSE_OVERRIDE" ]]; then
    docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
      -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$WEB_IMAGE" "$ENGINE_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT" "$PW_TMPDIR"
  exit "$rc"
}
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

pick_free_ports() {
  python3 - "$1" <<'PY'
import socket, sys
count = int(sys.argv[1])
preferred = [18610, 18611, 18612, 18613, 18614, 18615]
socks = []
ports = []
for cand in preferred[:count]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", cand))
        ports.append(str(cand))
        socks.append(s)
    except OSError:
        s.close()
        s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s2.bind(("127.0.0.1", 0))
        ports.append(str(s2.getsockname()[1]))
        socks.append(s2)
while len(ports) < count:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    ports.append(str(s.getsockname()[1]))
    socks.append(s)
for s in socks:
    s.close()
print(" ".join(ports))
PY
}

docker_build_with_proxy() {
  local args=()
  if [[ -n "${HTTP_PROXY:-}${HTTPS_PROXY:-}${http_proxy:-}${https_proxy:-}" ]]; then
    args+=(--network=host)
    [[ -n "${HTTP_PROXY:-}" ]] && args+=(--build-arg "HTTP_PROXY=$HTTP_PROXY")
    [[ -n "${HTTPS_PROXY:-}" ]] && args+=(--build-arg "HTTPS_PROXY=$HTTPS_PROXY")
    [[ -n "${NO_PROXY:-}" ]] && args+=(--build-arg "NO_PROXY=$NO_PROXY")
    [[ -n "${http_proxy:-}" ]] && args+=(--build-arg "http_proxy=$http_proxy")
    [[ -n "${https_proxy:-}" ]] && args+=(--build-arg "https_proxy=$https_proxy")
    [[ -n "${no_proxy:-}" ]] && args+=(--build-arg "no_proxy=$no_proxy")
  fi
  docker build "${args[@]}" "$@"
}

wait_healthy() {
  local container="$1"
  local timeout="${2:-120}"
  local elapsed=0
  while (( elapsed < timeout )); do
    local state
    state="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container" 2>/dev/null || true)"
    if [[ "$state" == "healthy" ]]; then
      return 0
    fi
    if [[ "$state" == "unhealthy" || "$state" == "exited" || "$state" == "dead" ]]; then
      docker logs "$container" >&2 || true
      fail "Container $container entered state '$state'"
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done
  docker logs "$container" >&2 || true
  fail "Timed out waiting for $container to become healthy"
}

assert_zero_leftovers() {
  local c n v
  c="$(docker ps -aq --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  n="$(docker network ls -q --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  v="$(docker volume ls -q --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  if [[ -n "$c" || -n "$n" || -n "$v" ]]; then
    fail "$COMPOSE_PROJECT left Docker resources behind (containers=$c networks=$n volumes=$v)"
  fi
  pass "$COMPOSE_PROJECT torn down cleanly with zero leftover Docker artifacts"
}

echo "=== 0. Verify static hard boundaries & feature flag invariant ==="
for boundary in services/judge-engine deploy/nginx deploy/observability apps/api/alembic/versions; do
  if git -C "$REPO_ROOT" rev-parse --verify origin/main >/dev/null 2>&1; then
    bdiff="$(git -C "$REPO_ROOT" diff origin/main -- "$boundary/")"
    [[ -z "$bdiff" ]] || fail "$boundary/ has unexpected diff!"
  fi
  buntracked="$(git -C "$REPO_ROOT" status --porcelain -- "$boundary/")"
  [[ -z "$buntracked" ]] || fail "$boundary/ has modified/untracked files: $buntracked"
done
if ! grep -q "teachingBoardLive: false" "$REPO_ROOT/apps/web/src/lib/feature-flags.ts"; then
  fail "teachingBoardLive must remain false in S8.2 (flips in #98 S9.3)"
fi
pass "Hard boundaries verified and teachingBoardLive remains false"

echo "=== 1. Run frontend typecheck, unit tests, and production build ==="
if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(cd "$REPO_ROOT/apps/web" && npm run typecheck && npm test && npm run build)
pass "Frontend typecheck, unit tests, and Next.js build passed"

echo "=== 2. Build API, Web, and Judge Engine images ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$WEB_IMAGE" "$REPO_ROOT/apps/web"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
pass "Built API runtime, Web standalone, and Judge Engine images"

echo "=== 3. Generate ephemeral .env and boot real 10-container stack (with api + api-2) ==="
read -r NGINX_PORT API_PORT WEB_PORT <<<"$(pick_free_ports 3)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$WEB_PORT" "$NGINX_PORT" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "APP_ENV": "test",
    "APP_BASE_URL": f"http://127.0.0.1:{sys.argv[4]}",
    "API_HOST_PORT": sys.argv[2],
    "WEB_HOST_PORT": sys.argv[3],
    "NGINX_LISTEN_ADDR": "127.0.0.1",
    "NGINX_HTTP_PORT": sys.argv[4],
    "API_IMAGE": sys.argv[5],
    "WEB_IMAGE": sys.argv[6],
    "COOKIE_SECURE": "false",
    "UVICORN_WORKERS": "2",
}
seen = set()
out = []
for line in env_path.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        key = line.split("=", 1)[0]
        if key in overrides:
            out.append(f"{key}={overrides[key]}")
            seen.add(key)
            continue
    out.append(line)
for key, val in overrides.items():
    if key not in seen:
        out.append(f"{key}={val}")
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
chmod 600 "$ENV_FILE"

cat >"$COMPOSE_OVERRIDE" <<EOF
services:
  judge-sandbox:
    image: ${SANDBOX_IMAGE}
  judge-engine:
    image: ${ENGINE_IMAGE}
  api:
    environment:
      APP_BASE_URL: \${APP_BASE_URL:-}
  api-2:
    image: ${API_RUNTIME_IMAGE}
    restart: unless-stopped
    environment:
      APP_ENV: test
      APP_BASE_URL: \${APP_BASE_URL:-}
      SERVICE_NAME: api
      API_LOG_LEVEL: info
      UVICORN_WORKERS: "1"
      MYSQL_HOST: mysql
      MYSQL_PORT: "3306"
      MYSQL_DATABASE: \${MYSQL_DATABASE:-algorithm_platform}
      MYSQL_USER: \${MYSQL_USER:-algo_app}
      MYSQL_PASSWORD: \${MYSQL_PASSWORD}
      REDIS_CACHE_HOST: redis-cache
      REDIS_CACHE_PORT: "6379"
      REDIS_CACHE_PASSWORD: \${REDIS_CACHE_PASSWORD}
      REDIS_MQ_HOST: redis-mq
      REDIS_MQ_PORT: "6379"
      REDIS_MQ_PASSWORD: \${REDIS_MQ_PASSWORD}
      REDIS_REALTIME_URL: \${REDIS_REALTIME_URL:-}
      SESSION_SECRET_SALT: \${SESSION_SECRET_SALT}
      FORTUNE_SECRET_SALT: \${FORTUNE_SECRET_SALT}
      COOKIE_SECURE: "false"
      TESTCASES_DIR: /data/testcases
      ASSETS_DIR: /data/assets
      STAGING_DIR: /data/staging
      EXPORTS_DIR: /data/exports
      BACKUPS_DIR: /backups
    volumes:
      - judge_testcases_data:/data/testcases:rw
      - platform_assets_data:/data/assets:rw
      - judge_staging_data:/data/staging:rw
      - platform_exports_data:/data/exports:rw
    networks:
      - app
      - judge-mq
    depends_on:
      mysql:
        condition: service_healthy
      redis-cache:
        condition: service_healthy
      redis-mq:
        condition: service_healthy
    healthcheck:
      test: ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)\""]
      interval: 5s
      timeout: 3s
      retries: 15
      start_period: 10s
EOF

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine api api-2 api-worker web nginx

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-2 api-worker web nginx; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "All 10 real containers booted healthy (NGINX=$NGINX_PORT API=$API_PORT WEB=$WEB_PORT)"

echo "=== 4. Run Alembic upgrade head, seed base fixtures, and create S8.2 E2E fixtures ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api sh -ec '
    alembic upgrade head
    python -m app.cli seed >/dev/null
  '

api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"

E2E_INFO="$(docker exec -i "$api_cid" python - < "$SCRIPT_DIR/lib/seed-teaching-board.py")"
read -r E2E_STU1_ID E2E_PROBLEM_CODE <<<"$(printf '%s\n' "$E2E_INFO" | tail -n 1)"
[[ -n "$E2E_STU1_ID" && -n "$E2E_PROBLEM_CODE" ]] || fail "Failed to seed E2E fixtures: $E2E_INFO"
pass "Seeded S8.2 fixtures (stu1_id=$E2E_STU1_ID problem=$E2E_PROBLEM_CODE)"

echo "=== 5. Run real Playwright multi-user E2E verification through Nginx ==="
if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi

(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${NGINX_PORT}" \
  E2E_LIVE_STU1_ID="$E2E_STU1_ID" \
  E2E_LIVE_PROBLEM_CODE="$E2E_PROBLEM_CODE" \
  npx playwright test s8-teaching-board.spec.ts s8-whiteboard.spec.ts
)
pass "Teaching board and whiteboard Playwright suites passed through Nginx"

echo "=== 6. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S8.2 TEACHING BOARD, FOCUS DRAWER, TAKEOVER, CUSTOM RUN & STUDENT LIVE SURFACE CHECKS PASSED"
