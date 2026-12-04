#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec4-s7-t81-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s7-t81-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s7-t81-$$"
WEB_IMAGE="algorithm-platform-web:s7-t81-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s7-t81-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s7t81-XXXXXX)"
ENV_FILE="$TMP_ROOT/s7t81.env"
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
preferred = [18485, 18486, 18487]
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
for boundary in services/judge-engine apps/api/alembic/versions tools/crawlers deploy/nginx deploy/observability; do
  if git -C "$REPO_ROOT" rev-parse --verify origin/main >/dev/null 2>&1; then
    bdiff="$(git -C "$REPO_ROOT" diff origin/main -- "$boundary/")"
    [[ -z "$bdiff" ]] || fail "$boundary/ has unexpected diff!"
  fi
  buntracked="$(git -C "$REPO_ROOT" status --porcelain -- "$boundary/")"
  [[ -z "$buntracked" ]] || fail "$boundary/ has modified/untracked files: $buntracked"
done
pass "Hard boundaries verified: zero changes in judge-engine, alembic/versions, crawlers, nginx, observability"

echo "=== 1. Build API (runtime + test), Web, and Judge Engine images and run unit tests ==="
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
pass "Built API runtime, API test, Web standalone, and Judge Engine images"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(cd "$REPO_ROOT/apps/web" && npm run typecheck && npm test && npm run build)
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
[[ "$heads_out" == *"20261205_0014"* ]] || fail "expected Alembic head 20261205_0014, got: $heads_out"
pass "API and Web unit tests, typecheck, build passed; single Alembic head ($heads_out)"

echo "=== 2. Generate ephemeral .env and boot real Compose stack ==="
read -r NGINX_PORT API_PORT WEB_PORT <<<"$(pick_free_ports 3)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$WEB_PORT" "$NGINX_PORT" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "APP_ENV": "test",
    "API_HOST_PORT": sys.argv[2],
    "WEB_HOST_PORT": sys.argv[3],
    "NGINX_LISTEN_ADDR": "127.0.0.1",
    "NGINX_HTTP_PORT": sys.argv[4],
    "API_IMAGE": sys.argv[5],
    "WEB_IMAGE": sys.argv[6],
    "COOKIE_SECURE": "false",
    "CONTEST_LIFECYCLE_INTERVAL_SECONDS": "1.0",
    "CONTEST_REJUDGE_POLL_INTERVAL_SECONDS": "0.5",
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
  api-worker:
    environment:
      CONTEST_LIFECYCLE_INTERVAL_SECONDS: "1.0"
      CONTEST_REJUDGE_POLL_INTERVAL_SECONDS: "0.5"
EOF

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" up -d --no-build \
  mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx

for svc in mysql redis-cache redis-mq judge-sandbox judge-engine api api-worker web nginx; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "All 9 real containers booted healthy (NGINX=$NGINX_PORT API=$API_PORT WEB=$WEB_PORT)"

api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"
worker_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-worker)"

echo "=== 3. Run Alembic upgrade head & idempotent double seed ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api sh -ec '
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables) == 34, f"expected 34 tables, got {len(tables)}"
with eng.connect() as conn:
    triggers = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert triggers == 0, f"expected 0 SQL triggers, got {triggers}"
eng.dispose()
PY
    python -m app.cli seed >/dev/null
    python -m app.cli seed >/dev/null
  '
pass "Alembic 34 tables + 0 triggers + idempotent double seed verified"

echo "=== 4. Run real-container pytest integration suite (S7 Standings, Freeze, Finalization, Upsolving & Rejudge) ==="
docker create --name "${COMPOSE_PROJECT}-pytest" \
  --env-file "$ENV_FILE" \
  --network "${COMPOSE_PROJECT}_app" \
  -e MYSQL_HOST=mysql \
  -e REDIS_CACHE_HOST=redis-cache \
  -e REDIS_MQ_HOST=redis-mq \
  -e INTEGRATION_API_URL=http://api:8000 \
  -e INTEGRATION_WORKER_URL=http://api-worker:8001 \
  -e INTEGRATION_WEB_URL=http://web:3000 \
  -e INTEGRATION_NGINX_URL=http://nginx:80 \
  -v "${COMPOSE_PROJECT}_judge_testcases_data:/data/testcases:rw" \
  -v "${COMPOSE_PROJECT}_platform_assets_data:/data/assets:rw" \
  -v "${COMPOSE_PROJECT}_judge_staging_data:/data/staging:rw" \
  -v "${COMPOSE_PROJECT}_platform_exports_data:/data/exports:rw" \
  "$API_TEST_IMAGE" pytest -v -m integration \
  tests/integration/test_s7_standings_rejudge.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker logs "$api_cid" >&2 || true
  docker logs "$worker_cid" >&2 || true
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite passed"

