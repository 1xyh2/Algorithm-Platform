#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="s0-fullstack-std-$$"
CMP_PROJECT="s0-fullstack-cmp-$$"
SMOKE_API_RUNTIME_IMAGE="algorithm-platform-api:s0-smoke-$$"
SMOKE_API_TEST_IMAGE="algorithm-platform-api-test:s0-smoke-$$"
SMOKE_WEB_IMAGE="algorithm-platform-web:s0-smoke-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup_project() {
  local project="$1"
  local env_file="$2"
  shift 2
  if [[ -f "$env_file" ]]; then
    docker compose -p "$project" --env-file "$env_file" "$@" \
      down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "${STD_PROJECT}-pytest" "${CMP_PROJECT}-pytest" "${STD_PROJECT}-ip-holder" >/dev/null 2>&1 || true
  cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" --profile proxy -f "$REPO_ROOT/docker-compose.yml"
  cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml"
  docker image rm -f "$SMOKE_API_RUNTIME_IMAGE" "$SMOKE_API_TEST_IMAGE" "$SMOKE_WEB_IMAGE" >/dev/null 2>&1 || true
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
  local timeout="${2:-90}"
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

  python3 - "$env_file" "$api_port" "$web_port" "$nginx_port" "$SMOKE_API_RUNTIME_IMAGE" "$SMOKE_WEB_IMAGE" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "API_HOST_PORT": sys.argv[2],
    "WEB_HOST_PORT": sys.argv[3],
    "NGINX_LISTEN_ADDR": "127.0.0.1",
    "NGINX_HTTP_PORT": sys.argv[4],
    "API_IMAGE": sys.argv[5],
    "WEB_IMAGE": sys.argv[6],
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

probe_http_readyz() {
  local target_url="$1"
  local want_code="$2"
  local want_status="$3"
  local degraded_dep="${4:-}"
  local network_name="${5:-}"
  local secrets_file="$6"
  local timeout="${7:-25}"

  local cmd=(python3 -)
  if [[ -n "$network_name" ]]; then
    cmd=(docker run --rm -i --network "$network_name" --env-file "$secrets_file" "$SMOKE_API_RUNTIME_IMAGE" python -)
  fi

  local out
  out="$("${cmd[@]}" "$target_url" "$want_code" "$want_status" "$degraded_dep" "$timeout" "${network_name:+env}" "$secrets_file" <<'PY'
import json, os, pathlib, sys, time, urllib.error, urllib.request

url = sys.argv[1]
want_code = int(sys.argv[2])
want_status = sys.argv[3]
degraded_dep = sys.argv[4]
timeout = float(sys.argv[5])
source_mode = sys.argv[6]
secrets_path = sys.argv[7]

secret_keys = {
    "MYSQL_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "REDIS_CACHE_PASSWORD",
    "REDIS_MQ_PASSWORD",
    "JUDGE_SANDBOX_AUTH_TOKEN",
    "SESSION_SECRET_SALT",
    "FORTUNE_SECRET_SALT",
    "RESTIC_PASSWORD",
}
secrets = []
if source_mode == "env":
    for key in secret_keys:
        val = os.environ.get(key, "")
        if val:
            secrets.append(val)
else:
    for line in pathlib.Path(secrets_path).read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k in secret_keys and v:
                secrets.append(v)

deadline = time.monotonic() + timeout
last_err = ""
while time.monotonic() < deadline:
    code = 0
    body = ""
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            code = resp.status
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        code = exc.code
        body = exc.read().decode("utf-8", errors="replace")
    except Exception as exc:
        last_err = f"request error: {exc}"
        time.sleep(0.5)
        continue

    for sec in secrets:
        if sec in body:
            print(f"FAIL: secret leaked in {url} response body", file=sys.stderr)
            sys.exit(1)

    try:
        data = json.loads(body)
    except Exception as exc:
        last_err = f"HTTP {code} non-JSON body: {body!r} ({exc})"
        time.sleep(0.5)
        continue

    deps = data.get("dependencies", {})
    if code == want_code and data.get("status") == want_status:
        if degraded_dep:
            dep = deps.get(degraded_dep, {})
            if dep.get("status") == "error" and dep.get("error"):
                print(f"HTTP {code} status={want_status} degraded={degraded_dep}")
                sys.exit(0)
            last_err = f"HTTP {code} expected {degraded_dep}=error, got {deps}"
        else:
            if deps and all(v.get("status") == "ok" for v in deps.values()):
                print(f"HTTP {code} status={want_status} deps={sorted(deps.keys())}")
                sys.exit(0)
            last_err = f"HTTP {code} not all deps ok: {deps}"
    else:
        last_err = f"HTTP {code} body={body}"
    time.sleep(0.5)

print(f"FAIL: timed out waiting for {url} HTTP {want_code} ({want_status}): {last_err}", file=sys.stderr)
sys.exit(1)
PY
)" || return 1

  printf '%s\n' "$out"
}

