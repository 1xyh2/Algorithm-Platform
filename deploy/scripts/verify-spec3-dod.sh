#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="spec3-dod-std-$$"
CMP_PROJECT="spec3-dod-cmp-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:spec3-dod-$$"
API_TEST_IMAGE="algorithm-platform-api-test:spec3-dod-$$"
WEB_IMAGE="algorithm-platform-web:spec3-dod-$$"
BACKUP_IMAGE="algorithm-platform-backup:spec3-dod-$$"
CRAWLER_IMAGE="algorithm-platform-crawler:spec3-dod-$$"
SANDBOX_IMAGE="${S1_SANDBOX_IMAGE:-algorithm-platform-judge-sandbox:s0}"
ENGINE_IMAGE="algorithm-platform-judge-engine:spec3-dod-$$"

MOCK_LLM_API_KEY="sk-spec3-dod-llm-canary-do-not-leak-987654321"
WEBHOOK_SECRET_CANARY="CANARY_SPEC3_DOD_WEBHOOK_778899"
BASE_IMMUTABLE_REF="${SPEC3_DOD_BASE_REF:-03d0be42418d5b9fcbeca48bcd90bafc28b80ea8}"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-spec3dod-XXXXXX)"
BEFORE_VOLUMES_FILE="$TMP_ROOT/volumes-before.txt"
docker volume ls -q | sort > "$BEFORE_VOLUMES_FILE"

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
  docker rm -fv \
    "${STD_PROJECT}-pytest" \
    "${STD_PROJECT}-crawler-live" \
    "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true
  cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml"
  cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml"
  docker image rm -f \
    "$API_RUNTIME_IMAGE" \
    "$API_TEST_IMAGE" \
    "$WEB_IMAGE" \
    "$BACKUP_IMAGE" \
    "$CRAWLER_IMAGE" \
    "$ENGINE_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT" "$PW_TMPDIR"
  exit "$rc"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

pick_isolated_ports() {
  local start_port="$1"
  local end_port="$2"
  local count="$3"
  python3 - "$start_port" "$end_port" "$count" <<'PY'
import socket, sys

start_port, end_port, count = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
socks = []
ports = []
for cand in range(start_port, end_port + 1):
    if len(ports) >= count:
        break
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", cand))
        ports.append(str(cand))
        socks.append(s)
    except OSError:
        s.close()
for s in socks:
    s.close()
if len(ports) < count:
    raise SystemExit(f"Could not find {count} free ports in {start_port}..{end_port}")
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
  local enable_mocks="$5"

  ENV_FILE="$env_file" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
    "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

  python3 - "$env_file" "$api_port" "$web_port" "$nginx_port" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" "$BACKUP_IMAGE" "$enable_mocks" "$MOCK_LLM_API_KEY" "$WEBHOOK_SECRET_CANARY" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
enable_mocks = sys.argv[8] == "1"
overrides = {
    "API_HOST_PORT": sys.argv[2],
    "WEB_HOST_PORT": sys.argv[3],
    "NGINX_LISTEN_ADDR": "127.0.0.1",
    "NGINX_HTTP_PORT": sys.argv[4],
    "API_IMAGE": sys.argv[5],
    "WEB_IMAGE": sys.argv[6],
    "BACKUP_IMAGE": sys.argv[7],
    "COOKIE_SECURE": "false",
    "BACKUP_ALERT_ENABLED": "true",
    "BACKUP_MAX_AGE_HOURS": "26",
    "ALERT_EVAL_INTERVAL_SECONDS": "3",
    "ALERT_COOLDOWN_SECONDS": "900",
}
if enable_mocks:
    overrides.update(
        {
            "LLM_BASE_URL": "http://mock-llm:18080/v1",
            "LLM_API_KEY": sys.argv[9],
            "LLM_TESTGEN_MODEL": "mock-deepseek-testgen",
            "LLM_TRANSLATE_MODEL": "mock-deepseek-translate",
            "TESTGEN_MAX_CONCURRENCY": "2",
            "ALERT_WEBHOOK_URL": f"http://mock-webhook:9099/hook/{sys.argv[10]}",
            "ALERT_WEBHOOK_FORMAT": "json",
        }
    )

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

check_all_service_health_and_metrics_block() {
  local preset="$1"
  local project="$2"
  local api_port="$3"
  local web_port="$4"
  local nginx_port="$5"
  local api_cid="$6"
  local worker_cid="$7"
  local backup_cid="$8"

  python3 - "$preset" "$api_port" "$web_port" "$nginx_port" <<'PY'
import json, sys, urllib.error, urllib.request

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

for blocked_path in ("/metrics", "/api/v1/metrics"):
    url = f"http://127.0.0.1:{nginx_port}{blocked_path}"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            raise AssertionError(f"{preset}: public {url} unexpectedly returned {resp.status}")
    except urllib.error.HTTPError as exc:
        assert exc.code in (403, 404), f"{preset}: public {url} returned {exc.code}, want 403/404"

print(f"[PASS] {preset}: api, web, nginx /healthz+/readyz returned 200 and public /metrics blocked (403/404)")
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
for req_dep in ("mysql", "redis_cache", "redis_mq", "worker_loop"):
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

  python3 - "$preset" "$api_cid" "$worker_cid" "$backup_cid" <<'PY'
import json, subprocess, sys
preset, api_cid, worker_cid, backup_cid = sys.argv[1:5]
for label, cid in (("api", api_cid), ("api-worker", worker_cid)):
    info = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
    mounts = {m["Destination"]: m["RW"] for m in info["Mounts"]}
    assert mounts.get("/backups") is False, f"{preset}/{label}: expected /backups RW=False, got {mounts}"

binfo = json.loads(subprocess.check_output(["docker", "inspect", backup_cid]))[0]
assert not binfo["HostConfig"]["PortBindings"], f"{preset}/backup must expose zero host ports"
nets = set(binfo["NetworkSettings"]["Networks"].keys())
assert len(nets) == 1 and next(iter(nets)).endswith("_app"), f"{preset}/backup networks={nets}"
bmounts = {m["Destination"]: m["RW"] for m in binfo["Mounts"]}
assert bmounts == {"/data/testcases": False, "/data/assets": False, "/backups": True}, f"{preset}/backup mounts={bmounts}"
print(f"[PASS] {preset}: backup container isolation and /backups:ro mounts verified")
PY
}

audit_json_log_file() {
  local label="$1"
  local log_file="$2"
  local expected_service="$3"
  local env_file="$4"

  python3 - "$label" "$log_file" "$expected_service" "$env_file" "$MOCK_LLM_API_KEY" "$WEBHOOK_SECRET_CANARY" <<'PY'
import datetime as dt, json, pathlib, re, sys

label, log_path, want_service, env_path, llm_canary, webhook_canary = sys.argv[1:7]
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
    "LLM_API_KEY",
    "RESTIC_PASSWORD",
    "RESTIC_REMOTE_PASSWORD",
    "ALERT_WEBHOOK_URL",
}
for line in pathlib.Path(env_path).read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"{label}: secret {k} leaked in logs"

for sentinel in (
    llm_canary,
    webhook_canary,
    "S4_SUBMISSION_NEVER_LOG_SOURCE_SENTINEL_9c4e1b7a",
    "S4_CUSTOM_RUN_NEVER_LOG_SOURCE_SENTINEL_7f9a3e2c",
):
    assert sentinel not in raw, f"{label}: canary/sentinel {sentinel} leaked in logs"

leaked_tokens = re.findall(r"alg_imp_[A-Za-z0-9_-]{20,}", raw)
assert not leaked_tokens, f"{label}: Import API Token plaintext leaked in logs: {leaked_tokens[:3]}"

lines = [line for line in raw.splitlines() if line.strip()]
assert lines, f"{label}: produced zero log lines"

valid_levels = {"debug", "info", "warn", "error"}
for idx, line in enumerate(lines, 1):
    try:
        obj = json.loads(line)
    except Exception as exc:
        raise AssertionError(f"{label}: line {idx} is not single-line JSON: {line!r}") from exc
    assert isinstance(obj, dict), f"{label}: line {idx} must be a JSON object"
    assert obj.get("service") == want_service, f"{label}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{label}: line {idx} level={obj.get('level')!r}"
    assert isinstance(obj.get("msg"), str) and obj["msg"], f"{label}: line {idx} missing msg"
    dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))

