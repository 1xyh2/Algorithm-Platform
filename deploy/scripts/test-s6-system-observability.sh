#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec3-s6-t66-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s6-t66-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s6-t66-$$"
WEB_IMAGE="algorithm-platform-web:s6-t66-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s6-t66-$$"
WEBHOOK_SECRET_CANARY="CANARY_WEBHOOK_SECRET_TOKEN_778899"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s6t66-XXXXXX)"
ENV_FILE="$TMP_ROOT/s6t66.env"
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
  docker rm -f "${COMPOSE_PROJECT}-pytest" "${COMPOSE_PROJECT}-mock-webhook" >/dev/null 2>&1 || true
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$API_TEST_IMAGE" "$WEB_IMAGE" "$ENGINE_IMAGE" >/dev/null 2>&1 || true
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
preferred = [18380, 18381, 18382]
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

echo "=== 0. Verify hard boundaries (zero diff in judge-engine, crawlers, alembic migrations) ==="
if git -C "$REPO_ROOT" rev-parse --verify origin/feat/s6-audit-org-lifecycle-quotas-exports >/dev/null 2>&1; then
  for forbidden_path in services/judge-engine/ tools/crawlers/ apps/api/alembic/versions/; do
    diff_out="$(git -C "$REPO_ROOT" diff origin/feat/s6-audit-org-lifecycle-quotas-exports -- "$forbidden_path")"
    [[ -z "$diff_out" ]] || fail "$forbidden_path has unexpected diff!"
  done
fi
for forbidden_path in services/judge-engine/ tools/crawlers/ apps/api/alembic/versions/; do
  untracked="$(git -C "$REPO_ROOT" status --porcelain -- "$forbidden_path")"
  [[ -z "$untracked" ]] || fail "$forbidden_path has modified/untracked files: $untracked"
done
pass "Hard boundaries verified: zero changes in services/judge-engine/, tools/crawlers/, and alembic/versions/"

echo "=== 1. Validate Nginx config, default/compact Compose invariants, and --profile observability ==="
docker run --rm \
  -v "$REPO_ROOT/deploy/nginx/algorithm-platform.conf:/etc/nginx/conf.d/default.conf:ro" \
  nginx:1.26-alpine nginx -t >/dev/null
grep -q 'location = /metrics' "$REPO_ROOT/deploy/nginx/algorithm-platform.conf" || fail "Nginx missing location = /metrics block"

STATIC_ENV="$TMP_ROOT/static.env"
ENV_FILE="$STATIC_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

default_services="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" config --services | sort)"
compact_services="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --services | sort)"
obs_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile observability -f "$REPO_ROOT/docker-compose.yml" config --format json)"
std_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" config --format json)"

python3 - "$default_services" "$compact_services" "$std_cfg_json" "$obs_cfg_json" "$REPO_ROOT" <<'PY'
import json, pathlib, sys

default_svcs = set(sys.argv[1].splitlines())
compact_svcs = set(sys.argv[2].splitlines())
std_cfg = json.loads(sys.argv[3])
obs_cfg = json.loads(sys.argv[4])
repo_root = pathlib.Path(sys.argv[5])

expected_default = {"api", "api-worker", "backup", "judge-engine", "judge-sandbox", "mysql", "redis-cache", "redis-mq", "web"}
expected_obs = {"victoriametrics", "grafana", "mysqld-exporter", "redis-cache-exporter", "redis-mq-exporter"}

assert default_svcs == expected_default, f"unexpected default services: {default_svcs}"
assert compact_svcs == expected_default, f"unexpected compact services: {compact_svcs}"
assert expected_obs.isdisjoint(default_svcs), "observability services leaked into default Compose"
assert (expected_default | expected_obs) == set(obs_cfg["services"].keys()), set(obs_cfg["services"].keys())
assert set(std_cfg["networks"].keys()) == {"edge", "app", "judge-mq", "judge-internal"}
assert std_cfg["networks"]["judge-mq"].get("internal") is True
assert std_cfg["networks"]["judge-internal"].get("internal") is True