echo "=== 5. Seed E2E fixtures and run Playwright smoke (s7-standings-rejudge.spec.ts) behind Nginx ==="
E2E_INFO="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
import datetime as dt, hashlib, json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.clock import TEST_CLOCK_REDIS_KEY, normalize_utc_naive
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    TestBundle,
    User,
)
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.contests.aggregation import refresh_contest_participant_score
from app.modules.contests.standings import refresh_contest_standings_cache

settings = Settings()
engine = create_db_engine(settings)
redis_clients = create_redis_clients(settings)
redis_clients.cache.delete(TEST_CLOCK_REDIS_KEY)

pw_hash = hash_password("E2eInitPass#2026")
tc_root = Path(settings.testcases_dir)
now = normalize_utc_naive(utc_now())

def write_bundle(bundle_id: str) -> tuple[str, str, int]:
    rel = f"{bundle_id}/1"
    bdir = tc_root / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"3 4\n"
    out_b = b"7\n"
    (cdir / "1.in").write_bytes(in_b)
    (cdir / "1.out").write_bytes(out_b)
    manifest = {
        "schema_version": "1.0",
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "1",
                "input_file": "cases/1.in",
                "output_file": "cases/1.out",
                "input_sha256": hashlib.sha256(in_b).hexdigest(),
                "output_sha256": hashlib.sha256(out_b).hexdigest(),
            }
        ],
    }
    raw_m = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    (bdir / "manifest.json").write_bytes(raw_m)
    return rel, hashlib.sha256(raw_m).hexdigest(), len(in_b) + len(out_b) + len(raw_m)

