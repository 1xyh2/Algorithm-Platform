#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec3-s6-t67-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s6-t67-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s6-t67-$$"
BACKUP_IMAGE="algorithm-platform-backup:s6-t67-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s6-t67-$$"
REMOTE_RESTIC_PW="remote_restic_canary_secret_445566"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
ENV_FILE="$TMP_ROOT/s6t67.env"
COMPOSE_OVERRIDE="$TMP_ROOT/compose.override.yml"
REMOTE_REPO_DIR="$TMP_ROOT/remote-restic-repo"
mkdir -p "$REMOTE_REPO_DIR"
chmod 0777 "$REMOTE_REPO_DIR"

cleanup_stack() {
  if [[ -f "$ENV_FILE" && -f "$COMPOSE_OVERRIDE" ]]; then
    docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
      -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "${COMPOSE_PROJECT}-pytest" "${COMPOSE_PROJECT}-backup-once" >/dev/null 2>&1 || true
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$API_TEST_IMAGE" "$BACKUP_IMAGE" "$ENGINE_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT" >/dev/null 2>&1 || true
  exit "$rc"
}
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

pick_free_port() {
  python3 - "$1" <<'PY'
import socket, sys
preferred = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("127.0.0.1", preferred))
    print(preferred)
except OSError:
    s.close()
    s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s2.bind(("127.0.0.1", 0))
    print(s2.getsockname()[1])
    s2.close()
    sys.exit(0)
s.close()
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

audit_backup_json_logs() {
  local label="$1"
  local log_file="$2"
  python3 - "$label" "$log_file" "$ENV_FILE" "$REMOTE_RESTIC_PW" <<'PY'
import datetime as dt, json, pathlib, sys

label, log_path, env_path, remote_pw = sys.argv[1:5]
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
    "RESTIC_REMOTE_PASSWORD",
}
assert remote_pw not in raw, f"{label}: RESTIC_REMOTE_PASSWORD leaked in backup logs"
for line in pathlib.Path(env_path).read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"{label}: secret {k} leaked in backup logs"

lines = [line for line in raw.splitlines() if line.strip()]
assert lines, f"{label}: produced zero log lines"
valid_levels = {"debug", "info", "warn", "error"}
for idx, line in enumerate(lines, 1):
    obj = json.loads(line)
    assert isinstance(obj, dict), f"{label}: line {idx} is not a JSON object"
    assert obj.get("service") == "backup", f"{label}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{label}: line {idx} level={obj.get('level')!r}"
    assert isinstance(obj.get("msg"), str) and obj["msg"], f"{label}: line {idx} missing msg"
    dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))
print(f"[PASS] {label}: audited {len(lines)} single-line JSON log entries with zero secret leaks")
PY
}

echo "=== 0. Verify hard boundaries (zero diff in judge-engine, crawlers, alembic, web) ==="
if git -C "$REPO_ROOT" rev-parse --verify origin/feat/s6-system-health-metrics-alerts >/dev/null 2>&1; then
  for forbidden_path in services/judge-engine/ tools/crawlers/ apps/api/alembic/versions/ apps/web/; do
    diff_out="$(git -C "$REPO_ROOT" diff origin/feat/s6-system-health-metrics-alerts -- "$forbidden_path")"
    [[ -z "$diff_out" ]] || fail "$forbidden_path has unexpected diff!"
  done
fi
for forbidden_path in services/judge-engine/ tools/crawlers/ apps/api/alembic/versions/ apps/web/; do
  untracked="$(git -C "$REPO_ROOT" status --porcelain -- "$forbidden_path")"
  [[ -z "$untracked" ]] || fail "$forbidden_path has modified/untracked files: $untracked"
done
pass "Hard boundaries verified: zero changes in services/judge-engine/, tools/crawlers/, alembic/versions/, apps/web/"

echo "=== 1. Validate shell syntax, init-env.sh RESTIC_PASSWORD, and Compose invariants ==="
for script in \
  "$REPO_ROOT/deploy/backup/run-backup.sh" \
  "$REPO_ROOT/deploy/scripts/verify-backup.sh" \
  "$REPO_ROOT/deploy/scripts/test-s6-backup-dr.sh" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" \
  "$REPO_ROOT/deploy/scripts/smoke-s0-fullstack.sh" \
  "$REPO_ROOT/deploy/scripts/test-s6-system-observability.sh"; do
  bash -n "$script"