audit_json_logs() {
  local label="$1"
  local container="$2"
  local expected_service="$3"
  local env_file="$4"
  local logs_file="$TMP_ROOT/${label}.log"

  docker logs "$container" >"$logs_file" 2>&1
  python3 - "$label" "$logs_file" "$expected_service" "$env_file" <<'PY'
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
    "RESTIC_PASSWORD",
}
for line in pathlib.Path(env_path).read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"{label}: secret {k} leaked in container logs"

lines = [line for line in raw.splitlines() if line.strip()]
assert lines, f"{label}: container produced zero log lines"

valid_levels = {"debug", "info", "warn", "error"}
for idx, line in enumerate(lines, 1):
    try:
        obj = json.loads(line)
    except Exception as exc:
        raise AssertionError(f"{label}: line {idx} is not single-line JSON: {line!r} ({exc})") from exc
    assert isinstance(obj, dict), f"{label}: line {idx} must be JSON object"
    assert obj.get("service") == want_service, f"{label}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{label}: line {idx} invalid level={obj.get('level')!r}"
    assert isinstance(obj.get("msg"), str), f"{label}: line {idx} missing msg"
    dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))

print(f"[PASS] {label}: audited {len(lines)} single-line JSON log entries with zero secret leaks")
PY
}

echo "=== 1. Spec 1 isolation, shell syntax, init-env.sh & Nginx config validation ==="
if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io|database/sql|\bmysql\b' \
  "$REPO_ROOT/services/judge-engine/cmd" \
  "$REPO_ROOT/services/judge-engine/internal" \
  "$REPO_ROOT/services/judge-engine/tests" \
  "$REPO_ROOT/services/judge-engine/go.mod" \
  "$REPO_ROOT/services/judge-engine/Dockerfile" \
  "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox"; then
  fail "services/judge-engine contains forbidden coupling to apps/api, apps/web, or MySQL"
fi
pass "services/judge-engine retains zero references to apps/api, apps/web, or MySQL"