for svc_name in ("api", "api-worker"):
    vols = {v["target"]: v for v in std_cfg["services"][svc_name]["volumes"]}
    assert "/backups" in vols, f"{svc_name} missing /backups mount"
    assert vols["/backups"]["source"] == "backups_data", vols["/backups"]
    assert vols["/backups"].get("read_only") is True, vols["/backups"]

dashboard = json.loads((repo_root / "deploy/observability/grafana/dashboards/platform-overview.json").read_text(encoding="utf-8"))
assert dashboard.get("uid") == "algorithm-platform-overview"
assert len(dashboard.get("panels", [])) >= 5
prom_yml = (repo_root / "deploy/observability/prometheus.yml").read_text(encoding="utf-8")
for target in ("api:8000", "api-worker:8001", "judge-engine:8080", "mysqld-exporter:9104", "redis-cache-exporter:9121", "redis-mq-exporter:9121"):
    assert target in prom_yml, f"prometheus.yml missing scrape target {target}"
print("[PASS] Default, compact, and --profile observability Compose configs and provisioning files verified")
PY

echo "=== 2. Build API, Web, and Judge Engine images & run unit tests ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$WEB_IMAGE" "$REPO_ROOT/apps/web"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(cd "$REPO_ROOT/apps/web" && npm run typecheck && npm test && npm run build)
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
[[ "$heads_out" == *"20261204_0011"* ]] || fail "expected Alembic head 20261204_0011, got: $heads_out"
pass "Unit tests, web typecheck/build, and Alembic head (20261204_0011) verified"

echo "=== 3. Boot isolated Compose stack + mock Webhook receiver ==="
read -r NGINX_PORT API_PORT WEB_PORT <<<"$(pick_free_ports 3)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$WEB_PORT" "$NGINX_PORT" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" "$WEBHOOK_SECRET_CANARY" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "API_HOST_PORT": sys.argv[2],
    "WEB_HOST_PORT": sys.argv[3],
    "NGINX_LISTEN_ADDR": "127.0.0.1",
    "NGINX_HTTP_PORT": sys.argv[4],
    "API_IMAGE": sys.argv[5],
    "WEB_IMAGE": sys.argv[6],
    "COOKIE_SECURE": "false",
    "BACKUP_ALERT_ENABLED": "true",
    "BACKUP_MAX_AGE_HOURS": "26",
    "ALERT_WEBHOOK_URL": f"http://mock-webhook:9099/hook/{sys.argv[7]}",
    "ALERT_WEBHOOK_FORMAT": "json",
    "ALERT_EVAL_INTERVAL_SECONDS": "3",
    "ALERT_COOLDOWN_SECONDS": "900",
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
EOF

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 120
done

docker run -d \
  --name "${COMPOSE_PROJECT}-mock-webhook" \
  --network "${COMPOSE_PROJECT}_app" \
  --network-alias mock-webhook \
  "$API_TEST_IMAGE" python tests/integration/mock_webhook_server.py >/dev/null

docker run --rm --network "${COMPOSE_PROJECT}_app" "$API_RUNTIME_IMAGE" python -c '
import time, urllib.request
for _ in range(30):
    try:
        with urllib.request.urlopen("http://mock-webhook:9099/healthz", timeout=2) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(0.3)
else:
    raise SystemExit("mock-webhook failed to start")
'
pass "All 9 real containers + mock-webhook receiver booted healthy (NGINX=$NGINX_PORT)"

api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"
worker_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-worker)"

echo "=== 4. Verify /backups:ro mount, run Alembic upgrade head & seed ==="
for cid in "$api_cid" "$worker_cid"; do
  ro_val="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/backups"}}{{.RW}}{{end}}{{end}}' "$cid")"
  [[ "$ro_val" == "false" ]] || fail "Expected /backups RW=false on $cid, got '$ro_val'"
  if docker exec "$cid" sh -c 'touch /backups/.should_fail 2>/dev/null'; then
    fail "/backups was unexpectedly writable inside $cid"
  fi
done
pass "Verified /backups mounted :ro on api and api-worker"

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api alembic upgrade head
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models.org_user import Organization, User
from app.modules.auth.passwords import hash_password

