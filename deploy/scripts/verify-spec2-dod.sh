#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="spec2-dod-std-$$"
CMP_PROJECT="spec2-dod-cmp-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:spec2-dod-$$"
API_TEST_IMAGE="algorithm-platform-api-test:spec2-dod-$$"
WEB_IMAGE="algorithm-platform-web:spec2-dod-$$"
SANDBOX_IMAGE="${S1_SANDBOX_IMAGE:-algorithm-platform-judge-sandbox:s0}"
ENGINE_IMAGE="algorithm-platform-judge-engine:spec2-dod-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-spec2dod-XXXXXX)"

cleanup_project() {
  local project="$1"
  local env_file="$2"
  shift 2
  if [[ -f "$env_file" ]]; then
    docker compose -p "$project" --env-file "$env_file" --profile proxy "$@" \
      down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "${STD_PROJECT}-pytest" "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true
  cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml"
  cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml"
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
socks = []
ports = []
for _ in range(count):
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
  local project="$1"
  local c n v
  c="$(docker ps -aq --filter "label=com.docker.compose.project=${project}")"
  n="$(docker network ls -q --filter "label=com.docker.compose.project=${project}")"
  v="$(docker volume ls -q --filter "label=com.docker.compose.project=${project}")"
  if [[ -n "$c" || -n "$n" || -n "$v" ]]; then
    fail "$project left Docker resources behind (containers=$c networks=$n volumes=$v)"
  fi
  pass "$project torn down cleanly with zero leftover Docker artifacts"
}

write_preset_env() {
  local env_file="$1"
  local api_port="$2"
  local web_port="$3"
  local nginx_port="$4"

  ENV_FILE="$env_file" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
    "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

  python3 - "$env_file" "$api_port" "$web_port" "$nginx_port" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" <<'PY'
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
  chmod 600 "$env_file"
}

check_four_tier_isolation() {
  local preset="$1"
  local project="$2"
  local sandbox_cid="$3"
  local engine_cid="$4"
  local mysql_cid="$5"

  local mysql_ip
  mysql_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"${project}_app\").IPAddress}}" "$mysql_cid")"
  [[ -n "$mysql_ip" ]] || fail "$preset: failed to inspect mysql IP on ${project}_app"

  python3 - "$preset" "$project" <<'PY'
import json, subprocess, sys
preset, proj = sys.argv[1:3]
for net_suffix in ("judge-mq", "judge-internal"):
    info = json.loads(subprocess.check_output(["docker", "network", "inspect", f"{proj}_{net_suffix}"]))[0]
    assert info.get("Internal") is True, f"{preset}: {proj}_{net_suffix} must have Internal=true"
print(f"[PASS] {preset}: judge-mq and judge-internal networks confirmed internal: true")
PY

  probe_isolated_container() {
    local label="$1"
    shift
    local out
    out="$("$@" python3 - "$mysql_ip" <<'PY'
import errno, socket, sys

mysql_ip = sys.argv[1]

with open("/proc/net/route", "r", encoding="utf-8") as f:
    rows = [line.strip().split() for line in f if line.strip()][1:]
default_routes = [cols for cols in rows if len(cols) >= 2 and cols[1] == "00000000"]
if default_routes:
    print(f"FAIL: default route present: {default_routes}", file=sys.stderr)
    sys.exit(1)

for target_name, host, port in (
    ("internet 1.1.1.1:443", "1.1.1.1", 443),
    (f"mysql IP {mysql_ip}:3306", mysql_ip, 3306),
):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect((host, port))
        print(f"FAIL: unexpectedly connected to {target_name}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        if isinstance(exc, TimeoutError) or exc.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            print(f"FAIL: {target_name} raised unexpected {type(exc).__name__} errno={exc.errno}: {exc}", file=sys.stderr)
            sys.exit(1)
    finally:
        s.close()

try:
    socket.getaddrinfo("mysql", 3306)
    print("FAIL: DNS unexpectedly resolved mysql hostname", file=sys.stderr)
    sys.exit(1)
except socket.gaierror:
    pass

print(f"[PASS] no default route, 1.1.1.1:443 unreachable, mysql DNS unresolvable, {mysql_ip}:3306 unreachable")
PY
)" || fail "$label isolation check failed"
    [[ "$out" == *"[PASS]"* ]] || fail "$label isolation produced no PASS confirmation: $out"
    pass "$label: ${out#\[PASS\] }"
  }

  probe_isolated_container "$preset judge-sandbox" docker exec -i "$sandbox_cid"
  probe_isolated_container "$preset judge-engine" docker run --rm -i --network "container:$engine_cid" --entrypoint "" "$SANDBOX_IMAGE"
}