for f in "$REPO_ROOT"/deploy/scripts/*.sh; do
  bash -n "$f"
done
pass "All deploy/scripts/*.sh passed bash -n"

TEST_ENV="$TMP_ROOT/init-test.env"
ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
[[ "$(stat -c '%a' "$TEST_ENV")" == "600" ]] || fail "init-env.sh did not set mode 600"
for secret_key in MYSQL_ROOT_PASSWORD MYSQL_PASSWORD REDIS_CACHE_PASSWORD REDIS_MQ_PASSWORD JUDGE_SANDBOX_AUTH_TOKEN SESSION_SECRET_SALT FORTUNE_SECRET_SALT RESTIC_PASSWORD; do
  grep -qE "^${secret_key}=[0-9a-f]{64}$" "$TEST_ENV" || fail "weak or missing $secret_key in generated .env"
done
cp "$TEST_ENV" "$TMP_ROOT/init-test.env.snap"
ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
diff -u "$TMP_ROOT/init-test.env.snap" "$TEST_ENV" || fail "init-env.sh was not idempotent on rerun"
ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" --force >/dev/null
if diff -q "$TMP_ROOT/init-test.env.snap" "$TEST_ENV" >/dev/null; then
  fail "init-env.sh --force did not rotate secrets"
fi
[[ "$(stat -c '%a' "$TEST_ENV")" == "600" ]] || fail "init-env.sh --force lost mode 600"

HOST_OVERRIDE_ENV="$TMP_ROOT/init-host-override.env"
cat >"$HOST_OVERRIDE_ENV" <<EOF
JUDGE_TESTCASES_DIR=$TMP_ROOT/init-host-tc
PLATFORM_ASSETS_DIR=./init-rel-assets
EOF
ENV_FILE="$HOST_OVERRIDE_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
for host_dir in "$TMP_ROOT/init-host-tc" "$TMP_ROOT/init-rel-assets"; do
  [[ -d "$host_dir" ]] || fail "init-env.sh did not create host data dir $host_dir"
  [[ "$(stat -c '%a' "$host_dir")" == "755" ]] || fail "init-env.sh did not set mode 755 on $host_dir"
  if [[ "$(id -u)" -eq 0 ]]; then
    [[ "$(stat -c '%u:%g' "$host_dir")" == "65532:65532" ]] || fail "init-env.sh did not chown 65532:65532 on $host_dir"
  fi
done
pass "init-env.sh generates 0600 strong credentials, preserves idempotency, rotates on --force, and provisions host bind dirs"

docker run --rm \
  -v "$REPO_ROOT/deploy/nginx/algorithm-platform.conf:/etc/nginx/conf.d/default.conf:ro" \
  nginx:1.26-alpine nginx -t >/dev/null
python3 - "$REPO_ROOT/deploy/nginx/algorithm-platform.conf" <<'PY'
import pathlib, sys
cfg = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
for required in (
    "client_max_body_size 128m;",
    "location /api/v1/custom-runs/",
    "proxy_buffering off;",
    "X-Accel-Buffering",
    "proxy_read_timeout 180s;",
    "location /api/v1/live-sessions/",
    "proxy_set_header Upgrade $http_upgrade;",
    "proxy_read_timeout 3600s;",
    "proxy_http_version 1.1;",
    "location /api/",
    "location /",
):
    assert required in cfg, f"canonical Nginx config missing {required!r}"
print("[PASS] Canonical deploy/nginx/algorithm-platform.conf syntax and required SSE/WS/body directives verified")
PY

echo "=== 2. Static Compose preset validation (standard, compact, --profile proxy) ==="
STATIC_ENV="$TMP_ROOT/static.env"
ENV_FILE="$STATIC_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
unset REDIS_MQ_PASSWORD JUDGE_SANDBOX_AUTH_TOKEN JUDGE_TESTCASES_DIR PLATFORM_ASSETS_DIR JUDGE_STAGING_VOLUME PLATFORM_EXPORTS_DIR \
  JUDGE_SLOTS JUDGE_SANDBOX_PARALLELISM \
  MYSQL_DATABASE MYSQL_USER MYSQL_PASSWORD MYSQL_ROOT_PASSWORD REDIS_CACHE_PASSWORD \
  SESSION_SECRET_SALT FORTUNE_SECRET_SALT API_HOST_PORT WEB_HOST_PORT NGINX_LISTEN_ADDR NGINX_HTTP_PORT \
  UVICORN_WORKERS WEB_NODE_OPTIONS API_IMAGE WEB_IMAGE \
  RESTIC_PASSWORD RESTIC_REPOSITORY RESTIC_REMOTE_REPOSITORY RESTIC_REMOTE_PASSWORD BACKUPS_VOLUME BACKUP_IMAGE

std_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" config --format json)"
cmp_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --format json)"
proxy_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile proxy -f "$REPO_ROOT/docker-compose.yml" config --format json)"

python3 - "$std_cfg_json" "$cmp_cfg_json" "$proxy_cfg_json" <<'PY'
import json, sys

std, cmp_cfg, proxy_cfg = (json.loads(arg) for arg in sys.argv[1:4])

internal_services = {"mysql", "redis-cache", "redis-mq", "api-worker", "judge-engine", "judge-sandbox", "backup"}
loopback_services = {"api": ("127.0.0.1", "8000", 8000), "web": ("127.0.0.1", "3000", 3000)}

assert "nginx" not in std["services"]
assert "nginx" in proxy_cfg["services"]

for name, cfg in [("standard", std), ("compact", cmp_cfg)]:
    services = cfg["services"]
    assert set(services.keys()) == internal_services | set(loopback_services), f"{name}: unexpected services {set(services)}"
    networks = cfg["networks"]
    assert set(networks.keys()) == {"edge", "app", "judge-mq", "judge-internal"}
    assert networks["judge-mq"].get("internal") is True
    assert networks["judge-internal"].get("internal") is True
    assert not networks["edge"].get("internal")
    assert not networks["app"].get("internal")

    for svc_name, svc in services.items():
        log_cfg = svc.get("logging", {})
        assert log_cfg.get("driver") == "json-file", f"{name}/{svc_name}: expected json-file"
        assert log_cfg.get("options", {}).get("max-size") == "50m"
        assert str(log_cfg.get("options", {}).get("max-file")) == "5"
    for svc_name in internal_services:
        assert not services[svc_name].get("ports"), f"{name}/{svc_name}: must not expose host ports"
    for svc_name, (host_ip, pub, target) in loopback_services.items():
        ports = services[svc_name].get("ports") or []
        assert len(ports) == 1
        assert ports[0].get("host_ip") == host_ip
        assert str(ports[0].get("published")) == pub
        assert int(ports[0].get("target")) == target

    assert set(services["mysql"]["networks"].keys()) == {"app"}
    assert set(services["redis-cache"]["networks"].keys()) == {"app"}
    assert set(services["api"]["networks"].keys()) == {"edge", "app", "judge-mq"}
    assert set(services["api-worker"]["networks"].keys()) == {"app", "judge-mq"}
    assert set(services["web"]["networks"].keys()) == {"edge"}
    assert set(services["judge-sandbox"]["networks"].keys()) == {"judge-internal"}
    assert set(services["redis-mq"]["networks"].keys()) == {"judge-mq"}
    assert set(services["judge-engine"]["networks"].keys()) == {"judge-mq", "judge-internal"}
    assert set(services["backup"]["networks"].keys()) == {"app"}

    assert {"mysql_data", "redis_mq_data", "judge_testcases_data", "platform_assets_data", "judge_staging_data", "platform_exports_data", "backups_data"} <= set(cfg.get("volumes", {}).keys())
    api_vols = {v["target"]: v for v in services["api"]["volumes"]}
    for target, want_src in (
        ("/data/testcases", "judge_testcases_data"),
        ("/data/assets", "platform_assets_data"),
        ("/data/staging", "judge_staging_data"),
        ("/data/exports", "platform_exports_data"),
    ):
        assert api_vols[target]["type"] == "volume" and api_vols[target]["source"] == want_src, api_vols[target]
        assert not api_vols[target].get("read_only"), api_vols[target]
    worker_vols = {v["target"]: v for v in services["api-worker"]["volumes"]}
    assert not worker_vols["/data/testcases"].get("read_only"), worker_vols["/data/testcases"]
    assert not worker_vols["/data/assets"].get("read_only"), worker_vols["/data/assets"]
    assert not worker_vols["/data/staging"].get("read_only"), worker_vols["/data/staging"]
    assert not worker_vols["/data/exports"].get("read_only"), worker_vols["/data/exports"]
    judge_vols = {v["target"]: v for v in services["judge-engine"]["volumes"]}
    assert judge_vols["/data/testcases"].get("read_only") is True, judge_vols["/data/testcases"]
    backup_vols = {v["target"]: v for v in services["backup"]["volumes"]}
    assert set(backup_vols.keys()) == {"/data/testcases", "/data/assets", "/backups"}, backup_vols
    assert backup_vols["/data/testcases"].get("read_only") is True, backup_vols["/data/testcases"]
    assert backup_vols["/data/assets"].get("read_only") is True, backup_vols["/data/assets"]
    assert not backup_vols["/backups"].get("read_only"), backup_vols["/backups"]
    assert backup_vols["/backups"]["source"] == "backups_data", backup_vols["/backups"]

assert "--innodb-buffer-pool-size=2G" in std["services"]["mysql"]["command"]
assert "--max-connections=150" in std["services"]["mysql"]["command"]
assert "--ngram-token-size=2" in std["services"]["mysql"]["command"]
assert "--innodb-buffer-pool-size=768M" in cmp_cfg["services"]["mysql"]["command"]
assert "--max-connections=80" in cmp_cfg["services"]["mysql"]["command"]

assert "512m" in std["services"]["redis-cache"]["command"]
assert "256m" in cmp_cfg["services"]["redis-cache"]["command"]
assert std["services"]["api"]["environment"]["UVICORN_WORKERS"] == "4"
assert cmp_cfg["services"]["api"]["environment"]["UVICORN_WORKERS"] == "2"
assert "--max-old-space-size=768" in std["services"]["web"]["environment"]["NODE_OPTIONS"]
assert "--max-old-space-size=384" in cmp_cfg["services"]["web"]["environment"]["NODE_OPTIONS"]
assert std["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"] == "4"
assert cmp_cfg["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"] == "2"
print("[PASS] Standard, compact, and --profile proxy Compose invariants verified")
PY

echo "=== 3. Build apps/api (runtime + test) and apps/web images & run unit tests ==="
docker_build_with_proxy --target runtime -t "$SMOKE_API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$SMOKE_API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$SMOKE_WEB_IMAGE" "$REPO_ROOT/apps/web"
pass "Built apps/api runtime, apps/api test, and apps/web standalone images"

docker run --rm "$SMOKE_API_TEST_IMAGE" pytest -v tests/unit
pass "apps/api unit test suite passed"

docker run --rm --entrypoint node "$SMOKE_WEB_IMAGE" --check /app/scripts/json-log-entrypoint.mjs
docker run --rm --entrypoint node \
  -e "WEB_SERVER_SCRIPT=/tmp/fake-web-server.mjs" \
  -e "TEST_SECRET_TOKEN=super_secret_web_canary_987654" \
  "$SMOKE_WEB_IMAGE" --input-type=module -e '
import { spawnSync } from "node:child_process";
import fs from "node:fs";
fs.writeFileSync("/tmp/fake-web-server.mjs", `
console.log("▲ Next.js 15.5.29");
console.log("leaked env super_secret_web_canary_987654 and Bearer tok_abc123");
console.error("warn: password=my_plain_pass");
`);
const res = spawnSync(process.execPath, ["/app/scripts/json-log-entrypoint.mjs"], { encoding: "utf8" });
if (res.status !== 0) { console.error(res.stderr); process.exit(1); }
const lines = res.stdout.trim().split("\n").map((l) => JSON.parse(l));
if (lines.length < 3) throw new Error("expected >= 3 JSON log lines");
const joined = res.stdout;
for (const forbidden of ["super_secret_web_canary_987654", "tok_abc123", "my_plain_pass"]) {
  if (joined.includes(forbidden)) throw new Error("secret leaked: " + forbidden);
}
for (const rec of lines) {
  if (rec.service !== "web" || !rec.ts || !rec.level || typeof rec.msg !== "string") {
    throw new Error("invalid log record: " + JSON.stringify(rec));
  }
}
'
pass "apps/web JSON log entrypoint syntax and secret redaction verified"

heads_out="$(docker run --rm "$SMOKE_API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
pass "Alembic reports single baseline head ($heads_out)"

echo "=== 4. Standard preset real-container verification (including --profile proxy) ==="
read -r STD_API_PORT STD_WEB_PORT STD_NGINX_PORT <<<"$(pick_free_ports 3)"
write_preset_env "$TMP_ROOT/std.env" "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT"

echo "--- 4.0 Cold-boot UID 65532 volume writeability check (no host chown pre-step) ---"
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api python -c '
import os, pathlib
assert os.getuid() == 65532 and os.getgid() == 65532, f"unexpected uid:gid {os.getuid()}:{os.getgid()}"
for d in ("/data/testcases", "/data/assets", "/data/staging", "/data/exports"):
    st = os.stat(d)
    assert st.st_uid == 65532 and st.st_gid == 65532, f"{d}: owner={st.st_uid}:{st.st_gid}"
    p = pathlib.Path(d) / ".cold-boot-probe"
    p.write_text("cold-boot-ok\n", encoding="utf-8")
    assert p.read_text(encoding="utf-8") == "cold-boot-ok\n"
    p.unlink()
print("[PASS] Cold-boot named volumes (/data/testcases, /data/assets, /data/staging, /data/exports) writable by UID 65532:65532")
'

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build \
  mysql redis-cache redis-mq api api-worker web nginx

std_mysql="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q mysql)"
std_rcache="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q redis-cache)"
std_rmq="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q redis-mq)"
std_api="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q api)"
std_worker="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q api-worker)"
std_web="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q web)"
std_nginx="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" --profile proxy -f "$REPO_ROOT/docker-compose.yml" ps -q nginx)"

for cid in "$std_mysql" "$std_rcache" "$std_rmq" "$std_api" "$std_worker" "$std_web" "$std_nginx"; do
  wait_healthy "$cid" 120
done
pass "Standard preset containers (mysql, redis-cache, redis-mq, api, api-worker, web, nginx) booted healthy"

python3 - "$STD_PROJECT" "$std_mysql" "$std_rcache" "$std_rmq" "$std_api" "$std_worker" "$std_web" "$STD_API_PORT" "$STD_WEB_PORT" <<'PY'
import json, subprocess, sys

proj, mysql_id, rcache_id, rmq_id, api_id, worker_id, web_id, api_port, web_port = sys.argv[1:10]
inspected = {
    name: json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
    for name, cid in [
        ("mysql", mysql_id),
        ("redis-cache", rcache_id),
        ("redis-mq", rmq_id),
        ("api", api_id),
        ("api-worker", worker_id),
        ("web", web_id),
    ]
}

expected_caps = {
    "mysql": (2_000_000_000, 3584 * 1024 * 1024),
    "redis-cache": (500_000_000, 768 * 1024 * 1024),
    "redis-mq": (500_000_000, 512 * 1024 * 1024),
    "api": (2_000_000_000, 2048 * 1024 * 1024),
    "api-worker": (1_000_000_000, 1024 * 1024 * 1024),
    "web": (1_000_000_000, 1024 * 1024 * 1024),
}

for name, (cpus, mem) in expected_caps.items():
    hc = inspected[name]["HostConfig"]
    assert hc["NanoCpus"] == cpus, f"{name}: NanoCpus={hc['NanoCpus']} want {cpus}"
    assert hc["Memory"] == mem, f"{name}: Memory={hc['Memory']} want {mem}"
    log_cfg = hc["LogConfig"]
    assert log_cfg["Type"] == "json-file"
    assert log_cfg["Config"].get("max-size") == "50m"
    assert log_cfg["Config"].get("max-file") == "5"

for internal_name in ("mysql", "redis-cache", "redis-mq", "api-worker"):
    assert not inspected[internal_name]["HostConfig"]["PortBindings"], f"{internal_name} exposed host ports"

assert inspected["api"]["HostConfig"]["PortBindings"]["8000/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": api_port}]
assert inspected["web"]["HostConfig"]["PortBindings"]["3000/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": web_port}]

api_mounts = {m["Destination"]: m for m in inspected["api"]["Mounts"]}
for dest in ("/data/testcases", "/data/assets", "/data/staging", "/data/exports"):
    assert api_mounts[dest]["RW"] is True, api_mounts[dest]
    assert api_mounts[dest]["Type"] == "volume", api_mounts[dest]

worker_mounts = {m["Destination"]: m["RW"] for m in inspected["api-worker"]["Mounts"]}
assert worker_mounts.get("/data/testcases") is True, f"api-worker /data/testcases must be read-write for Phase 1B bundle materialization: {worker_mounts}"
assert worker_mounts.get("/data/assets") is True
assert worker_mounts.get("/data/staging") is True
assert worker_mounts.get("/data/exports") is True

assert not inspected["web"]["Mounts"], f"web must not mount data volumes: {inspected['web']['Mounts']}"
print("[PASS] Standard live HostConfig limits, loopback-only bindings, zero internal ports, logging, and least-privilege mounts verified")
PY

docker exec "$std_worker" python -c '
import os
probe = "/data/testcases/.worker-rw-probe"
with open(probe, "w", encoding="utf-8") as f:
    f.write("ok")
os.unlink(probe)
print("[PASS] api-worker /data/testcases:rw write+unlink verified")
'

echo "--- 4a. Verify api never auto-migrates, then run Alembic upgrade head + idempotent seed twice ---"
if docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api python -m app.cli seed >/dev/null 2>&1; then
  fail "seed unexpectedly succeeded before alembic upgrade head (auto-migration leak?)"
fi
pass "Verified Uvicorn boot did not auto-migrate and seed rejects unmigrated DB"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api alembic upgrade head
pass "alembic upgrade head succeeded cleanly from empty MySQL 8 database"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api python -m app.cli seed
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api python -m app.cli seed
pass "python -m app.cli seed succeeded idempotently across two runs"

echo "--- 4b. Run real-container pytest integration suite (standard preset) ---"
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
  "$SMOKE_API_TEST_IMAGE" pytest -v -m integration tests/integration/test_s0_runtime.py >/dev/null
docker network connect "${STD_PROJECT}_edge" "${STD_PROJECT}-pytest"
docker network connect "${STD_PROJECT}_judge-mq" "${STD_PROJECT}-pytest"
if ! docker start -a "${STD_PROJECT}-pytest"; then
  docker rm -f "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Standard preset pytest integration suite failed"
fi
docker rm -f "${STD_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Standard preset real-container pytest integration suite passed"

echo "--- 4c. Verify loopback ports, --profile proxy Nginx routing, query forwarding & dynamic DNS ---"
python3 - "$STD_API_PORT" "$STD_WEB_PORT" "$STD_NGINX_PORT" <<'PY'
import json, sys, urllib.error, urllib.request

api_port, web_port, nginx_port = sys.argv[1:4]

with urllib.request.urlopen(f"http://127.0.0.1:{api_port}/healthz", timeout=5) as r:
    assert r.status == 200 and json.loads(r.read())["status"] == "ok"

with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/healthz", timeout=5) as r:
    assert r.status == 200 and json.loads(r.read()) == {"status": "ok", "service": "web"}

with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/health", timeout=5) as r:
    body = json.loads(r.read())
    assert r.status == 200 and body["status"] == "ok" and body["dependencies"]["api"]["status"] == "ok"

with urllib.request.urlopen(f"http://127.0.0.1:{nginx_port}/api/v1/healthz?probe=nginx_qs&k=1", timeout=5) as r:
    assert r.status == 200 and json.loads(r.read())["status"] == "ok"

with urllib.request.urlopen(f"http://127.0.0.1:{nginx_port}/api/v1/readyz", timeout=5) as r:
    body = json.loads(r.read())
    assert r.status == 200 and body["status"] == "ready"

with urllib.request.urlopen(f"http://127.0.0.1:{nginx_port}/?view=home", timeout=5) as r:
    html = r.read().decode("utf-8")
    assert r.status == 200 and "Algorithm Platform" in html

try:
    urllib.request.urlopen(f"http://127.0.0.1:{nginx_port}/api/v1/custom-runs/probe?sse=1", timeout=5)
    raise AssertionError("expected 401 or 404 from FastAPI on /api/v1/custom-runs/probe?sse=1")
except urllib.error.HTTPError as exc:
    assert exc.code in (401, 404), f"unexpected status {exc.code}"
    assert exc.headers.get("X-Accel-Buffering") == "no", dict(exc.headers)

print("[PASS] Loopback api/web endpoints and Nginx /api/*, /*, query string, and SSE X-Accel-Buffering header verified")
PY

api_access_logs="$(docker logs "$std_api" 2>&1)"
grep -q '/api/v1/healthz?probe=nginx_qs&k=1' <<<"$api_access_logs" || fail "Nginx did not forward /api/v1/healthz query string verbatim to api"
grep -q '/api/v1/custom-runs/probe?sse=1' <<<"$api_access_logs" || fail "Nginx did not forward /api/v1/custom-runs/probe query string verbatim to api"
pass "Verified Nginx variable proxy_pass forwarded exact paths and query strings to api"

nginx_dump="$(docker exec "$std_nginx" nginx -T 2>/dev/null)"
python3 - "$nginx_dump" <<'PY'
import sys
cfg = sys.argv[1]
assert "resolver 127.0.0.11 valid=5s ipv6=off;" in cfg
assert "set $api_upstream http://api:8000;" in cfg
assert "set $web_upstream http://web:3000;" in cfg
assert "proxy_pass $api_upstream;" in cfg
assert "proxy_pass $web_upstream;" in cfg
assert "upstream algorithm_platform_api" not in cfg
assert "upstream algorithm_platform_web" not in cfg
assert "127.0.0.1:8000" not in cfg
assert "127.0.0.1:3000" not in cfg
assert "client_max_body_size 128m;" in cfg
assert "proxy_read_timeout 3600s;" in cfg
assert "proxy_set_header Upgrade $http_upgrade;" in cfg
print("[PASS] Live --profile proxy container rendered dynamic resolver, variable proxy_pass, and WS/SSE/128m directives")
PY

echo "--- 4c-2. Live container-replacement DNS re-resolution test (no nginx restart) ---"
audit_json_logs "standard-api-initial" "$std_api" "api" "$TMP_ROOT/std.env"
nginx_started_before="$(docker inspect --format '{{.State.StartedAt}}' "$std_nginx")"
old_api_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"${STD_PROJECT}_edge\").IPAddress}}" "$std_api")"
[[ -n "$old_api_ip" ]] || fail "Failed to inspect old api IP on ${STD_PROJECT}_edge"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" stop api >/dev/null
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" rm -f api >/dev/null
docker run -d --name "${STD_PROJECT}-ip-holder" --network "${STD_PROJECT}_edge" --entrypoint sleep nginx:1.26-alpine 120 >/dev/null
holder_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"${STD_PROJECT}_edge\").IPAddress}}" "${STD_PROJECT}-ip-holder")"

docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" up -d --no-deps --no-build api >/dev/null
std_api="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q api)"
wait_healthy "$std_api" 90
new_api_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"${STD_PROJECT}_edge\").IPAddress}}" "$std_api")"
[[ -n "$new_api_ip" && "$new_api_ip" != "$old_api_ip" ]] || fail "Expected replaced api IP to change (old=$old_api_ip holder=$holder_ip new=$new_api_ip)"

python3 - "$STD_NGINX_PORT" <<'PY'
import json, sys, time, urllib.request

nginx_port = sys.argv[1]
deadline = time.monotonic() + 20.0
last_err = ""
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{nginx_port}/api/v1/healthz", timeout=3) as r:
            body = json.loads(r.read())
            if r.status == 200 and body.get("status") == "ok":
                sys.exit(0)
            last_err = f"HTTP {r.status} body={body}"
    except Exception as exc:
        last_err = str(exc)
    time.sleep(0.5)
print(f"FAIL: nginx did not recover /api/v1/healthz after api replacement: {last_err}", file=sys.stderr)
sys.exit(1)
PY

nginx_started_after="$(docker inspect --format '{{.State.StartedAt}}' "$std_nginx")"
[[ "$nginx_started_before" == "$nginx_started_after" ]] || fail "nginx unexpectedly restarted during api replacement"
docker rm -f "${STD_PROJECT}-ip-holder" >/dev/null 2>&1 || true
pass "Nginx dynamically re-resolved replaced api (${old_api_ip} -> ${new_api_ip}, holder=${holder_ip}) and returned 200 without restart"

echo "--- 4d. Live /readyz & web /api/health 503 degradation & recovery across MySQL, redis-cache, redis-mq ---"
for pair in "mysql:$std_mysql:mysql" "redis-cache:$std_rcache:redis_cache" "redis-mq:$std_rmq:redis_mq"; do
  IFS=: read -r svc_name svc_cid dep_key <<<"$pair"
  docker stop "$svc_cid" >/dev/null
  api_deg="$(probe_http_readyz "http://127.0.0.1:${STD_API_PORT}/readyz" 503 not_ready "$dep_key" "" "$TMP_ROOT/std.env" 20)"
  worker_deg="$(probe_http_readyz "http://api-worker:8001/readyz" 503 not_ready "$dep_key" "${STD_PROJECT}_app" "$TMP_ROOT/std.env" 20)"
  web_deg="$(probe_http_readyz "http://127.0.0.1:${STD_WEB_PORT}/api/health" 503 not_ready api "" "$TMP_ROOT/std.env" 20)"
  python3 - "$STD_WEB_PORT" <<'PY'
import json, sys, urllib.request
with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/healthz", timeout=3) as r:
    assert r.status == 200 and json.loads(r.read())["status"] == "ok"
PY
  pass "Degraded $svc_name -> api ($api_deg), api-worker ($worker_deg), web ($web_deg, /healthz=200)"

  docker start "$svc_cid" >/dev/null
  wait_healthy "$svc_cid" 90
  api_rec="$(probe_http_readyz "http://127.0.0.1:${STD_API_PORT}/readyz" 200 ready "" "" "$TMP_ROOT/std.env" 25)"
  worker_rec="$(probe_http_readyz "http://api-worker:8001/readyz" 200 ready "" "${STD_PROJECT}_app" "$TMP_ROOT/std.env" 25)"
  web_rec="$(probe_http_readyz "http://127.0.0.1:${STD_WEB_PORT}/api/health" 200 ok "" "" "$TMP_ROOT/std.env" 25)"
  pass "Recovered $svc_name -> api ($api_rec), api-worker ($worker_rec), web ($web_rec)"
done

echo "--- 4e. Verify api-worker & web clean SIGTERM shutdown and audit JSON logs ---"
docker stop -t 15 "$std_worker" >/dev/null
worker_exit="$(docker inspect --format '{{.State.ExitCode}}' "$std_worker")"
[[ "$worker_exit" == "0" ]] || { docker logs "$std_worker" >&2 || true; fail "api-worker exited with code $worker_exit after SIGTERM"; }
docker logs "$std_worker" 2>&1 | grep -q "api-worker stopped cleanly" || fail "api-worker missing clean shutdown log"
pass "api-worker handled SIGTERM cleanly with exit code 0"

docker stop -t 15 "$std_web" >/dev/null
web_exit="$(docker inspect --format '{{.State.ExitCode}}' "$std_web")"
[[ "$web_exit" == "0" ]] || { docker logs "$std_web" >&2 || true; fail "web exited with code $web_exit after SIGTERM"; }
pass "web handled SIGTERM cleanly with exit code 0"

audit_json_logs "standard-api" "$std_api" "api" "$TMP_ROOT/std.env"
audit_json_logs "standard-api-worker" "$std_worker" "api-worker" "$TMP_ROOT/std.env"
audit_json_logs "standard-web" "$std_web" "web" "$TMP_ROOT/std.env"

cleanup_project "$STD_PROJECT" "$TMP_ROOT/std.env" --profile proxy -f "$REPO_ROOT/docker-compose.yml"
assert_zero_leftovers "$STD_PROJECT"

echo "=== 5. Compact preset real-container verification ==="
read -r CMP_API_PORT CMP_WEB_PORT CMP_NGINX_PORT <<<"$(pick_free_ports 3)"
write_preset_env "$TMP_ROOT/cmp.env" "$CMP_API_PORT" "$CMP_WEB_PORT" "$CMP_NGINX_PORT"

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
  up -d --no-build mysql redis-cache redis-mq api api-worker web

cmp_mysql="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q mysql)"
cmp_rcache="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q redis-cache)"
cmp_rmq="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q redis-mq)"
cmp_api="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q api)"
cmp_worker="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q api-worker)"
cmp_web="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q web)"

for cid in "$cmp_mysql" "$cmp_rcache" "$cmp_rmq" "$cmp_api" "$cmp_worker" "$cmp_web"; do
  wait_healthy "$cid" 120
done
pass "Compact preset containers booted healthy"

python3 - "$cmp_mysql" "$cmp_rcache" "$cmp_rmq" "$cmp_api" "$cmp_worker" "$cmp_web" <<'PY'
import json, subprocess, sys

inspected = {
    name: json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
    for name, cid in zip(["mysql", "redis-cache", "redis-mq", "api", "api-worker", "web"], sys.argv[1:7])
}
expected_caps = {
    "mysql": (1_000_000_000, 1536 * 1024 * 1024),
    "redis-cache": (250_000_000, 384 * 1024 * 1024),
    "redis-mq": (250_000_000, 256 * 1024 * 1024),
    "api": (1_000_000_000, 1024 * 1024 * 1024),
    "api-worker": (500_000_000, 512 * 1024 * 1024),
    "web": (500_000_000, 512 * 1024 * 1024),
}
for name, (cpus, mem) in expected_caps.items():
    hc = inspected[name]["HostConfig"]
    assert hc["NanoCpus"] == cpus, f"compact/{name}: NanoCpus={hc['NanoCpus']} want {cpus}"
    assert hc["Memory"] == mem, f"compact/{name}: Memory={hc['Memory']} want {mem}"

assert "UVICORN_WORKERS=2" in inspected["api"]["Config"]["Env"]
assert "NODE_OPTIONS=--max-old-space-size=384" in inspected["web"]["Config"]["Env"]
print("[PASS] Compact live HostConfig limits, UVICORN_WORKERS=2, and NODE_OPTIONS=384 verified")
PY

docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
  run --rm --no-deps api alembic upgrade head
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
  run --rm --no-deps api python -m app.cli seed
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
  run --rm --no-deps api python -m app.cli seed
pass "Compact preset alembic upgrade head + double idempotent seed succeeded"

docker create --name "${CMP_PROJECT}-pytest" \
  --env-file "$TMP_ROOT/cmp.env" \
  --network "${CMP_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_WEB_URL=http://web:3000 \
  -e EXPECTED_MYSQL_MAX_CONNECTIONS=80 \
  -e EXPECTED_MYSQL_BUFFER_POOL_BYTES=805306368 \
  -e EXPECTED_REDIS_CACHE_MAXMEMORY=256000000 \
  -v "${CMP_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${CMP_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${CMP_PROJECT}_judge_staging_data:/data/staging:rw" \
  "$SMOKE_API_TEST_IMAGE" pytest -v -m integration tests/integration/test_s0_runtime.py >/dev/null
docker network connect "${CMP_PROJECT}_edge" "${CMP_PROJECT}-pytest"
docker network connect "${CMP_PROJECT}_judge-mq" "${CMP_PROJECT}-pytest"
if ! docker start -a "${CMP_PROJECT}-pytest"; then
  docker rm -f "${CMP_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Compact preset pytest integration suite failed"
fi
docker rm -f "${CMP_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Compact preset real-container pytest integration suite passed"

audit_json_logs "compact-web" "$cmp_web" "web" "$TMP_ROOT/cmp.env"

cleanup_project "$CMP_PROJECT" "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml"
assert_zero_leftovers "$CMP_PROJECT"

echo ""
echo "=== ALL S0 FULL-STACK REAL-CONTAINER SMOKE CHECKS PASSED ==="