done

STATIC_ENV="$TMP_ROOT/static.env"
ENV_FILE="$STATIC_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
[[ "$(stat -c '%a' "$STATIC_ENV")" == "600" ]] || fail "init-env.sh did not set mode 600"
grep -qE '^RESTIC_PASSWORD=[0-9a-f]{64}$' "$STATIC_ENV" || fail "init-env.sh did not generate 64-hex RESTIC_PASSWORD"
cp "$STATIC_ENV" "$TMP_ROOT/static.env.snap"
ENV_FILE="$STATIC_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
diff -u "$TMP_ROOT/static.env.snap" "$STATIC_ENV" || fail "init-env.sh was not idempotent on rerun"

std_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" config --format json)"
cmp_cfg_json="$(docker compose --env-file "$STATIC_ENV" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --format json)"
proxy_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile proxy -f "$REPO_ROOT/docker-compose.yml" config --format json)"
obs_cfg_json="$(docker compose --env-file "$STATIC_ENV" --profile observability -f "$REPO_ROOT/docker-compose.yml" config --format json)"

python3 - "$std_cfg_json" "$cmp_cfg_json" "$proxy_cfg_json" "$obs_cfg_json" <<'PY'
import json, sys

std, cmp_cfg, proxy_cfg, obs_cfg = (json.loads(a) for a in sys.argv[1:5])
expected_default = {"api", "api-worker", "backup", "judge-engine", "judge-sandbox", "mysql", "redis-cache", "redis-mq", "web"}
expected_obs = {"victoriametrics", "grafana", "mysqld-exporter", "redis-cache-exporter", "redis-mq-exporter"}

assert set(std["services"].keys()) == expected_default, set(std["services"].keys())
assert set(cmp_cfg["services"].keys()) == expected_default, set(cmp_cfg["services"].keys())
assert "nginx" in proxy_cfg["services"]
assert set(obs_cfg["services"].keys()) == expected_default | expected_obs

for label, cfg in [("standard", std), ("compact", cmp_cfg)]:
    b = cfg["services"]["backup"]
    assert not b.get("ports"), f"{label}/backup must expose zero host ports"
    assert set(b["networks"].keys()) == {"app"}, f"{label}/backup must connect only to app network"
    vols = {v["target"]: v for v in b["volumes"]}
    assert set(vols.keys()) == {"/data/testcases", "/data/assets", "/backups"}, vols
    assert vols["/data/testcases"].get("read_only") is True
    assert vols["/data/assets"].get("read_only") is True
    assert not vols["/backups"].get("read_only")
    assert vols["/backups"]["source"] == "backups_data"
    assert "/data/staging" not in vols and "/data/exports" not in vols
    assert b["logging"]["driver"] == "json-file"

assert int(std["services"]["backup"]["mem_limit"]) == 512 * 1024 * 1024
assert int(cmp_cfg["services"]["backup"]["mem_limit"]) == 256 * 1024 * 1024
print("[PASS] Static Standard, Compact, proxy, and observability Compose invariants verified")
PY

echo "=== 2. Build API, Backup, and Judge Engine images & run unit tests ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$BACKUP_IMAGE" "$REPO_ROOT/deploy/backup"
if ! docker image inspect "$SANDBOX_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" -t "$SANDBOX_IMAGE" "$REPO_ROOT/services/judge-engine"
fi
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
[[ "$heads_out" == *"20261204_0011"* ]] || fail "expected Alembic head 20261204_0011, got: $heads_out"
pass "Built images, passed full API unit test suite, and confirmed Alembic head 20261204_0011"

echo "=== 3. Boot isolated Compose stack (including backup sidecar) ==="
API_PORT="$(pick_free_port 18390)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$API_RUNTIME_IMAGE" "$BACKUP_IMAGE" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "API_HOST_PORT": sys.argv[2],
    "API_IMAGE": sys.argv[3],
    "BACKUP_IMAGE": sys.argv[4],
    "COOKIE_SECURE": "false",
    "BACKUP_ALERT_ENABLED": "true",
    "BACKUP_MAX_AGE_HOURS": "26",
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

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker backup

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker backup; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "All 8 real containers (including backup sidecar) booted healthy (API=$API_PORT)"

