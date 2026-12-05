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

E2E_INFO="$(docker exec -i "$api_cid" python - <<'PY'
import datetime as dt
import hashlib
import json
from pathlib import Path
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.contest import Contest, ContestProblem, ContestTargetClass
from app.models.org_user import Organization, User, utc_now
from app.models.problem import Problem, ProblemStatement, TestBundle
from app.modules.auth.passwords import hash_password

settings = Settings()
engine = create_db_engine(settings)
pw_hash = hash_password("E2eInitPass#2026")
now = normalize_utc_naive(utc_now())
tc_root = Path(settings.testcases_dir)

def write_bundle(bundle_id: str) -> tuple[str, str, int]:
    rel = f"{bundle_id}/1"
    bdir = tc_root / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"17 25\n"
    out_b = b"42\n"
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
    org = Organization(
        name="E2E Teaching Board Org",
        slug="e2e-live-board-org",
        timezone="Asia/Shanghai",
        status="active",
    )
    db.add(org)
    db.flush()

    def mk_user(uname: str, dname: str, role: str) -> User:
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

    teacher1 = mk_user("e2e_live_teacher1", "Coach Alpha", "teacher")
    teacher2 = mk_user("e2e_live_teacher2", "Coach Beta", "teacher")
    stu1 = mk_user("e2e_live_stu1", "Live Student One", "student")
    stu2 = mk_user("e2e_live_stu2", "Live Student Two", "student")
    exam_stu = mk_user("e2e_live_exam_stu", "Exam Locked Student", "student")

    live_cls = Classroom(org_id=org.id, name="OI Live Class A", status="active")
    exam_cls = Classroom(org_id=org.id, name="OI Exam Class B", status="active")
    db.add_all([live_cls, exam_cls])
    db.flush()

    db.add_all([
        ClassTeacher(class_id=live_cls.id, teacher_id=teacher1.id, org_id=org.id, is_lead=True),
        ClassTeacher(class_id=live_cls.id, teacher_id=teacher2.id, org_id=org.id, is_lead=False),
        ClassTeacher(class_id=exam_cls.id, teacher_id=teacher1.id, org_id=org.id, is_lead=True),
        ClassStudent(class_id=live_cls.id, student_id=stu1.id, org_id=org.id),
        ClassStudent(class_id=live_cls.id, student_id=stu2.id, org_id=org.id),
        ClassStudent(class_id=live_cls.id, student_id=exam_stu.id, org_id=org.id),
        ClassStudent(class_id=exam_cls.id, student_id=exam_stu.id, org_id=org.id),
    ])

    practice_prob = Problem(
        problem_code="__tmp_e2e_live_practice",
        visibility="org_only",
        status="published",
        origin_org_id=org.id,
        created_by=teacher1.id,
        source_platform="local",
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(practice_prob)
    db.flush()
    practice_prob.problem_code = f"P{1000 + practice_prob.id}"
    db.add(
        ProblemStatement(
            problem_id=practice_prob.id,
            lang="zh",
            is_original=True,
            title="Live Class Practice Sum",
            description_md="Read two integers a and b and output a+b.",
            input_format_md="a b",
            output_format_md="a+b",
            constraints_and_hints_md="",
            samples_json=[{"input": "17 25\n", "output": "42\n"}],
        )
    )
    p_rel, p_sha, p_size = write_bundle(f"e2e-live-practice-{practice_prob.id}")
    p_bundle = TestBundle(
        problem_id=practice_prob.id,
        bundle_id=f"e2e-live-practice-{practice_prob.id}",
        version=1,
        provenance="manual",
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=p_size,
        manifest_sha256=p_sha,
        storage_path=p_rel,
        uploaded_by=teacher1.id,
    )
    db.add(p_bundle)
    db.flush()
    practice_prob.active_test_bundle_id = p_bundle.id
    org.storage_used_bytes = int(org.storage_used_bytes) + p_size

    exam_prob = Problem(
        problem_code="__tmp_e2e_live_exam",
        visibility="private",
        status="published",
        origin_org_id=org.id,
        created_by=teacher1.id,
        source_platform="local",
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(exam_prob)
    db.flush()
    exam_prob.problem_code = f"P{1000 + exam_prob.id}"
    db.add(
        ProblemStatement(
            problem_id=exam_prob.id,
            lang="zh",
            is_original=True,
            title="Exam Guard Problem",
            description_md="Read two integers a and b and output a+b.",
            input_format_md="a b",
            output_format_md="a+b",
            constraints_and_hints_md="",
            samples_json=[{"input": "17 25\n", "output": "42\n"}],
        )
    )
    rel, sha, size = write_bundle(f"e2e-live-exam-{exam_prob.id}")
    bundle = TestBundle(
        problem_id=exam_prob.id,
        bundle_id=f"e2e-live-exam-{exam_prob.id}",
        version=1,
        provenance="manual",
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=size,
        manifest_sha256=sha,
        storage_path=rel,
        uploaded_by=teacher1.id,
    )
    db.add(bundle)
    db.flush()
    exam_prob.active_test_bundle_id = bundle.id
    org.storage_used_bytes = int(org.storage_used_bytes) + size

    exam = Contest(
        org_id=org.id,
        title="Active Exam Mode Guard Contest",
        created_by=teacher1.id,
        scoring_mode="oi",
        enrollment_mode="classes",
        status="running",
        start_at=now - dt.timedelta(minutes=15),
        end_at=now + dt.timedelta(minutes=90),
        freeze_minutes_before_end=0,
        is_exam_mode=True,
        hide_standings_from_students=True,
        disclose_exam_rank_to_students=False,
        lock_workspace_tree=True,
        single_device_lock=False,
        standings_version=1,
    )
    db.add(exam)
    db.flush()
    db.add(ContestTargetClass(contest_id=exam.id, class_id=exam_cls.id, org_id=org.id))
    db.add(
        ContestProblem(
            contest_id=exam.id,
            problem_id=exam_prob.id,
            org_id=org.id,
            label="A",
            sort_order=0,
            max_score=100,
            wrong_penalty=0,
            pinned_bundle_id=bundle.bundle_id,
            pinned_bundle_version=bundle.version,
            pinned_time_limit_ms=exam_prob.time_limit_ms,
            pinned_memory_limit_kb=exam_prob.memory_limit_kb,
            pinned_at=exam.start_at,
        )
    )
    db.commit()
    print(f"{stu1.id} {practice_prob.problem_code}")

engine.dispose()
PY
)"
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
