#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec5-s8-t93-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s8-t93-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s8-t93-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s8-t93-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
ENV_FILE="$TMP_ROOT/s8t93.env"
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
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$API_TEST_IMAGE" "$ENGINE_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT"
  exit "$rc"
}
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

pick_free_ports() {
  python3 - "$1" <<'PY'
import socket, sys
count = int(sys.argv[1])
preferred = [18580, 18581, 18582]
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

echo "=== 0. Verify static hard boundaries ==="
for boundary in services/judge-engine tools/crawlers deploy/nginx deploy/observability; do
  if git -C "$REPO_ROOT" rev-parse --verify origin/main >/dev/null 2>&1; then
    bdiff="$(git -C "$REPO_ROOT" diff origin/main -- "$boundary/")"
    [[ -z "$bdiff" ]] || fail "$boundary/ has unexpected diff!"
  fi
  buntracked="$(git -C "$REPO_ROOT" status --porcelain -- "$boundary/")"
  [[ -z "$buntracked" ]] || fail "$boundary/ has modified/untracked files: $buntracked"
done
if grep -qiE "alter_table.*submissions|add_column.*submissions|drop_column.*submissions" "$REPO_ROOT/apps/api/alembic/versions/20261206_0015_s8_live_classroom.py"; then
  fail "20261206_0015_s8_live_classroom.py must not modify submissions table"
fi
pass "Hard boundaries verified: zero changes in judge-engine, crawlers, nginx, observability, and zero submissions ALTER"

echo "=== 1. Build API (runtime + test) and Judge Engine images and run unit tests ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
pass "Built API runtime, API test, and Judge Engine images"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
[[ "$heads_out" == *"20261206_0015"* ]] || fail "expected Alembic head 20261206_0015, got: $heads_out"
pass "API unit tests passed; single Alembic head ($heads_out)"

docker compose -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" --env-file "$REPO_ROOT/.env.example" config --quiet
if docker run --rm \
  -e MYSQL_PASSWORD=testpw \
  -e REDIS_CACHE_PASSWORD=cachepw \
  -e REDIS_MQ_PASSWORD=mqpw \
  -e SESSION_SECRET_SALT=sessionsalt1234567890 \
  -e FORTUNE_SECRET_SALT=fortunesalt1234567890 \
  -e REDIS_REALTIME_URL="redis://:mqpw@redis-mq:6379/0" \
  "$API_RUNTIME_IMAGE" python -c "from app.core.config import Settings; Settings()" >/dev/null 2>&1; then
  fail "API failed to reject REDIS_REALTIME_URL pointing at redis-mq"
fi
pass "Compose compact preset valid and REDIS_REALTIME_URL fail-fast against redis-mq verified"

echo "=== 2. Generate ephemeral .env and boot real Compose stack (with api + api-2 + mock-webhook) ==="
read -r NGINX_PORT API_PORT WEB_PORT <<<"$(pick_free_ports 3)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$WEB_PORT" "$NGINX_PORT" "$API_RUNTIME_IMAGE" <<'PY'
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
    "COOKIE_SECURE": "false",
    "UVICORN_WORKERS": "2",
    "ALERT_WEBHOOK_URL": "http://mock-webhook:9099/alerts",
    "ALERT_EVAL_INTERVAL_SECONDS": "2",
    "ALERT_COOLDOWN_SECONDS": "60",
    "ALERT_WS_4408_DELTA_THRESHOLD": "5",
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
  api:
    environment:
      APP_BASE_URL: \${APP_BASE_URL:-}
      LIVE_SESSION_STUDENT_GRACE_SECONDS: "2"
      LIVE_SESSION_WS_PING_INTERVAL_SECONDS: "2"
      LIVE_SESSION_WS_SEND_TIMEOUT_SECONDS: "1.5"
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
      LIVE_SESSION_STUDENT_GRACE_SECONDS: "2"
      LIVE_SESSION_WS_PING_INTERVAL_SECONDS: "2"
      LIVE_SESSION_WS_SEND_TIMEOUT_SECONDS: "1.5"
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
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()"
      interval: 5s
      timeout: 3s
      retries: 10
      start_period: 5s
  api-worker:
    environment:
      LIVE_SESSION_WATCHDOG_INTERVAL_SECONDS: "2"
      WHITEBOARD_SNAPSHOT_GC_INTERVAL_SECONDS: "2"
  mock-webhook:
    image: ${API_TEST_IMAGE}
    command: ["python", "tests/integration/mock_webhook_server.py"]
    networks:
      - app
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9099/healthz', timeout=2).read()"
      interval: 3s
      timeout: 2s
      retries: 10
  nginx:
    depends_on:
      api:
        condition: service_healthy
    entrypoint:
      - /bin/sh
      - -ec
      - |
        awk '
          /^upstream algorithm_platform_(api|web) \{/ { skip = 1; next }
          skip && /^\}/ { skip = 0; next }
          skip { next }
          { print }
          /server_name _;/ {
            print ""
            print "    resolver 127.0.0.11 valid=5s ipv6=off;"
            print "    resolver_timeout 5s;"
            print "    set \$\$api_upstream http://api:8000;"
            print "    set \$\$web_upstream http://api:8000;"
          }
        ' /etc/nginx/algorithm-platform.conf \
          | sed -e 's|proxy_pass http://algorithm_platform_api;|proxy_pass \$\$api_upstream;|g' \
                -e 's|proxy_pass http://algorithm_platform_web;|proxy_pass \$\$web_upstream;|g' \
          > /etc/nginx/conf.d/default.conf
        exec nginx -g 'daemon off;'
  judge-sandbox:
    image: ${SANDBOX_IMAGE}
  judge-engine:
    image: ${ENGINE_IMAGE}
EOF

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine mock-webhook api api-2 api-worker

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine mock-webhook api api-2 api-worker; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 120
done

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build --no-deps nginx
nginx_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q nginx)"
wait_healthy "$nginx_cid" 120
pass "All 10 real containers booted healthy (NGINX=$NGINX_PORT API=$API_PORT)"