with Session(engine) as db:
    org = Organization(name="E2E Standings Org", slug="e2e-sr-org", timezone="Asia/Shanghai", status="active")
    db.add(org)
    db.flush()

    def mk_u(uname: str, dname: str, role: str) -> User:
        u = User(
            org_id=org.id,
            username=uname,
            display_name=dname,
            password_hash=pw_hash,
            role=role,
            status="active",
            must_change_password=False,
        )
        db.add(u)
        db.flush()
        return u

    teacher = mk_u("e2e_sr_teacher", "SR Teacher", "teacher")
    stu1 = mk_u("e2e_sr_stu1", "SR Student One", "student")
    stu2 = mk_u("e2e_sr_stu2", "SR Student Two", "student")

    cls = Classroom(org_id=org.id, name="SR Sprint Class", status="active")
    db.add(cls)
    db.flush()
    db.add(ClassTeacher(class_id=cls.id, teacher_id=teacher.id, org_id=org.id, is_lead=True))
    db.add(ClassStudent(class_id=cls.id, student_id=stu1.id, org_id=org.id))
    db.add(ClassStudent(class_id=cls.id, student_id=stu2.id, org_id=org.id))

    prob = Problem(
        problem_code="__tmp_e2e_sr_priv",
        visibility="private",
        status="published",
        origin_org_id=org.id,
        created_by=teacher.id,
        source_platform="local",
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(prob)
    db.flush()
    prob.problem_code = f"P{1000 + prob.id}"
    db.add(
        ProblemStatement(
            problem_id=prob.id,
            lang="zh",
            is_original=True,
            title="E2E Standings Secret Sum",
            description_md="Read a and b, output a+b.",
            input_format_md="a b",
            output_format_md="a+b",
            constraints_and_hints_md="",
            samples_json=[{"input": "3 4\n", "output": "7\n"}],
        )
    )
    rel, sha, size = write_bundle(f"e2e-sr-priv-{prob.id}")
    bundle = TestBundle(
        problem_id=prob.id,
        bundle_id=f"e2e-sr-priv-{prob.id}",
        version=1,
        provenance="manual",
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=size,
        manifest_sha256=sha,
        storage_path=rel,
        uploaded_by=teacher.id,
    )
    db.add(bundle)
    db.flush()
    prob.active_test_bundle_id = bundle.id
    org.storage_used_bytes = int(org.storage_used_bytes) + size

    c1 = Contest(
        org_id=org.id,
        title="E2E Freeze Live Standings Round",
        created_by=teacher.id,
        scoring_mode="icpc",
        enrollment_mode="classes",
        status="running",
        start_at=now - dt.timedelta(minutes=95),
        end_at=now + dt.timedelta(minutes=25),
        freeze_minutes_before_end=30,
        standings_version=1,
    )
    db.add(c1)
    db.flush()
    db.add(ContestTargetClass(contest_id=c1.id, class_id=cls.id, org_id=org.id))
    db.add(
        ContestProblem(
            contest_id=c1.id,
            problem_id=prob.id,
            org_id=org.id,
            label="A",
            sort_order=0,
            max_score=100,
            wrong_penalty=20,
            pinned_bundle_id=bundle.bundle_id,
            pinned_bundle_version=bundle.version,
            pinned_time_limit_ms=prob.time_limit_ms,
            pinned_memory_limit_kb=prob.memory_limit_kb,
            pinned_at=c1.start_at,
        )
    )
    pre_sub = Submission(
        org_id=org.id,
        user_id=stu1.id,
        problem_id=prob.id,
        judge_job_id=f"sub_e2e_c1_pre_{c1.id}",
        context_type="contest",
        context_id=c1.id,
        language="cpp17",
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="finished",
        verdict="AC",
        raw_score=100,
        max_score=100,
        passed_cases=1,
        total_cases=1,
        time_ms=8,
        memory_kb=1024,
        is_terminal=True,
        created_at=now - dt.timedelta(minutes=60),
        finished_at=now - dt.timedelta(minutes=60) + dt.timedelta(seconds=2),
    )
    db.add(pre_sub)
    db.flush()
    db.add(SubmissionDetail(submission_id=pre_sub.id, source_code="int main(){}"))
    refresh_contest_participant_score(db, contest_id=c1.id, user_id=stu1.id, now=now)

    c2 = Contest(
        org_id=org.id,
        title="E2E Finalize & Upsolve OI Round",
        created_by=teacher.id,
        scoring_mode="oi",
        enrollment_mode="classes",
        status="running",
        start_at=now - dt.timedelta(minutes=120),
        end_at=now - dt.timedelta(seconds=2),
        freeze_minutes_before_end=15,
        upsolving_enabled=False,
        standings_version=1,
    )
    db.add(c2)
    db.flush()
    db.add(ContestTargetClass(contest_id=c2.id, class_id=cls.id, org_id=org.id))
    db.add(
        ContestProblem(
            contest_id=c2.id,
            problem_id=prob.id,
            org_id=org.id,
            label="A",
            sort_order=0,
            max_score=100,
            wrong_penalty=0,
            pinned_bundle_id=bundle.bundle_id,
            pinned_bundle_version=bundle.version,
            pinned_time_limit_ms=prob.time_limit_ms,
            pinned_memory_limit_kb=prob.memory_limit_kb,
            pinned_at=c2.start_at,
        )
    )
    c2_sub = Submission(
        org_id=org.id,
        user_id=stu1.id,
        problem_id=prob.id,
        judge_job_id=f"sub_e2e_c2_ac_{c2.id}",
        context_type="contest",
        context_id=c2.id,
        language="cpp17",
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="finished",
        verdict="AC",
        raw_score=100,
        max_score=100,
        passed_cases=1,
        total_cases=1,
        time_ms=8,
        memory_kb=1024,
        is_terminal=True,
        created_at=now - dt.timedelta(minutes=60),
        finished_at=now - dt.timedelta(minutes=60) + dt.timedelta(seconds=2),
    )
    db.add(c2_sub)
    db.flush()
    db.add(SubmissionDetail(submission_id=c2_sub.id, source_code="int main(){}"))
    refresh_contest_participant_score(db, contest_id=c2.id, user_id=stu1.id, now=now)
    db.commit()

    refresh_contest_standings_cache(db, redis_clients.cache, c1.id)
    refresh_contest_standings_cache(db, redis_clients.cache, c2.id)
    print(f"{c1.id} {c2.id} {stu1.id} {stu2.id} {prob.problem_code}")

redis_clients.close()
engine.dispose()
PY
)"
read -r E2E_C1_ID E2E_C2_ID E2E_STU1_ID E2E_STU2_ID E2E_PRIV_CODE <<<"$(printf '%s\n' "$E2E_INFO" | tail -n 1)"
[[ -n "$E2E_C1_ID" && -n "$E2E_C2_ID" && -n "$E2E_STU1_ID" && -n "$E2E_STU2_ID" && -n "$E2E_PRIV_CODE" ]] \
  || fail "Failed to seed E2E fixtures: $E2E_INFO"

if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi

(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${NGINX_PORT}" \
  E2E_SR_FREEZE_CONTEST_ID="$E2E_C1_ID" \
  E2E_SR_FINALIZE_CONTEST_ID="$E2E_C2_ID" \
  E2E_SR_STU1_ID="$E2E_STU1_ID" \
  E2E_SR_STU2_ID="$E2E_STU2_ID" \
  E2E_SR_PRIV_PROB_CODE="$E2E_PRIV_CODE" \
  npx playwright test s7-standings-rejudge.spec.ts
)
pass "Playwright E2E suite (s7-standings-rejudge.spec.ts) passed through Nginx"

echo "=== 6. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S7 STANDINGS, FREEZE, FINALIZATION, UPSOLVING & PACED REJUDGE CHECKS PASSED"