check_all_service_health() {
  local preset="$1"
  local project="$2"
  local api_port="$3"
  local web_port="$4"
  local nginx_port="$5"

  python3 - "$preset" "$api_port" "$web_port" "$nginx_port" <<'PY'
import json, sys, urllib.request

preset, api_port, web_port, nginx_port = sys.argv[1:5]
for url, expect_key, expect_val in (
    (f"http://127.0.0.1:{api_port}/healthz", "status", "ok"),
    (f"http://127.0.0.1:{api_port}/readyz", "status", "ready"),
    (f"http://127.0.0.1:{web_port}/healthz", "status", "ok"),
    (f"http://127.0.0.1:{web_port}/api/health", "status", "ok"),
    (f"http://127.0.0.1:{nginx_port}/api/v1/healthz", "status", "ok"),
    (f"http://127.0.0.1:{nginx_port}/api/v1/readyz", "status", "ready"),
):
    with urllib.request.urlopen(url, timeout=5) as resp:
        assert resp.status == 200, f"{preset}: {url} returned {resp.status}"
        body = json.loads(resp.read().decode("utf-8"))
        assert body.get(expect_key) == expect_val, f"{preset}: {url} body={body}"
print(f"[PASS] {preset}: api, web, and nginx /healthz + /readyz + /api/health returned 200")
PY

  local worker_out
  worker_out="$(docker run --rm -i --network "${project}_app" "$API_RUNTIME_IMAGE" python - "$preset" <<'PY'
import json, sys, urllib.request
preset = sys.argv[1]
results = {}
for path, want in (("/healthz", "ok"), ("/readyz", "ready")):
    with urllib.request.urlopen(f"http://api-worker:8001{path}", timeout=5) as r:
        assert r.status == 200, f"{preset}: api-worker {path} returned {r.status}"
        body = json.loads(r.read().decode("utf-8"))
        assert body.get("status") == want, f"{preset}: api-worker {path} body={body}"
        results[path] = body
deps = results["/readyz"].get("dependencies") or {}
dep_summary = {k: v.get("status") for k, v in sorted(deps.items()) if isinstance(v, dict)}
assert dep_summary, f"{preset}: api-worker /readyz returned empty dependencies: {results['/readyz']}"
for req_dep in ("mysql", "redis_cache", "redis_mq"):
    assert dep_summary.get(req_dep) == "ok", f"{preset}: api-worker {req_dep} not ok: {deps}"
assert all(st == "ok" for st in dep_summary.values()), f"{preset}: api-worker unhealthy deps: {deps}"
print(f"[PASS] {preset}: api-worker:8001 /healthz=ok /readyz=ready dependencies={dep_summary}")
PY
)" || fail "$preset: api-worker health probe failed"
  [[ "$worker_out" == *"[PASS]"* ]] || fail "$preset: api-worker health probe produced no PASS confirmation: $worker_out"
  pass "${worker_out#\[PASS\] }"

  local engine_out
  engine_out="$(docker run --rm -i --network "${project}_judge-mq" --entrypoint python3 "$SANDBOX_IMAGE" - "$preset" <<'PY'
import json, sys, urllib.request
preset = sys.argv[1]
results = {}
for path, want in (("/healthz", "ok"), ("/readyz", "ready")):
    with urllib.request.urlopen(f"http://judge-engine:8080{path}", timeout=5) as r:
        assert r.status == 200, f"{preset}: judge-engine {path} returned {r.status}"
        body = json.loads(r.read().decode("utf-8"))
        assert body.get("status") == want, f"{preset}: judge-engine {path} body={body}"
        results[path] = body
deps = results["/readyz"].get("dependencies") or {}
dep_summary = {k: v.get("status") for k, v in sorted(deps.items()) if isinstance(v, dict)}
for req_dep in ("redis_mq", "judge_sandbox", "consumer"):
    assert dep_summary.get(req_dep) == "ok", f"{preset}: judge-engine {req_dep} not ok: {deps}"