backup_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q backup)"
python3 - "$backup_cid" <<'PY'
import json, subprocess, sys
info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]]))[0]
assert not info["HostConfig"]["PortBindings"], "backup container must not expose host ports"
nets = set(info["NetworkSettings"]["Networks"].keys())
assert len(nets) == 1 and next(iter(nets)).endswith("_app"), nets
mounts = {m["Destination"]: m["RW"] for m in info["Mounts"]}
assert mounts == {"/data/testcases": False, "/data/assets": False, "/backups": True}, mounts
print("[PASS] Live backup container network (app only), zero host ports, and read-only data mounts verified")
PY

echo "=== 4. Run Alembic upgrade head, seed, and populate live data + ephemeral canaries ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api alembic upgrade head
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
import base64, hashlib, pathlib
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models.org_user import Organization, User, utc_now
from app.models.problem import MediaAsset, Problem, ProblemStatement
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import build_validated_bundle_from_files, create_test_bundle_for_problem

settings = Settings()
eng = create_db_engine(settings)
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 24, f"expected 24 tables, got {len(tables)}"
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261204_0011"
    assert conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one() == 0

staging_canary = pathlib.Path(settings.staging_dir) / "ephemeral-staging-canary.txt"
staging_canary.write_text("must-not-be-backed-up-staging\n", encoding="utf-8")
exports_canary = pathlib.Path(settings.exports_dir) / "ephemeral-export-canary.zip"
exports_canary.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

png_bytes = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII="
)
png_sha = hashlib.sha256(png_bytes).hexdigest()
asset_rel = "s6-dr-canary/pixel.png"
asset_abs = pathlib.Path(settings.assets_dir) / asset_rel
asset_abs.parent.mkdir(parents=True, exist_ok=True)
asset_abs.write_bytes(png_bytes)

sf = create_session_factory(eng)
pw_hash = hash_password("BackupSeedPass#2026")
with sf() as db:
    org = Organization(name="Backup Drill Org", slug="backup-drill-org", status="active")
    db.add(org)
    db.flush()
    teacher = User(
        org_id=org.id,
        username="backup_teacher",
        display_name="Backup Teacher",
        role="teacher",
        status="active",
        password_hash=pw_hash,
    )
    student = User(
        org_id=org.id,
        username="backup_student",
        display_name="Backup Student",
        role="student",
        status="active",
        password_hash=pw_hash,
    )
    db.add_all([teacher, student])
    db.flush()

    problem = Problem(
        problem_code="BK-1001",
        visibility="org_only",
        status="published",
        origin_org_id=org.id,
        created_by=teacher.id,
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(problem)
    db.flush()
    db.add(
        ProblemStatement(
            problem_id=problem.id,
            lang="zh-CN",
            is_original=True,
            title="两数之和 A+B 备份演练",
            description_md="给定两个整数 $a, b$，输出 $a + b$。",
            input_format_md="一行两个整数。",
            output_format_md="一个整数。",
            constraints_and_hints_md="$-10^9 \\le a, b \\le 10^9$",
            samples_json=[{"input": "1 2\n", "output": "3\n"}],
        )
    )
    db.add(
        MediaAsset(
            public_id="11111111-2222-3333-4444-555555555555",
            org_id=org.id,
            uploaded_by=teacher.id,
            problem_id=problem.id,
            mime_type="image/png",
            size_bytes=len(png_bytes),
            sha256=png_sha,
            storage_rel_path=asset_rel,
            status="attached",
            attached_at=utc_now(),
        )
    )
    spec = build_validated_bundle_from_files(
        [
            ("1.in", b"1 2\n"),
            ("1.out", b"3\n"),
            ("2.in", b"100 250\n"),
            ("2.out", b"350\n"),
        ],
        checker_mode="standard",
    )
    create_test_bundle_for_problem(
        db,
        problem=problem,
        uploaded_by=teacher.id,
        provenance="manual",
        spec=spec,
        testcases_dir=settings.testcases_dir,
        commit=True,
    )
print("[PASS] Populated live stack with org, users, problem (generated column + Chinese title), media_asset, test_bundle, and ephemeral canaries")
PY

echo "=== 4b. Submit real AC solution via HTTP ==="
python3 - "$API_PORT" <<'PY'
import http.cookiejar, json, sys, time, urllib.request

base = f"http://127.0.0.1:{sys.argv[1]}"
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

def post_json(path, payload):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))