eng = create_db_engine(Settings())
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 24, f"expected 24 tables, got {len(tables)}"
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261204_0011"
    assert conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one() == 0

sf = create_session_factory(eng)
with sf() as db:
    org = Organization(name="E2E Ops Org", slug="e2e-ops-org", status="active")
    db.add(org)
    db.flush()
    db.add(
        User(
            org_id=org.id,
            username="e2e_ops_student",
            display_name="E2E Ops Student",
            role="student",
            status="active",
            password_hash=hash_password("E2eInitPass#2026"),
            must_change_password=False,
        )
    )
    db.commit()
PY
pass "Verified exact 24 tables, 0 triggers, head 20261204_0011, and seeded E2E student"

echo "=== 5. Run real-container pytest integration suite ==="
docker create --name "${COMPOSE_PROJECT}-pytest" \
  --env-file "$ENV_FILE" \
  --network "${COMPOSE_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_NGINX_URL=http://nginx:80 \
  -e MOCK_WEBHOOK_ADMIN_URL=http://mock-webhook:9099 \
  -e WEBHOOK_SECRET_CANARY="$WEBHOOK_SECRET_CANARY" \
  -v "${COMPOSE_PROJECT}_backups_data:/backups:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration tests/integration/test_s6_system_observability.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite passed"

echo "=== 6. Run Playwright E2E suite behind Nginx ==="
SUPER_ADMIN_PASSWORD="$(grep -E '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi
(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${NGINX_PORT}" \
  E2E_SUPER_ADMIN_USERNAME="admin" \
  E2E_SUPER_ADMIN_PASSWORD="$SUPER_ADMIN_PASSWORD" \
  E2E_STUDENT_USERNAME="e2e_ops_student" \
  E2E_DEFAULT_PASSWORD="E2eInitPass#2026" \
  WEBHOOK_SECRET_CANARY="$WEBHOOK_SECRET_CANARY" \
  npx playwright test s6-system-observability.spec.ts --reporter=list
)
pass "Playwright E2E suite passed behind Nginx"

echo "=== 7. Audit API and Worker JSON logs for zero ALERT_WEBHOOK_URL leaks ==="
for pair in "api:$api_cid:api" "api-worker:$worker_cid:api-worker"; do
  IFS=: read -r label cid expected_svc <<<"$pair"
  log_file="$TMP_ROOT/${label}.log"
  docker logs "$cid" >"$log_file" 2>&1
  python3 - "$label" "$log_file" "$expected_svc" "$ENV_FILE" "$WEBHOOK_SECRET_CANARY" <<'PY'
import datetime as dt, json, pathlib, sys

label, log_path, want_service, env_path, canary = sys.argv[1:6]
raw = pathlib.Path(log_path).read_text(encoding="utf-8")
assert canary not in raw, f"{label}: webhook secret canary leaked in logs!"

secret_keys = {
    "MYSQL_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "REDIS_CACHE_PASSWORD",
    "REDIS_MQ_PASSWORD",
    "JUDGE_SANDBOX_AUTH_TOKEN",
    "SESSION_SECRET_SALT",
    "FORTUNE_SECRET_SALT",
    "ALERT_WEBHOOK_URL",
}
for line in pathlib.Path(env_path).read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"{label}: secret {k} leaked in container logs"

lines = [line for line in raw.splitlines() if line.strip()]
assert lines, f"{label}: produced zero log lines"
valid_levels = {"debug", "info", "warn", "error"}
for idx, line in enumerate(lines, 1):
    obj = json.loads(line)
    assert obj.get("service") == want_service, f"{label}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{label}: line {idx} invalid level={obj.get('level')!r}"
    assert isinstance(obj.get("msg"), str), f"{label}: line {idx} missing msg"
    dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))
print(f"[PASS] {label}: audited {len(lines)} JSON log lines with zero secret or ALERT_WEBHOOK_URL leaks")
PY
done

echo "=== 8. Tear down isolated stack and verify zero Docker leftovers ==="
docker rm -f "${COMPOSE_PROJECT}-mock-webhook" >/dev/null 2>&1 || true
cleanup_stack
assert_zero_leftovers
pass "Ticket #66 end-to-end verification completed cleanly"