assert all(st == "ok" for st in dep_summary.values()), f"{preset}: judge-engine unhealthy deps: {deps}"
print(f"[PASS] {preset}: judge-engine:8080 /healthz=ok /readyz=ready dependencies={dep_summary}")
PY
)" || fail "$preset: judge-engine health probe failed"
  [[ "$engine_out" == *"[PASS]"* ]] || fail "$preset: judge-engine health probe produced no PASS confirmation: $engine_out"
  pass "${engine_out#\[PASS\] }"
}

audit_service_json_logs() {
  local label="$1"
  local container="$2"
  local expected_service="$3"
  local env_file="$4"
  local log_file="$TMP_ROOT/${label}.log"

  docker logs "$container" >"$log_file" 2>&1
  python3 - "$label" "$log_file" "$expected_service" "$env_file" <<'PY'
import datetime as dt, json, pathlib, sys

label, log_path, want_service, env_path = sys.argv[1:5]
raw = pathlib.Path(log_path).read_text(encoding="utf-8")

secret_keys = {
    "MYSQL_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "REDIS_CACHE_PASSWORD",
    "REDIS_MQ_PASSWORD",
    "JUDGE_SANDBOX_AUTH_TOKEN",
    "SESSION_SECRET_SALT",
    "FORTUNE_SECRET_SALT",
    "BOOTSTRAP_SUPER_ADMIN_PASSWORD",
}
for line in pathlib.Path(env_path).read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"{label}: secret {k} leaked in logs"

for sentinel in (
    "S4_SUBMISSION_NEVER_LOG_SOURCE_SENTINEL_9c4e1b7a",
    "S4_CUSTOM_RUN_NEVER_LOG_SOURCE_SENTINEL_7f9a3e2c",
):
    assert sentinel not in raw, f"{label}: source_code sentinel {sentinel} leaked in logs"

lines = [line for line in raw.splitlines() if line.strip()]
assert lines, f"{label}: container produced zero log lines"

valid_levels = {"debug", "info", "warn", "error"}
for idx, line in enumerate(lines, 1):
    try:
        obj = json.loads(line)
    except Exception as exc:
        raise AssertionError(f"{label}: line {idx} is not single-line JSON: {line!r}") from exc
    assert isinstance(obj, dict), f"{label}: line {idx} must be a JSON object"
    assert obj.get("service") == want_service, f"{label}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{label}: line {idx} level={obj.get('level')!r}"
    assert isinstance(obj.get("msg"), str), f"{label}: line {idx} missing msg"
    dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))

print(f"[PASS] {label}: audited {len(lines)} single-line JSON log lines with 0 secret/source_code leaks")
PY
}