print(f"[PASS] {label}: audited {len(lines)} single-line JSON log lines with 0 secret/token/source leaks")
PY
}

audit_container_json_logs() {
  local label="$1"
  local container="$2"
  local expected_service="$3"
  local env_file="$4"
  local log_file="$TMP_ROOT/${label}.log"

  docker logs "$container" >"$log_file" 2>&1
  audit_json_log_file "$label" "$log_file" "$expected_service" "$env_file"
}

echo "========================================================================"
echo "=== 1. Static Gates, Boundaries, Feature Flags, Nginx & Compose Config ==="
echo "========================================================================"
for f in "$REPO_ROOT"/deploy/scripts/*.sh "$REPO_ROOT/deploy/backup/run-backup.sh"; do
  bash -n "$f"
done
pass "All deploy/scripts/*.sh and deploy/backup/run-backup.sh passed bash -n"

git -C "$REPO_ROOT" rev-parse --verify "${BASE_IMMUTABLE_REF}^{commit}" >/dev/null 2>&1 \
  || fail "Required immutable baseline commit not found: $BASE_IMMUTABLE_REF"
boundary_diff="$(git -C "$REPO_ROOT" diff "$BASE_IMMUTABLE_REF" -- services/judge-engine apps/api/alembic/versions)"
[[ -z "$boundary_diff" ]] || fail "Forbidden diff detected in services/judge-engine or apps/api/alembic/versions:\n$boundary_diff"
boundary_untracked="$(git -C "$REPO_ROOT" status --porcelain -- services/judge-engine apps/api/alembic/versions)"
[[ -z "$boundary_untracked" ]] || fail "Modified/untracked files in services/judge-engine or apps/api/alembic/versions: $boundary_untracked"
pass "Hard boundaries confirmed: zero diff in services/judge-engine/ and apps/api/alembic/versions/"

if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io|database/sql|pymysql|sqlalchemy|\bmysql\b' \
  "$REPO_ROOT/services/judge-engine/cmd" \
  "$REPO_ROOT/services/judge-engine/internal" \
  "$REPO_ROOT/services/judge-engine/tests" \
  "$REPO_ROOT/services/judge-engine/go.mod" \
  "$REPO_ROOT/services/judge-engine/Dockerfile" \
  "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox"; then
  fail "services/judge-engine contains forbidden coupling to apps/api, apps/web, or MySQL"
fi
pass "services/judge-engine static scan confirmed zero coupling to apps/api, apps/web, or MySQL"

python3 - "$REPO_ROOT" <<'PY'
import ast, pathlib, re, sys

root = pathlib.Path(sys.argv[1])

api_src = root / "apps" / "api" / "app"
for py_file in sorted(api_src.rglob("*.py")):
    text = py_file.read_text(encoding="utf-8")
    assert "alg_crawl" not in text and "tools/crawlers" not in text and "tools.crawlers" not in text, (
        f"Forbidden tools/crawlers reference in {py_file}"
    )

crawler_src = root / "tools" / "crawlers" / "src"
for py_file in sorted(crawler_src.rglob("*.py")):
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not (alias.name == "app" or alias.name.startswith("app.") or alias.name.startswith("apps.")), (
                    f"Forbidden apps/api import in {py_file}: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not (node.module == "app" or node.module.startswith("app.") or node.module.startswith("apps.")), (
                f"Forbidden apps/api import in {py_file}: {node.module}"
            )

ff_text = (root / "apps" / "web" / "src" / "lib" / "feature-flags.ts").read_text(encoding="utf-8")
expected_flags = {
    "importApiTokens": "true",
    "aiTestcaseGenerator": "true",
    "aiBilingualTranslation": "true",
    "problemGovernance": "true",
    "orgLifecycleExports": "true",
    "systemAlertingOps": "true",
    "assignmentsAndContests": "false",
    "teachingBoardLive": "false",
    "communityAndTemplates": "false",
}
for key, val in expected_flags.items():
    if not re.search(rf"\b{key}\s*:\s*{val}\b", ff_text):
        raise SystemExit(f"feature-flags.ts mismatch: expected {key}: {val}")

print("[PASS] Verified apps/api <-> tools/crawlers decoupling and exact Phase 1B/2/3 feature flags")
PY

docker run --rm \
  -v "$REPO_ROOT/deploy/nginx/algorithm-platform.conf:/etc/nginx/conf.d/default.conf:ro" \
  nginx:1.26-alpine nginx -t >/dev/null
grep -q 'location = /metrics' "$REPO_ROOT/deploy/nginx/algorithm-platform.conf" \
  || fail "Canonical Nginx config missing location = /metrics block"
pass "Canonical deploy/nginx/algorithm-platform.conf passed nginx -t and blocks /metrics"

STATIC_ENV="$TMP_ROOT/static.env"
ENV_FILE="$STATIC_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
std_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" config --format json)"
cmp_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --format json)"
proxy_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile proxy -f "$REPO_ROOT/docker-compose.yml" config --format json)"
obs_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile observability -f "$REPO_ROOT/docker-compose.yml" config --format json)"

python3 - "$std_cfg_json" "$cmp_cfg_json" "$proxy_cfg_json" "$obs_cfg_json" "$REPO_ROOT" <<'PY'
import json, pathlib, sys

std_cfg, cmp_cfg, proxy_cfg, obs_cfg = (json.loads(a) for a in sys.argv[1:5])
repo_root = pathlib.Path(sys.argv[5])

expected_default = {"api", "api-worker", "backup", "judge-engine", "judge-sandbox", "mysql", "redis-cache", "redis-mq", "web"}
expected_obs = {"victoriametrics", "grafana", "mysqld-exporter", "redis-cache-exporter", "redis-mq-exporter"}

assert set(std_cfg["services"].keys()) == expected_default, set(std_cfg["services"].keys())
assert set(cmp_cfg["services"].keys()) == expected_default, set(cmp_cfg["services"].keys())
assert "nginx" in proxy_cfg["services"]
assert set(obs_cfg["services"].keys()) == (expected_default | expected_obs)
assert set(std_cfg["networks"].keys()) == {"edge", "app", "judge-mq", "judge-internal"}
assert std_cfg["networks"]["judge-mq"].get("internal") is True
assert std_cfg["networks"]["judge-internal"].get("internal") is True
assert str(cmp_cfg["services"]["api-worker"]["environment"].get("TESTGEN_MAX_CONCURRENCY")) == "1", (
    f"compact api-worker TESTGEN_MAX_CONCURRENCY must be 1 even with .env defaults: {cmp_cfg['services']['api-worker']['environment']}"
)

dashboard = json.loads((repo_root / "deploy/observability/grafana/dashboards/platform-overview.json").read_text(encoding="utf-8"))
assert dashboard.get("uid") == "algorithm-platform-overview"
assert len(dashboard.get("panels", [])) >= 5
prom_yml = (repo_root / "deploy/observability/prometheus.yml").read_text(encoding="utf-8")
for target in ("api:8000", "api-worker:8001", "judge-engine:8080", "mysqld-exporter:9104", "redis-cache-exporter:9121", "redis-mq-exporter:9121"):
    assert target in prom_yml, f"prometheus.yml missing scrape target {target}"

print("[PASS] Standard, Compact, --profile proxy, and --profile observability Compose configs verified")
PY

echo "========================================================================"
echo "=== 2. Build Images, Go Deps, API Unit, Crawler Offline & Web Build  ==="
echo "========================================================================"
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$WEB_IMAGE" "$REPO_ROOT/apps/web"
docker_build_with_proxy -t "$BACKUP_IMAGE" "$REPO_ROOT/deploy/backup"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
    -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

cat >"$TMP_ROOT/Dockerfile.crawler" <<'DOCKERFILE'
FROM python:3.12-slim
WORKDIR /opt/crawlers
COPY . /opt/crawlers
RUN pip install --no-cache-dir ".[dev]"
DOCKERFILE
docker_build_with_proxy -f "$TMP_ROOT/Dockerfile.crawler" -t "$CRAWLER_IMAGE" "$REPO_ROOT/tools/crawlers"
pass "Built API runtime, API test, Web standalone, Backup, Judge Engine, and Standalone Crawler images"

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
[[ "$heads_out" == *"20261204_0012"* ]] || fail "expected single Alembic head 20261204_0012, got: $heads_out"
pass "API unit suite passed and Alembic reports single head ($heads_out)"

docker run --rm "$CRAWLER_IMAGE" sh -ec 'alg-crawl --help >/dev/null && pytest -v'
pass "tools/crawlers clean Python 3.12 offline pytest suite passed"

if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(
  cd "$REPO_ROOT/apps/web"
  NEXT_TELEMETRY_DISABLED=1 npx next typegen
  npx tsc --noEmit
  npm test
  NEXT_TELEMETRY_DISABLED=1 npm run build
  test -f .next/standalone/server.js
)
if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi
(cd "$REPO_ROOT/tests/e2e" && npm run typecheck)
pass "Web tsc --noEmit, unit tests, standalone production build, and E2E typecheck passed"

echo "========================================================================"
echo "=== 3. STANDARD PRESET (8C/16G) Full Phase 1B Supply & Gov DoD Gate  ==="
echo "========================================================================"
read -r STD_API_PORT STD_WEB_PORT STD_NGINX_PORT STD_WEBHOOK_PORT <<<"$(pick_isolated_ports 18410 18419 4)"
write_preset_env "$TMP_ROOT/std.env" "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT" "1"

cat >"$TMP_ROOT/std.override.yml" <<EOF
services:
  judge-sandbox:
    image: ${SANDBOX_IMAGE}
  judge-engine:
    image: ${ENGINE_IMAGE}
  mock-llm:
    image: ${API_TEST_IMAGE}
    command: ["python", "tests/integration/mock_llm_server.py"]
    environment:
      MOCK_LLM_HOST: "0.0.0.0"
      MOCK_LLM_PORT: "18080"
      MOCK_LLM_API_KEY: "${MOCK_LLM_API_KEY}"
    networks:
      - app
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18080/healthz', timeout=2).read()"
      interval: 3s
      timeout: 2s
      retries: 10
  mock-webhook:
    image: ${API_TEST_IMAGE}
    command: ["python", "tests/integration/mock_webhook_server.py"]
    ports:
      - "127.0.0.1:${STD_WEBHOOK_PORT}:9099"
    environment:
      MOCK_WEBHOOK_HOST: "0.0.0.0"
      MOCK_WEBHOOK_PORT: "9099"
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
EOF

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine mock-llm mock-webhook api api-worker web nginx backup

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine mock-llm mock-webhook api api-worker web nginx backup; do
  cid="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy \
    -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "Standard preset: all 12 containers booted healthy (API=$STD_API_PORT WEB=$STD_WEB_PORT NGINX=$STD_NGINX_PORT WEBHOOK=$STD_WEBHOOK_PORT)"

std_mysql="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q mysql)"
std_sandbox="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q judge-sandbox)"
std_engine="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q judge-engine)"
std_api="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q api)"
std_worker="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q api-worker)"
std_web="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q web)"
std_backup="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" ps -q backup)"

echo "--- 3a. Dual-path Alembic upgrade (20261203_0008 + Phase 1A data -> head AND empty -> head) & double seed ---"
docker exec "$std_mysql" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "
    CREATE DATABASE alembic_p1a_upgrade CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
    GRANT ALL PRIVILEGES ON alembic_p1a_upgrade.* TO '\''${MYSQL_USER}'\''@'\''%'\'';
    FLUSH PRIVILEGES;
  "
'

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T -e MYSQL_DATABASE=alembic_p1a_upgrade api alembic upgrade 20261203_0008

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T -e MYSQL_DATABASE=alembic_p1a_upgrade api python - <<'PY'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables_p1a = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables_p1a) == 20, f"expected 20 tables at 20261203_0008, got {len(tables_p1a)}: {sorted(tables_p1a)}"
with eng.begin() as conn:
    trigs = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert trigs == 0, f"expected 0 triggers at 20261203_0008, got {trigs}"
    conn.execute(text("INSERT INTO organizations (name, slug, timezone, created_at, updated_at) VALUES ('Phase1A Legacy Org', 'p1a-legacy', 'Asia/Shanghai', NOW(), NOW())"))
    org_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    conn.execute(text("INSERT INTO users (org_id, username, display_name, password_hash, role, status, must_change_password, created_at, updated_at) VALUES (:oid, 'p1a_legacy_t', 'Legacy Teacher', '$argon2id$v=19$m=65536,t=3,p=4$dummy$dummy', 'teacher', 'active', 0, NOW(), NOW())"), {"oid": org_id})
    uid = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    conn.execute(text("INSERT INTO problems (problem_code, visibility, status, origin_org_id, created_by, source_platform, external_id, difficulty, time_limit_ms, memory_limit_kb, created_at, updated_at) VALUES ('P9001', 'org_only', 'draft', :oid, :uid, 'local', 'legacy_ext_1', 'easy', 1000, 262144, NOW(), NOW())"), {"oid": org_id, "uid": uid})
    pid = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    conn.execute(text("INSERT INTO problem_statements (problem_id, lang, title, description_md, input_format_md, output_format_md, constraints_and_hints_md, samples_json, created_at, updated_at) VALUES (:pid, 'en', 'Legacy Problem', 'Sum', 'a b', 'a+b', '', '[]', NOW(), NOW())"), {"pid": pid})
eng.dispose()
PY

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T -e MYSQL_DATABASE=alembic_p1a_upgrade api alembic upgrade head

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T -e MYSQL_DATABASE=alembic_p1a_upgrade api python - <<'PY'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables_head = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables_head) == 27, f"expected 27 tables after 20261203_0008 -> head, got {len(tables_head)}: {sorted(tables_head)}"
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261204_0012"
    assert conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one() == 0
    assert conn.execute(text("SELECT status FROM organizations WHERE slug = 'p1a-legacy'")).scalar_one() == "active"
    assert conn.execute(text("SELECT is_original FROM problem_statements WHERE title = 'Legacy Problem'")).scalar_one() == 1
eng.dispose()
PY

docker exec "$std_mysql" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "DROP DATABASE alembic_p1a_upgrade;"
'
pass "Standard preset: Alembic upgrade from 20261203_0008 (with seeded Phase 1A data) -> 20261204_0012 verified (27 tables, 0 triggers, backfills intact)"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T api alembic upgrade head

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T api python - <<'PY'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables) == 27, f"expected 27 tables on empty DB upgrade, got {len(tables)}: {sorted(tables)}"
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261204_0012"
    assert conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one() == 0
    gen_col = conn.execute(
        text(
            "SELECT EXTRA FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'promotion_requests' AND COLUMN_NAME = 'pending_flag'"
        )
    ).scalar_one()
    assert "STORED GENERATED" in str(gen_col).upper(), f"unexpected pending_flag EXTRA: {gen_col}"
eng.dispose()
PY
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Standard preset: empty MySQL 8 -> 20261204_0012 (27 tables, 0 triggers) and double idempotent seed succeeded"

echo "--- 3b. Health/readiness, Nginx /metrics block, and 4-tier network isolation ---"
check_all_service_health_and_metrics_block \
  "standard" "$STD_PROJECT" "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT" "$std_api" "$std_worker" "$std_backup"
check_four_tier_isolation "standard" "$STD_PROJECT" "$std_sandbox" "$std_engine" "$std_mysql"

echo "--- 3c. Live tools/crawlers Bearer push suite across Luogu, Codeforces, and AtCoder behind Nginx ---"
BOOTSTRAP_ADMIN_USER="$(grep '^BOOTSTRAP_SUPER_ADMIN_USERNAME=' "$TMP_ROOT/std.env" | cut -d= -f2-)"
BOOTSTRAP_ADMIN_PASS="$(grep '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$TMP_ROOT/std.env" | cut -d= -f2-)"

CRAWLER_LIVE_OUT="$TMP_ROOT/crawler-live.out"
docker run --rm -i --name "${STD_PROJECT}-crawler-live" \
  --network "${STD_PROJECT}_edge" \
  -e API_BASE_URL="http://nginx:80" \
  -e ADMIN_USER="$BOOTSTRAP_ADMIN_USER" \
  -e ADMIN_PASS="$BOOTSTRAP_ADMIN_PASS" \
  "$CRAWLER_IMAGE" python - <<'PY' | tee "$CRAWLER_LIVE_OUT"
import json, os, pathlib, re, shutil, subprocess, tempfile
import httpx

api_url = os.environ["API_BASE_URL"]
admin_user = os.environ["ADMIN_USER"]
admin_pass = os.environ["ADMIN_PASS"]
fixtures = pathlib.Path("/opt/crawlers/tests/fixtures")

with httpx.Client(base_url=api_url, timeout=30.0) as client:
    login_resp = client.post("/api/v1/auth/login", json={"username": admin_user, "password": admin_pass})
    assert login_resp.status_code == 200, login_resp.text

    tok_resp = client.post(
        "/api/v1/admin/import-tokens",
        json={"name": "spec3-dod-live-crawler", "default_visibility": "platform_public"},
    )
    assert tok_resp.status_code == 201, tok_resp.text
    import_token = tok_resp.json()["token"]
    assert import_token.startswith("alg_imp_")

    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        cache_dir = tmp / ".crawler-cache"

        lg_dir = tmp / "lg"
        lg_dir.mkdir()
        shutil.copy(fixtures / "luogu" / "P1001.html", lg_dir / "P1001.html")
        shutil.copy(fixtures / "assets" / "sample.png", lg_dir / "sample.png")

        cf_dir = tmp / "cf"
        cf_dir.mkdir()
        shutil.copy(fixtures / "codeforces" / "1900A_modern.html", cf_dir / "1900A.html")
        shutil.copy(fixtures / "codeforces" / "1900_api_standings.json", cf_dir / "1900_api_standings.json")
        shutil.copy(fixtures / "assets" / "sample.png", cf_dir / "sample.png")

        at_dir = tmp / "at"
        at_dir.mkdir()
        shutil.copy(fixtures / "atcoder" / "abc350_b_ja_only_table_svg.html", at_dir / "abc350_b.html")
        shutil.copy(fixtures / "assets" / "diagram.svg", at_dir / "diagram.svg")

        def run_cli(*cli_args: str) -> str:
            env = dict(os.environ)
            env["ALG_IMPORT_TOKEN"] = import_token
            proc = subprocess.run(["alg-crawl", *cli_args], capture_output=True, text=True, env=env, check=False)
            assert proc.returncode == 0, f"alg-crawl {cli_args} failed:\n{proc.stdout}\n{proc.stderr}"
            assert import_token not in proc.stdout and import_token not in proc.stderr, "Import token leaked!"
            return proc.stdout

        for site, target, html_file in (
            ("luogu", "P1001", lg_dir / "P1001.html"),
            ("codeforces", "1900A", cf_dir / "1900A.html"),
            ("atcoder", "abc350_b", at_dir / "abc350_b.html"),
        ):
            run_cli("fetch", site, target, "--from-html", str(html_file), "--cache-dir", str(cache_dir))
            out_zip = tmp / f"{site}_{target}.zip"
            push_rep = tmp / f"{site}_{target}.push.json"
            run_cli("convert", site, target, "--cache-dir", str(cache_dir), "--output", str(out_zip))
            run_cli("push", str(out_zip), "--dry-run")
            run_cli(
                "push",
                str(out_zip),
                "--api-url",
                api_url,
                "--on-conflict",
                "skip",
                "--report-json",
                str(push_rep),
            )
            push_data = json.loads(push_rep.read_text(encoding="utf-8"))
            assert push_data["created"] == 1 and push_data["failed"] == 0, push_data

    list_resp = client.get("/api/v1/admin/problems", params={"page_size": 100})
    assert list_resp.status_code == 200, list_resp.text
    by_ext = {item["external_id"]: item for item in list_resp.json()["items"]}
    assert {"P1001", "1900A", "abc350_b"}.issubset(by_ext.keys()), by_ext.keys()

    asset_url_re = re.compile(r"/api/v1/assets/[0-9a-fA-F-]+")
    for ext_id in ("P1001", "1900A", "abc350_b"):
        detail_resp = client.get(f"/api/v1/admin/problems/{by_ext[ext_id]['id']}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        asset_urls = asset_url_re.findall(detail["statements"][0]["description_md"])
        assert asset_urls, f"Missing rewritten asset URL for {ext_id}"
        for ap in asset_urls:
            a_resp = client.get(ap)
            assert a_resp.status_code == 200 and a_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

print("[PASS] Live tools/crawlers Bearer push verified behind Nginx across Luogu, Codeforces, and AtCoder")
PY
grep -Fq "[PASS] Live tools/crawlers Bearer push verified behind Nginx across Luogu, Codeforces, and AtCoder" "$CRAWLER_LIVE_OUT" \
  || fail "Live tools/crawlers Bearer push script did not produce completion marker"
pass "Standard preset: live tools/crawlers Bearer push suite passed behind Nginx"

echo "--- 3d. Run Playwright Phase 1A + Phase 1B DoD Regression Suites behind Nginx ---"
(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${STD_NGINX_PORT}" \
  E2E_SUPER_ADMIN_USERNAME="$BOOTSTRAP_ADMIN_USER" \
  E2E_SUPER_ADMIN_PASSWORD="$BOOTSTRAP_ADMIN_PASS" \
  npx playwright test phase1a-dod-regression.spec.ts --reporter=list
)
pass "Standard preset: Playwright Phase 1A DoD regression passed behind Nginx"

docker exec "$std_backup" /usr/local/bin/run-backup.sh --once >"$TMP_ROOT/std-backup-once-1.log" 2>&1
audit_json_log_file "standard-backup-once-1" "$TMP_ROOT/std-backup-once-1.log" "backup" "$TMP_ROOT/std.env"

REAL_BACKUP_SNAP_ID="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T api python -c 'import json, pathlib; print(json.loads(pathlib.Path("/backups/last_success.json").read_text())["snapshot_id"])' | tail -n 1 | tr -d '[:space:]')"
[[ -n "$REAL_BACKUP_SNAP_ID" ]] || fail "Failed to read real snapshot_id from /backups/last_success.json"

python3 - "$STD_NGINX_PORT" "$BOOTSTRAP_ADMIN_USER" "$BOOTSTRAP_ADMIN_PASS" "$REAL_BACKUP_SNAP_ID" <<'PY'
import json, sys, time, urllib.request
from http.cookiejar import CookieJar

port, user, pw, want_snap = sys.argv[1:5]
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/api/v1/auth/login",
    data=json.dumps({"username": user, "password": pw}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
with opener.open(req, timeout=10) as r:
    assert r.status == 200

deadline = time.monotonic() + 25.0
while time.monotonic() < deadline:
    with opener.open(f"http://127.0.0.1:{port}/api/v1/admin/system/health", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
        b = data.get("backup", {})
        if b.get("status") == "ok" and b.get("snapshot_id") == want_snap:
            print(f"[PASS] /api/v1/admin/system/health reports fresh real backup snapshot {want_snap}")
            sys.exit(0)
    time.sleep(0.5)
raise SystemExit(f"Timed out waiting for system health to report real snapshot {want_snap}")
PY

(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${STD_NGINX_PORT}" \
  E2E_SUPER_ADMIN_USERNAME="$BOOTSTRAP_ADMIN_USER" \
  E2E_SUPER_ADMIN_PASSWORD="$BOOTSTRAP_ADMIN_PASS" \
  E2E_CRAWLER_IMAGE="$CRAWLER_IMAGE" \
  E2E_MOCK_WEBHOOK_URL="http://127.0.0.1:${STD_WEBHOOK_PORT}" \
  WEBHOOK_SECRET_CANARY="$WEBHOOK_SECRET_CANARY" \
  E2E_EXPECTED_BACKUP_SNAPSHOT_ID="$REAL_BACKUP_SNAP_ID" \
  npx playwright test phase1b-dod-regression.spec.ts --reporter=list
)
pass "Standard preset: Playwright Phase 1B DoD regression passed behind Nginx"

echo "--- 3e. Incremental backup --once & verify-backup.sh restore drill (27-table DB + SHA-256 + 0 leaked volumes) ---"
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T api python - <<'PY'
import pathlib
from app.core.config import Settings
s = Settings()
(pathlib.Path(s.staging_dir) / "spec3-dod-ephemeral-staging.txt").write_text("ephemeral\n", encoding="utf-8")
(pathlib.Path(s.exports_dir) / "spec3-dod-ephemeral-export.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
PY

docker exec "$std_backup" /usr/local/bin/run-backup.sh --once >"$TMP_ROOT/std-backup-once-2.log" 2>&1
audit_json_log_file "standard-backup-once-2" "$TMP_ROOT/std-backup-once-2.log" "backup" "$TMP_ROOT/std.env"

REAL_BACKUP_SNAP_ID_2="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml" \
  run --rm --no-deps -T api python -c 'import json, pathlib; print(json.loads(pathlib.Path("/backups/last_success.json").read_text())["snapshot_id"])' | tail -n 1 | tr -d '[:space:]')"
[[ -n "$REAL_BACKUP_SNAP_ID_2" ]] || fail "Failed to read second snapshot_id from /backups/last_success.json"

docker volume ls -q | sort > "$TMP_ROOT/volumes-before-drill.txt"
VERIFY_BACKUP_OUT="$TMP_ROOT/verify-backup.out"
bash "$REPO_ROOT/deploy/scripts/verify-backup.sh" \
  --repo-volume "${STD_PROJECT}_backups_data" \
  --env-file "$TMP_ROOT/std.env" \
  --backup-image "$BACKUP_IMAGE" \
  --sample-bundles 0 | tee "$VERIFY_BACKUP_OUT"
docker volume ls -q | sort > "$TMP_ROOT/volumes-after-drill.txt"

if ! diff -u "$TMP_ROOT/volumes-before-drill.txt" "$TMP_ROOT/volumes-after-drill.txt"; then
  fail "verify-backup.sh leaked anonymous Docker volume(s)!"
fi
grep -Eq '(^|[^0-9])total_tables=27([^0-9]|$)' "$VERIFY_BACKUP_OUT" || fail "verify-backup.sh did not verify exact restored total_tables=27"
pass "Standard preset: backup --once ($REAL_BACKUP_SNAP_ID_2) + verify-backup.sh restore drill passed (27 tables, SHA-256 verified, 0 leaked volumes)"

echo "--- 3f. Run full real-container pytest integration suite (Phase 1A + Phase 1B + complete 404 matrices) ---"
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
  -e INTEGRATION_MOCK_LLM_URL=http://mock-llm:18080 \
  -e MOCK_WEBHOOK_ADMIN_URL=http://mock-webhook:9099 \
  -e WEBHOOK_SECRET_CANARY="$WEBHOOK_SECRET_CANARY" \
  -e EXPECTED_MYSQL_MAX_CONNECTIONS=150 \
  -e EXPECTED_MYSQL_BUFFER_POOL_BYTES=2147483648 \
  -e EXPECTED_REDIS_CACHE_MAXMEMORY=512000000 \
  -v "${STD_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${STD_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${STD_PROJECT}_judge_staging_data:/data/staging:rw" \
  -v "${STD_PROJECT}_platform_exports_data:/data/exports:rw" \
  -v "${STD_PROJECT}_backups_data:/backups:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration tests/integration >/dev/null
docker network connect "${STD_PROJECT}_edge" "${STD_PROJECT}-pytest"
docker network connect "${STD_PROJECT}_judge-mq" "${STD_PROJECT}-pytest"
if ! docker start -a "${STD_PROJECT}-pytest"; then
  docker logs "$std_api" >&2 || true
  docker logs "$std_worker" >&2 || true
  docker rm -fv "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Standard preset full real-container pytest integration suite failed"
fi
docker rm -fv "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Standard preset: full real-container pytest integration suite (all Phase 1A + Phase 1B slices + complete 404 matrices) passed"

echo "--- 3g. Audit Standard api, api-worker, web, and backup JSON logs for zero secret/token leaks ---"
audit_container_json_logs "standard-api" "$std_api" "api" "$TMP_ROOT/std.env"
audit_container_json_logs "standard-api-worker" "$std_worker" "api-worker" "$TMP_ROOT/std.env"
audit_container_json_logs "standard-web" "$std_web" "web" "$TMP_ROOT/std.env"
audit_container_json_logs "standard-backup-daemon" "$std_backup" "backup" "$TMP_ROOT/std.env"

cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/std.override.yml"
assert_zero_leftovers "$STD_PROJECT"

echo "========================================================================"
echo "=== 4. COMPACT PRESET (4C/8G) Full-Stack Health, Isolation & Smoke   ==="
echo "========================================================================"
read -r CMP_API_PORT CMP_WEB_PORT CMP_NGINX_PORT <<<"$(pick_isolated_ports 18420 18429 3)"
write_preset_env "$TMP_ROOT/cmp.env" "$CMP_API_PORT" "$CMP_WEB_PORT" "$CMP_NGINX_PORT" "0"

cat >"$TMP_ROOT/cmp.override.yml" <<EOF
services:
  judge-sandbox:
    image: ${SANDBOX_IMAGE}
  judge-engine:
    image: ${ENGINE_IMAGE}
EOF

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" \
  up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx backup

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx backup; do
  cid="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" --profile proxy \
    -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "Compact preset: all 10 containers booted healthy (API=$CMP_API_PORT WEB=$CMP_WEB_PORT NGINX=$CMP_NGINX_PORT)"

cmp_mysql="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q mysql)"
cmp_rcache="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q redis-cache)"
cmp_rmq="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q redis-mq)"
cmp_sandbox="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q judge-sandbox)"
cmp_engine="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q judge-engine)"
cmp_api="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q api)"
cmp_worker="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q api-worker)"
cmp_web="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q web)"
cmp_backup="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" ps -q backup)"

python3 - "$cmp_mysql" "$cmp_rcache" "$cmp_rmq" "$cmp_sandbox" "$cmp_engine" "$cmp_api" "$cmp_worker" "$cmp_web" "$cmp_backup" <<'PY'
import json, subprocess, sys

ids = dict(zip(
    ("mysql", "redis-cache", "redis-mq", "judge-sandbox", "judge-engine", "api", "api-worker", "web", "backup"),
    sys.argv[1:10],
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
    "backup": (250_000_000, 256 * 1024 * 1024),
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
    if name == "api-worker":
        assert "TESTGEN_MAX_CONCURRENCY=1" in info["Config"]["Env"], info["Config"]["Env"]
print("[PASS] Compact preset: live container CPU/memory/shm/worker/slot/testgen budgets verified")
PY

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" \
  run --rm --no-deps api alembic upgrade head
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Compact preset: Alembic upgrade head and double idempotent seed succeeded"

check_all_service_health_and_metrics_block \
  "compact" "$CMP_PROJECT" "$CMP_API_PORT" "$CMP_WEB_PORT" "$CMP_NGINX_PORT" "$cmp_api" "$cmp_worker" "$cmp_backup"
check_four_tier_isolation "compact" "$CMP_PROJECT" "$cmp_sandbox" "$cmp_engine" "$cmp_mysql"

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
  -v "${CMP_PROJECT}_platform_exports_data:/data/exports:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration \
  tests/integration/test_s0_runtime.py \
  tests/integration/test_phase1b_cross_org_matrix.py \
  tests/integration/test_s4_profiles.py -k "test_mysql_server_variables_and_alembic_baseline or test_redis_cache_and_mq_auth_and_persistence_policies or test_api_worker_and_web_health_and_readiness_endpoints or test_phase1b_schema_27_locked_tables_zero_triggers_and_alembic_head or test_profile_redis_cache_invalidation_attendance_custom_run_and_ac_submission" >/dev/null
docker network connect "${CMP_PROJECT}_edge" "${CMP_PROJECT}-smoke"
docker network connect "${CMP_PROJECT}_judge-mq" "${CMP_PROJECT}-smoke"
if ! docker start -a "${CMP_PROJECT}-smoke"; then
  docker rm -fv "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true
  fail "Compact preset runtime + 27-table schema + live grading smoke failed"
fi
docker rm -fv "${CMP_PROJECT}-smoke" >/dev/null 2>&1 || true

docker exec "$cmp_backup" /usr/local/bin/run-backup.sh --once >"$TMP_ROOT/cmp-backup-once.log" 2>&1
audit_json_log_file "compact-backup-once" "$TMP_ROOT/cmp-backup-once.log" "backup" "$TMP_ROOT/cmp.env"
pass "Compact preset: live runtime budgets, 27-table schema, submission AC smoke, and backup --once verified"

audit_container_json_logs "compact-api" "$cmp_api" "api" "$TMP_ROOT/cmp.env"
audit_container_json_logs "compact-api-worker" "$cmp_worker" "api-worker" "$TMP_ROOT/cmp.env"
audit_container_json_logs "compact-web" "$cmp_web" "web" "$TMP_ROOT/cmp.env"
audit_container_json_logs "compact-backup-daemon" "$cmp_backup" "backup" "$TMP_ROOT/cmp.env"

cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/cmp.override.yml"
assert_zero_leftovers "$CMP_PROJECT"

echo "========================================================================"
echo "=== 5. Global Docker Volume Clean-Teardown Verification              ==="
echo "========================================================================"
AFTER_VOLUMES_FILE="$TMP_ROOT/volumes-after.txt"
docker volume ls -q | sort > "$AFTER_VOLUMES_FILE"
if ! diff -u "$BEFORE_VOLUMES_FILE" "$AFTER_VOLUMES_FILE"; then
  fail "verify-spec3-dod.sh leaked Docker volume(s) globally!"
fi
VOL_BEFORE_CNT="$(wc -l < "$BEFORE_VOLUMES_FILE" | tr -d '[:space:]')"
VOL_AFTER_CNT="$(wc -l < "$AFTER_VOLUMES_FILE" | tr -d '[:space:]')"
pass "Global Docker volume count unchanged (before=$VOL_BEFORE_CNT after=$VOL_AFTER_CNT, 0 leaked volumes)"

echo ""
echo "========================================================================"
echo "=== ALL SPEC 3 (PHASE 1B SUPPLY & GOVERNANCE) DOD GATE CHECKS PASSED ==="
echo "========================================================================"