def get_json(path):
    with opener.open(base + path, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))

code, _ = post_json("/api/v1/auth/login", {"username": "backup_student", "password": "BackupSeedPass#2026"})
assert code == 200
cpp_src = '#include <iostream>\nint main(){long long a,b; if(std::cin>>a>>b) std::cout<<(a+b)<<"\\n";}\n'
code, sub = post_json("/api/v1/problems/BK-1001/submissions", {"language": "cpp17", "source_code": cpp_src})
assert code in (201, 202), (code, sub)
sub_id = sub["id"]

deadline = time.monotonic() + 45.0
while time.monotonic() < deadline:
    _, detail = get_json(f"/api/v1/submissions/{sub_id}")
    if detail.get("is_terminal"):
        assert detail["verdict"] == "AC", detail
        assert detail["passed_cases"] == 2 and detail["total_cases"] == 2, detail
        print(f"[PASS] Real submission id={sub_id} graded AC ({detail['passed_cases']}/{detail['total_cases']} cases)")
        sys.exit(0)
    time.sleep(0.5)
raise SystemExit("Timed out waiting for live submission to grade AC")
PY

echo "=== 5. Verify T7 backup_stale alert FIRES before first backup ==="
SUPER_ADMIN_PASSWORD="$(grep -E '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
python3 - "$API_PORT" "$SUPER_ADMIN_PASSWORD" <<'PY'
import http.cookiejar, json, sys, time, urllib.request

base = f"http://127.0.0.1:{sys.argv[1]}"
admin_pw = sys.argv[2]
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