echo "========================================================================"
echo "=== 1. Static checks, bash -n, Nginx syntax & judge-engine isolation ==="
echo "========================================================================"
for f in "$REPO_ROOT"/deploy/scripts/*.sh; do
  bash -n "$f"
done
pass "All deploy/scripts/*.sh passed bash -n"

if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io|database/sql|\bmysql\b' \
  "$REPO_ROOT/services/judge-engine/cmd" \
  "$REPO_ROOT/services/judge-engine/internal" \
  "$REPO_ROOT/services/judge-engine/tests" \
  "$REPO_ROOT/services/judge-engine/go.mod" \
  "$REPO_ROOT/services/judge-engine/Dockerfile" \
  "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox"; then
  fail "services/judge-engine contains forbidden coupling to apps/api, apps/web, or MySQL"
fi
pass "services/judge-engine static scan confirmed zero coupling to apps/api, apps/web, or MySQL"

docker run --rm \
  -v "$REPO_ROOT/deploy/nginx/algorithm-platform.conf:/etc/nginx/conf.d/default.conf:ro" \
  nginx:1.26-alpine nginx -t >/dev/null
pass "Canonical deploy/nginx/algorithm-platform.conf passed nginx -t"

echo "========================================================================"
echo "=== 2. Build images & run API unit tests, Web typecheck/tests/build  ==="
echo "========================================================================"
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$WEB_IMAGE" "$REPO_ROOT/apps/web"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
    -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
pass "Built API runtime, API test, Web standalone, and Judge Engine images"

go_proxy_args=()
[[ -n "${HTTP_PROXY:-}" ]] && go_proxy_args+=(-e "HTTP_PROXY=$HTTP_PROXY")
[[ -n "${HTTPS_PROXY:-}" ]] && go_proxy_args+=(-e "HTTPS_PROXY=$HTTPS_PROXY")
[[ -n "${NO_PROXY:-}" ]] && go_proxy_args+=(-e "NO_PROXY=$NO_PROXY")
[[ -n "${http_proxy:-}" ]] && go_proxy_args+=(-e "http_proxy=$http_proxy")
[[ -n "${https_proxy:-}" ]] && go_proxy_args+=(-e "https_proxy=$https_proxy")
[[ -n "${no_proxy:-}" ]] && go_proxy_args+=(-e "no_proxy=$no_proxy")

deps_out="$(docker run --rm --network=host \
  ${go_proxy_args[@]+"${go_proxy_args[@]}"} \
  -v "$REPO_ROOT/services/judge-engine:/src:ro" -w /src \
  --entrypoint bash "$SANDBOX_IMAGE" -c 'go list -deps ./cmd/... ./internal/...')"
if printf '%s\n' "$deps_out" | grep -iE 'apps/api|apps/web|mysql|gorm|database/sql'; then
  fail "go list -deps revealed forbidden coupling in services/judge-engine"
fi
pass "go list -deps confirmed services/judge-engine has zero Go dependencies on platform or MySQL"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
[[ "$heads_out" == *"20261203_0008"* ]] || fail "expected locked Phase 1A head 20261203_0008, got: $heads_out"
pass "API unit tests passed and Alembic reports locked Phase 1A head ($heads_out)"

if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(
  cd "$REPO_ROOT/apps/web"
  NEXT_TELEMETRY_DISABLED=1 npx next typegen
  npm run typecheck
  npm test
  NEXT_TELEMETRY_DISABLED=1 npm run build
  test -f .next/standalone/server.js
)
if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi
(cd "$REPO_ROOT/tests/e2e" && npm run typecheck)
pass "Web typecheck, unit tests, standalone build, and E2E typecheck passed"

cat >"$TMP_ROOT/compose.override.yml" <<EOF
services:
  judge-sandbox:
    image: ${SANDBOX_IMAGE}
  judge-engine:
    image: ${ENGINE_IMAGE}
EOF

echo "========================================================================"
echo "=== 3. STANDARD PRESET (8C/16G) Full Phase 1A Core MVP DoD Gate      ==="
echo "========================================================================"
read -r STD_API_PORT STD_WEB_PORT STD_NGINX_PORT <<<"$(pick_free_ports 3)"
write_preset_env "$TMP_ROOT/std.env" "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  up -d --no-build mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx; do
  cid="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy \
    -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "Standard preset: all 9 containers booted healthy"

std_mysql="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q mysql)"
std_sandbox="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-sandbox)"
std_engine="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-engine)"
std_api="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q api)"
std_worker="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q api-worker)"
std_web="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q web)"

echo "--- 3a. Alembic upgrade from prior revision (20261203_0007 -> head) and from empty MySQL 8 DB ---"
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api alembic upgrade 20261203_0007
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api alembic upgrade head

docker exec "$std_mysql" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "CREATE DATABASE alembic_empty_check CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci; GRANT ALL ON alembic_empty_check.* TO '\''${MYSQL_USER}'\''@'\''%'\'';"'
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps -e MYSQL_DATABASE=alembic_empty_check api alembic upgrade head
empty_tbl_cnt="$(docker exec "$std_mysql" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -N -s -uroot -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = '\''alembic_empty_check'\'' AND table_name <> '\''alembic_version'\'';"' | tr -d '[:space:]')"
[[ "$empty_tbl_cnt" -eq 20 ]] || fail "empty DB upgrade expected 20 locked Phase 1A tables, got $empty_tbl_cnt"
empty_trig_cnt="$(docker exec "$std_mysql" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -N -s -uroot -e "SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = '\''alembic_empty_check'\'';"' | tr -d '[:space:]')"
[[ "$empty_trig_cnt" -eq 0 ]] || fail "empty DB upgrade expected 0 SQL triggers, got $empty_trig_cnt"
docker exec "$std_mysql" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "DROP DATABASE alembic_empty_check;"'

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Standard preset: Alembic (20261203_0007 -> head & empty -> head, 20 tables, 0 triggers) and double idempotent seed succeeded"

echo "--- 3b. Verify health/readiness endpoints & 4-tier network isolation ---"
check_all_service_health "standard" "$STD_PROJECT" "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT"
check_four_tier_isolation "standard" "$STD_PROJECT" "$std_sandbox" "$std_engine" "$std_mysql"

echo "--- 3c. Run full real-container pytest integration suite (all Phase 1A slices + DoD 404 matrix) ---"
docker create --name "${STD_PROJECT}-pytest" \
  --env-file "$TMP_ROOT/std.env" \
  --network "${STD_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_WEB_URL=http://web:3000 \
  -e INTEGRATION_NGINX_URL=http://nginx:80 \
  -e EXPECTED_MYSQL_MAX_CONNECTIONS=150 \
  -e EXPECTED_MYSQL_BUFFER_POOL_BYTES=2147483648 \
  -e EXPECTED_REDIS_CACHE_MAXMEMORY=512000000 \
  -v "${STD_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${STD_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${STD_PROJECT}_judge_staging_data:/data/staging:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration tests/integration >/dev/null
docker network connect "${STD_PROJECT}_edge" "${STD_PROJECT}-pytest"
docker network connect "${STD_PROJECT}_judge-mq" "${STD_PROJECT}-pytest"
if ! docker start -a "${STD_PROJECT}-pytest"; then
  docker rm -f "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Standard preset real-container pytest integration suite failed"
fi
docker rm -f "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Standard preset: full real-container pytest integration suite (all slices + 404 matrix + profile analytics) passed"

echo "--- 3d. Run full Playwright Phase 1A Critical-Path Regression behind Nginx ---"
BOOTSTRAP_ADMIN_USER="$(grep '^BOOTSTRAP_SUPER_ADMIN_USERNAME=' "$TMP_ROOT/std.env" | cut -d= -f2-)"
BOOTSTRAP_ADMIN_PASS="$(grep '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$TMP_ROOT/std.env" | cut -d= -f2-)"
(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${STD_NGINX_PORT}" \
  E2E_SUPER_ADMIN_USERNAME="$BOOTSTRAP_ADMIN_USER" \
  E2E_SUPER_ADMIN_PASSWORD="$BOOTSTRAP_ADMIN_PASS" \
  npx playwright test phase1a-dod-regression.spec.ts
)
pass "Standard preset: full Playwright Phase 1A critical-path regression passed behind Nginx"

echo "--- 3e. Audit Standard api, api-worker, and web JSON logs ---"
audit_service_json_logs "standard-api" "$std_api" "api" "$TMP_ROOT/std.env"
audit_service_json_logs "standard-api-worker" "$std_worker" "api-worker" "$TMP_ROOT/std.env"
audit_service_json_logs "standard-web" "$std_web" "web" "$TMP_ROOT/std.env"

cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml"
assert_zero_leftovers "$STD_PROJECT"

echo "========================================================================"
echo "=== 4. COMPACT PRESET (4C/8G) Full-Stack Health, Isolation & Smoke   ==="
echo "========================================================================"
read -r CMP_API_PORT CMP_WEB_PORT CMP_NGINX_PORT <<<"$(pick_free_ports 3)"
write_preset_env "$TMP_ROOT/cmp.env" "$CMP_API_PORT" "$CMP_WEB_PORT" "$CMP_NGINX_PORT"

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" \
  up -d --no-build mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx; do
  cid="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" --profile proxy \
    -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "Compact preset: all 9 containers booted healthy"

cmp_mysql="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q mysql)"
cmp_rcache="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q redis-cache)"
cmp_rmq="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q redis-mq)"
cmp_sandbox="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-sandbox)"
cmp_engine="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-engine)"
cmp_api="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q api)"
cmp_worker="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q api-worker)"
cmp_web="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" ps -q web)"

python3 - "$cmp_mysql" "$cmp_rcache" "$cmp_rmq" "$cmp_sandbox" "$cmp_engine" "$cmp_api" "$cmp_worker" "$cmp_web" <<'PY'
import json, subprocess, sys

ids = dict(zip(
    ("mysql", "redis-cache", "redis-mq", "judge-sandbox", "judge-engine", "api", "api-worker", "web"),
    sys.argv[1:9],
))
expected = {
    "mysql": (1_000_000_000, 1536 * 1024 * 1024),
    "redis-cache": (250_000_000, 384 * 1024 * 1024),
    "redis-mq": (250_000_000, 256 * 1024 * 1024),
    "judge-sandbox": (2_000_000_000, 2252 * 1024 * 1024),
    "judge-engine": (250_000_000, 192 * 1024 * 1024),
    "api": (1_000_000_000, 1024 * 1024 * 1024),
    "api-worker": (500_000_000, 512 * 1024 * 1024),
    "web": (500_000_000, 512 * 1024 * 1024),
}
for name, (cpus, mem) in expected.items():
    info = json.loads(subprocess.check_output(["docker", "inspect", ids[name]]))[0]
    hc = info["HostConfig"]
    assert hc["NanoCpus"] == cpus, f"compact/{name}: NanoCpus={hc['NanoCpus']} want {cpus}"
    assert hc["Memory"] == mem, f"compact/{name}: Memory={hc['Memory']} want {mem}"
    if name == "judge-sandbox":
        assert hc["ShmSize"] == 512 * 1024 * 1024, hc["ShmSize"]
        assert "-parallelism=2" in info["Config"]["Cmd"], info["Config"]["Cmd"]
    if name == "judge-engine":
        assert "JUDGE_SLOTS=2" in info["Config"]["Env"], info["Config"]["Env"]
    if name == "api":
        assert "UVICORN_WORKERS=2" in info["Config"]["Env"], info["Config"]["Env"]
print("[PASS] Compact preset: live container CPU/memory/shm/worker/slot budgets verified")
PY

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api alembic upgrade head
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Compact preset: Alembic upgrade head and double idempotent seed succeeded"

check_all_service_health "compact" "$CMP_PROJECT" "$CMP_API_PORT" "$CMP_WEB_PORT" "$CMP_NGINX_PORT"
check_four_tier_isolation "compact" "$CMP_PROJECT" "$cmp_sandbox" "$cmp_engine" "$cmp_mysql"

echo "--- 4a. Compact runtime verification + live Custom Run, Submission AC, and Profile Analytics smoke ---"
docker create --name "${CMP_PROJECT}-smoke" \
  --env-file "$TMP_ROOT/cmp.env" \
  --network "${CMP_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_WEB_URL=http://web:3000 \
  -e INTEGRATION_NGINX_URL=http://nginx:80 \
  -e EXPECTED_MYSQL_MAX_CONNECTIONS=80 \
  -e EXPECTED_MYSQL_BUFFER_POOL_BYTES=805306368 \
  -e EXPECTED_REDIS_CACHE_MAXMEMORY=256000000 \
  -v "${CMP_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${CMP_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${CMP_PROJECT}_judge_staging_data:/data/staging:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration \
  tests/integration/test_s0_runtime.py \
  tests/integration/test_s4_profiles.py -k "test_mysql_server_variables_and_alembic_baseline or test_redis_cache_and_mq_auth_and_persistence_policies or test_api_worker_and_web_health_and_readiness_endpoints or test_profile_redis_cache_invalidation_attendance_custom_run_and_ac_submission" >/dev/null
docker network connect "${CMP_PROJECT}_edge" "${CMP_PROJECT}-smoke"
docker network connect "${CMP_PROJECT}_judge-mq" "${CMP_PROJECT}-smoke"
if ! docker start -a "${CMP_PROJECT}-smoke"; then
  docker rm -f "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true
  fail "Compact preset runtime + Custom Run / Submission AC / Profile smoke failed"
fi
docker rm -f "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true
pass "Compact preset: live Custom Run, Submission AC, Profile Analytics, and compact DB/Redis budgets verified"

audit_service_json_logs "compact-api" "$cmp_api" "api" "$TMP_ROOT/cmp.env"
audit_service_json_logs "compact-api-worker" "$cmp_worker" "api-worker" "$TMP_ROOT/cmp.env"
audit_service_json_logs "compact-web" "$cmp_web" "web" "$TMP_ROOT/cmp.env"

cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/compose.override.yml"
assert_zero_leftovers "$CMP_PROJECT"

echo ""
echo "========================================================================"
echo "=== ALL SPEC 2 (PHASE 1A CORE MVP) DOD GATE CHECKS PASSED (STD + CMP)==="
echo "========================================================================"