mysql_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q mysql)"
api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"
api2_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-2)"
worker_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-worker)"

echo "=== 3. Verify Alembic upgrade from 20261205_0014 AND empty DB (36 tables, 0 triggers, 0 submissions ALTER) ==="
docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "
    CREATE DATABASE alembic_prior_0014 CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
    GRANT ALL PRIVILEGES ON alembic_prior_0014.* TO '\''${MYSQL_USER}'\''@'\''%'\'';
    FLUSH PRIVILEGES;
  "
'

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps -e MYSQL_DATABASE=alembic_prior_0014 api \
  sh -ec '
    alembic upgrade 20261205_0014
    python - <<'"'"'PY'"'"'
from sqlalchemy import text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
with eng.connect() as conn:
    ddl_before = conn.execute(text("SHOW CREATE TABLE submissions")).one()[1]
with open("/tmp/submissions_ddl_before.txt", "w", encoding="utf-8") as fh:
    fh.write(ddl_before)
eng.dispose()
PY
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 36, f"expected 36 tables, got {len(tables)}: {sorted(tables)}"
assert {"live_sessions", "live_whiteboard_snapshots"}.issubset(tables)
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261206_0015"
    triggers = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert triggers == 0, f"expected 0 SQL triggers, got {triggers}"
    scene_type = conn.execute(
        text(
            "SELECT DATA_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '\''live_whiteboard_snapshots'\'' AND COLUMN_NAME = '\''scene_json'\''"
        )
    ).scalar_one()
    assert str(scene_type).lower() == "longtext", f"expected longtext, got {scene_type}"
    ddl_after = conn.execute(text("SHOW CREATE TABLE submissions")).one()[1]
with open("/tmp/submissions_ddl_before.txt", encoding="utf-8") as fh:
    ddl_before = fh.read()
assert ddl_after == ddl_before, "submissions table DDL changed during 20261206_0015 upgrade!"
eng.dispose()
PY
    alembic downgrade 20261205_0014
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 34, f"expected 34 tables after downgrade to 0014, got {len(tables)}: {sorted(tables)}"
assert "live_sessions" not in tables and "live_whiteboard_snapshots" not in tables
media_cols = {c["name"] for c in insp.get_columns("media_assets")}
assert "attached_target_type" not in media_cols and "attached_target_id" not in media_cols
att_fks = {fk["name"] for fk in insp.get_foreign_keys("attendance_sessions")}
assert "fk_attendance_sessions_live_session_id_live_sessions" not in att_fks
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261205_0014"
eng.dispose()
PY
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 36, f"expected 36 tables after re-upgrade to head, got {len(tables)}"
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261206_0015"
    scene_type = conn.execute(
        text(
            "SELECT DATA_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '\''live_whiteboard_snapshots'\'' AND COLUMN_NAME = '\''scene_json'\''"
        )
    ).scalar_one()
    assert str(scene_type).lower() == "longtext", f"expected longtext after re-upgrade, got {scene_type}"
eng.dispose()
PY
  '

docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "DROP DATABASE alembic_prior_0014;"
'
pass "Alembic 0014 -> 0015 -> downgrade 0014 -> re-upgrade 0015 verified (36 tables, LONGTEXT, 0 triggers, submissions untouched)"

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api sh -ec '
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables) == 36, f"expected 36 tables on empty DB upgrade, got {len(tables)}"
with eng.connect() as conn:
    triggers = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert triggers == 0
eng.dispose()
PY
  '
pass "Alembic upgraded cleanly from empty MySQL 8 database to 20261206_0015 (36 tables, 0 triggers)"

echo "=== 4. Run idempotent python -m app.cli seed twice ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Double seed verified idempotent"

echo "=== 5. Run real-container pytest integration suite (S8.1 Live Sessions Backend) ==="
docker create --name "${COMPOSE_PROJECT}-pytest" \
  --env-file "$ENV_FILE" \
  --network "${COMPOSE_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_API2_URL=http://api-2:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_NGINX_URL=http://nginx:80 \
  -e INTEGRATION_NGINX_PUBLIC_PORT="${NGINX_PORT}" \
  -e MOCK_WEBHOOK_ADMIN_URL=http://mock-webhook:9099 \
  -v "${COMPOSE_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${COMPOSE_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${COMPOSE_PROJECT}_judge_staging_data:/data/staging:rw" \
  -v "${COMPOSE_PROJECT}_platform_exports_data:/data/exports:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration \
  tests/integration/test_s8_live_sessions.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker logs "$api_cid" >&2 || true
  docker logs "$api2_cid" >&2 || true
  docker logs "$worker_cid" >&2 || true
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite passed"

echo "=== 6. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S8.1 LIVE SESSION SCHEMA, WS/PUBSUB HUB, BACKPRESSURE, ORG DRAIN & WATCHDOG CHECKS PASSED"