req = urllib.request.Request(
    base + "/api/v1/auth/login",
    data=json.dumps({"username": "admin", "password": admin_pw}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with opener.open(req, timeout=10) as r:
    assert r.status == 200

deadline = time.monotonic() + 30.0
last = None
while time.monotonic() < deadline:
    with opener.open(base + "/api/v1/admin/system/health", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    items = {i["rule"]: i for i in data.get("alerts", {}).get("items", [])}
    alert = items.get("backup_stale")
    last = (data.get("backup"), alert)
    if data.get("backup", {}).get("exists") is False and alert and alert.get("status") == "firing":
        print(f"[PASS] Confirmed T7 backup_stale alert fires before first backup: {alert['summary']}")
        sys.exit(0)
    time.sleep(0.5)
raise SystemExit(f"Expected backup_stale alert firing before first backup, last={last!r}")
PY

echo "=== 6. Run backup --once (with remote restic copy), audit JSON logs & alert clear ==="
BACKUP_ONCE_LOG="$TMP_ROOT/backup-once.log"
if ! docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps \
  -v "${REMOTE_REPO_DIR}:/remote-backups:rw" \
  -e "RESTIC_REMOTE_REPOSITORY=/remote-backups" \
  -e "RESTIC_REMOTE_PASSWORD=${REMOTE_RESTIC_PW}" \
  backup --once >"$BACKUP_ONCE_LOG" 2>&1; then
  cat "$BACKUP_ONCE_LOG" >&2 || true
  fail "backup --once exited non-zero"
fi

audit_backup_json_logs "backup-once" "$BACKUP_ONCE_LOG"

python3 - "$API_PORT" "$SUPER_ADMIN_PASSWORD" "$BACKUP_ONCE_LOG" <<'PY'
import http.cookiejar, json, sys, time, urllib.request

port, admin_pw, log_path = sys.argv[1:4]
base = f"http://127.0.0.1:{port}"
log_records = [json.loads(line) for line in open(log_path, encoding="utf-8") if line.strip()]
completed = [r for r in log_records if r.get("msg") == "backup cycle completed"]
assert completed, f"missing backup cycle completed log: {log_records}"
snap_id = completed[-1]["snapshot_id"]
assert completed[-1]["mysql_dump_bytes"] > 0

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
req = urllib.request.Request(
    base + "/api/v1/auth/login",
    data=json.dumps({"username": "admin", "password": admin_pw}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with opener.open(req, timeout=10) as r:
    assert r.status == 200

deadline = time.monotonic() + 30.0
last = None
while time.monotonic() < deadline:
    with opener.open(base + "/api/v1/admin/system/health", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    items = {i["rule"]: i for i in data.get("alerts", {}).get("items", [])}
    alert = items.get("backup_stale")
    last = (data.get("backup"), alert)
    if (
        data.get("backup", {}).get("exists") is True
        and data.get("backup", {}).get("status") == "ok"
        and data.get("backup", {}).get("snapshot_id") == snap_id
        and alert
        and alert.get("status") == "ok"
    ):
        print(f"[PASS] backup --once wrote /backups/last_success.json (snapshot={snap_id}) and CLEARED T7 backup_stale alert")
        sys.exit(0)
    time.sleep(0.5)
raise SystemExit(f"Expected backup_stale alert to clear after backup --once, last={last!r}")
PY

echo "=== 7. Run verify-backup.sh restore drill end to end (primary volume + remote copy) ==="
"$REPO_ROOT/deploy/scripts/verify-backup.sh" \
  --repo-volume "${COMPOSE_PROJECT}_backups_data" \
  --env-file "$ENV_FILE" \
  --backup-image "$BACKUP_IMAGE"

"$REPO_ROOT/deploy/scripts/verify-backup.sh" \
  --repo-dir "$REMOTE_REPO_DIR" \
  --restic-password "$REMOTE_RESTIC_PW" \
  --backup-image "$BACKUP_IMAGE"

leftover_drill="$(docker ps -aq --filter 'name=verify-backup-')"
[[ -z "$leftover_drill" ]] || fail "verify-backup.sh left ephemeral containers behind: $leftover_drill"
leftover_drill_net="$(docker network ls -q --filter 'name=verify-backup-')"
[[ -z "$leftover_drill_net" ]] || fail "verify-backup.sh left ephemeral networks behind: $leftover_drill_net"
pass "verify-backup.sh passed on both primary volume and remote copy with zero leftover ephemeral resources"

echo "=== 8. Simulate empty-Redis DR restore: deterministic requeue dedup + live AC grading ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  stop judge-engine api-worker >/dev/null

rcache_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q redis-cache)"
rmq_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q redis-mq)"
REDIS_CACHE_PW="$(grep -E '^REDIS_CACHE_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
REDIS_MQ_PW="$(grep -E '^REDIS_MQ_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
docker exec "$rcache_cid" redis-cli --no-auth-warning -a "$REDIS_CACHE_PW" FLUSHALL >/dev/null
docker exec "$rmq_cid" redis-cli --no-auth-warning -a "$REDIS_MQ_PW" FLUSHALL >/dev/null
pass "Flushed redis-cache and redis-mq completely to simulate empty-Redis DR boot"

DR_REQUEUE_SUB_ID="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
import datetime as dt, uuid
from sqlalchemy import select
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models.org_user import User, utc_now
from app.models.problem import Problem, TestBundle
from app.models.submission import Submission, SubmissionDetail

eng = create_db_engine(Settings())
sf = create_session_factory(eng)
with sf() as db:
    prob = db.execute(select(Problem).where(Problem.problem_code == "BK-1001")).scalar_one()
    student = db.execute(select(User).where(User.username == "backup_student")).scalar_one()
    bundle = db.get(TestBundle, prob.active_test_bundle_id)
    assert bundle is not None
    sub = Submission(
        org_id=student.org_id,
        user_id=student.id,
        problem_id=prob.id,
        judge_job_id=f"sub_{uuid.uuid4().hex}",
        language="cpp17",
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="judging",
        passed_cases=1,
        total_cases=2,
        is_terminal=False,
        created_at=utc_now() - dt.timedelta(minutes=25),
    )
    db.add(sub)
    db.flush()
    db.add(
        SubmissionDetail(
            submission_id=sub.id,
            source_code='#include <iostream>\nint main(){long long a,b; if(std::cin>>a>>b) std::cout<<(a+b)<<"\\n";}\n',
            case_results_json=[{"case_id": "1", "verdict": "WA"}],
        )
    )
    db.commit()
    print(sub.id)
PY
)"
DR_REQUEUE_SUB_ID="$(printf '%s' "$DR_REQUEUE_SUB_ID" | tail -n 1 | tr -d '\r\n')"
[[ "$DR_REQUEUE_SUB_ID" =~ ^[0-9]+$ ]] || fail "Failed to seed stale submission for empty-Redis DR requeue: '$DR_REQUEUE_SUB_ID'"

requeue_out_1="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli reconcile-after-restore --stale-minutes 5 --mode requeue)"
requeue_out_2="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli reconcile-after-restore --stale-minutes 5 --mode requeue)"
mq_len="$(docker exec "$rmq_cid" redis-cli --no-auth-warning -a "$REDIS_MQ_PW" XLEN judge:jobs:normal | tr -d '\r\n')"

python3 - "$requeue_out_1" "$requeue_out_2" "$mq_len" <<'PY'
import json, sys
r1 = json.loads([l for l in sys.argv[1].splitlines() if l.strip()][-1])
r2 = json.loads([l for l in sys.argv[2].splitlines() if l.strip()][-1])
mq_len = int(sys.argv[3])
assert r1["submissions_requeued"] == 1, r1
assert r1["submissions_skipped_already_requeued"] == 0, r1
assert r2["submissions_requeued"] == 0, r2
assert r2["submissions_skipped_already_requeued"] == 1, r2
assert mq_len == 1, f"expected exactly 1 entry in judge:jobs:normal after 2 requeue runs, got {mq_len}"
print("[PASS] Verified empty-Redis reconcile-after-restore --mode requeue idempotency (run1=1, run2=0 skipped=1, XLEN=1)")
PY

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  start judge-engine api-worker >/dev/null
for svc in judge-engine api-worker; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 90
done

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - "$DR_REQUEUE_SUB_ID" <<'PY'
import sys, time
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models.submission import Submission

sub_id = int(sys.argv[1])
eng = create_db_engine(Settings())
sf = create_session_factory(eng)
deadline = time.monotonic() + 45.0
while time.monotonic() < deadline:
    with sf() as db:
        sub = db.get(Submission, sub_id)
        if sub is not None and sub.is_terminal:
            assert sub.status == "finished" and sub.verdict == "AC", (sub.status, sub.verdict)
            assert sub.passed_cases == 2 and sub.total_cases == 2, (sub.passed_cases, sub.total_cases)
            print(f"[PASS] Empty-Redis requeued submission id={sub_id} graded AC end to end through live judge-engine + judge-sandbox")
            sys.exit(0)
    time.sleep(0.5)
raise SystemExit(f"Timed out waiting for empty-Redis requeued submission {sub_id} to grade AC")
PY

echo "=== 9. Run real-container pytest integration suite (test_s6_backup_dr.py) ==="
docker create --name "${COMPOSE_PROJECT}-pytest" \
  --env-file "$ENV_FILE" \
  --network "${COMPOSE_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -v "${COMPOSE_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${COMPOSE_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${COMPOSE_PROJECT}_backups_data:/backups:ro" \
  "$API_TEST_IMAGE" pytest -v -m integration tests/integration/test_s6_backup_dr.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite (test_s6_backup_dr.py) failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite (test_s6_backup_dr.py) passed"

echo "=== 10. Verify backup sidecar daemon clean SIGTERM shutdown and audit JSON logs ==="
docker stop -t 10 "$backup_cid" >/dev/null
backup_exit="$(docker inspect --format '{{.State.ExitCode}}' "$backup_cid")"
[[ "$backup_exit" == "0" ]] || { docker logs "$backup_cid" >&2 || true; fail "backup daemon exited with code $backup_exit on SIGTERM"; }
BACKUP_DAEMON_LOG="$TMP_ROOT/backup-daemon.log"
docker logs "$backup_cid" >"$BACKUP_DAEMON_LOG" 2>&1
grep -q "backup sidecar daemon stopped cleanly" "$BACKUP_DAEMON_LOG" || fail "backup daemon missing clean shutdown log"
audit_backup_json_logs "backup-daemon" "$BACKUP_DAEMON_LOG"

echo "=== 11. Tear down isolated stack and verify zero Docker leftovers ==="
cleanup_stack
assert_zero_leftovers
pass "Ticket #67 end-to-end backup, restore drill, and DR verification completed cleanly"
