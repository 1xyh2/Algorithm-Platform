#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec3-s6-t65-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s6-t65-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s6-t65-$$"
WEB_IMAGE="algorithm-platform-web:s6-t65-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s6-t65-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s6t65-XXXXXX)"
ENV_FILE="$TMP_ROOT/s6t65.env"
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
preferred = [18370, 18371, 18372]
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
  if git -C "$REPO_ROOT" rev-parse --verify origin/feat/s6-audit-org-lifecycle-quotas-exports >/dev/null 2>&1; then
    bdiff="$(git -C "$REPO_ROOT" diff origin/feat/s6-audit-org-lifecycle-quotas-exports -- "$boundary/")"
    [[ -z "$bdiff" ]] || fail "$boundary/ has unexpected diff!"
  fi
  buntracked="$(git -C "$REPO_ROOT" status --porcelain -- "$boundary/")"
  [[ -z "$buntracked" ]] || fail "$boundary/ has modified/untracked files: $buntracked"
done
pass "Hard boundaries verified: zero changes in judge-engine, crawlers, nginx, observability"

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
[[ "$heads_out" == *"20261204_0012"* ]] || fail "expected Alembic head 20261204_0012, got: $heads_out"
pass "API and Web unit tests, typecheck, build passed; single Alembic head ($heads_out)"

echo "=== 2. Generate ephemeral .env and boot real Compose stack ==="
read -r NGINX_PORT API_PORT WEB_PORT <<<"$(pick_free_ports 3)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$WEB_PORT" "$NGINX_PORT" "$API_RUNTIME_IMAGE" "$WEB_IMAGE" <<'PY'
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
pass "All 9 real containers booted healthy (NGINX=$NGINX_PORT API=$API_PORT WEB=$WEB_PORT)"

mysql_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q mysql)"
api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"
worker_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-worker)"

echo "=== 3. Verify Alembic upgrade from 20261204_0011 AND empty DB (27 tables, 0 triggers) ==="
docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "
    CREATE DATABASE alembic_prior_0011 CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
    GRANT ALL PRIVILEGES ON alembic_prior_0011.* TO '\''${MYSQL_USER}'\''@'\''%'\'';
    FLUSH PRIVILEGES;
  "
'

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps -e MYSQL_DATABASE=alembic_prior_0011 api \
  sh -ec '
    alembic upgrade 20261204_0011
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
insp = inspect(eng)
tables = set(insp.get_table_names()) - {"alembic_version"}
assert len(tables) == 27, f"expected 27 tables, got {len(tables)}: {sorted(tables)}"
assert {"promotion_requests", "problem_edit_proposals", "data_issue_reports"}.issubset(tables)
with eng.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261204_0012"
    triggers = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert triggers == 0, f"expected 0 SQL triggers, got {triggers}"
    gen_col = conn.execute(
        text(
            "SELECT GENERATION_EXPRESSION, EXTRA FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '\''promotion_requests'\'' AND COLUMN_NAME = '\''pending_flag'\''"
        )
    ).one()
    assert "STORED GENERATED" in str(gen_col[1]).upper(), f"unexpected pending_flag EXTRA: {gen_col}"
eng.dispose()
PY
  '

docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "DROP DATABASE alembic_prior_0011;"
'
pass "Alembic upgraded cleanly from 20261204_0011 to 20261204_0012 (27 tables, 0 triggers, STORED pending_flag)"

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api sh -ec '
    alembic upgrade head
    python - <<'"'"'PY'"'"'
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine

eng = create_db_engine(Settings())
tables = set(inspect(eng).get_table_names()) - {"alembic_version"}
assert len(tables) == 27, f"expected 27 tables on empty DB upgrade, got {len(tables)}"
with eng.connect() as conn:
    triggers = conn.execute(text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")).scalar_one()
    assert triggers == 0, f"expected 0 SQL triggers, got {triggers}"
eng.dispose()
PY
  '
pass "Alembic upgraded cleanly from empty MySQL 8 database to 20261204_0012 (27 tables, 0 triggers)"

echo "=== 4. Run idempotent python -m app.cli seed twice ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Double seed verified idempotent"

echo "=== 5. Run real-container pytest integration suite (S6 Problem Governance) ==="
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
  tests/integration/test_s6_problem_governance.py >/dev/null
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

echo "=== 6. Seed E2E governance fixtures and run Playwright E2E tests behind Nginx ==="
E2E_CODES="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
import hashlib, json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import Organization, Problem, ProblemStatement, Submission, SubmissionDetail, TestBundle, User
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password

settings = Settings()
engine = create_db_engine(settings)
pw_hash = hash_password("E2eInitPass#2026")
tc_root = Path(settings.testcases_dir)

def write_bundle(bundle_id: str) -> tuple[str, str, int]:
    rel = f"{bundle_id}/v1"
    bdir = tc_root / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"1 2\n"
    out_b = b"3\n"
    (cdir / "01.in").write_bytes(in_b)
    (cdir / "01.out").write_bytes(out_b)
    manifest = {
        "schema_version": "1.0",
        "bundle_id": bundle_id,
        "version": "1",
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "01",
                "input_file": "cases/01.in",
                "output_file": "cases/01.out",
                "input_sha256": hashlib.sha256(in_b).hexdigest(),
                "output_sha256": hashlib.sha256(out_b).hexdigest(),
            }
        ],
    }
    raw_m = json.dumps(manifest).encode("utf-8")
    (bdir / "manifest.json").write_bytes(raw_m)
    return rel, hashlib.sha256(raw_m).hexdigest(), len(in_b) + len(out_b) + len(raw_m)

with Session(engine) as db:
    org = db.execute(select(Organization).where(Organization.slug == "e2e-gov-org")).scalar_one_or_none()
    if org is None:
        org = Organization(name="E2E Governance Academy", slug="e2e-gov-org", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

    def ensure_user(username: str, display: str, role: str) -> User:
        existing = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
        if existing:
            return existing
        u = User(
            org_id=org.id,
            username=username,
            display_name=display,
            password_hash=pw_hash,
            role=role,
            status="active",
            must_change_password=False,
        )
        db.add(u)
        db.flush()
        return u

    teacher = ensure_user("e2e_gov_teacher_a", "Gov Teacher", "teacher")
    s1 = ensure_user("e2e_gov_student_1", "Gov Student 1", "student")
    s2 = ensure_user("e2e_gov_student_2", "Gov Student 2", "student")
    s3 = ensure_user("e2e_gov_student_3", "Gov Student 3", "student")

    def make_prob(title: str, provenance: str, bundle_prefix: str) -> tuple[Problem, TestBundle]:
        p = Problem(
            problem_code=f"__tmp_{bundle_prefix}",
            visibility="org_only",
            status="published",
            origin_org_id=org.id,
            created_by=teacher.id,
            source_platform="local",
            difficulty="easy",
            time_limit_ms=1000,
            memory_limit_kb=262144,
        )
        db.add(p)
        db.flush()
        p.problem_code = f"P{1000 + p.id}"
        db.add(
            ProblemStatement(
                problem_id=p.id,
                lang="zh",
                is_original=True,
                title=title,
                description_md="Sum two integers.",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="1 <= a, b <= 10",
                samples_json=[{"input": "1 2\n", "output": "3\n"}],
            )
        )
        rel, sha, size = write_bundle(f"{bundle_prefix}-{p.id}")
        b = TestBundle(
            problem_id=p.id,
            bundle_id=f"{bundle_prefix}-{p.id}",
            version=1,
            provenance=provenance,
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=size,
            manifest_sha256=sha,
            storage_path=rel,
            uploaded_by=teacher.id,
        )
        db.add(b)
        db.flush()
        p.active_test_bundle_id = b.id
        org.storage_used_bytes = int(org.storage_used_bytes) + size
        return p, b

    p_promo, _ = make_prob("E2E Promotion Candidate", "manual", "e2e-promo")
    p_ai, b_ai = make_prob("E2E Unverified AI Target", "ai_generated", "e2e-ai")

    now = utc_now()
    for idx, stu in enumerate((s1, s2, s3), start=1):
        sub = Submission(
            org_id=org.id,
            user_id=stu.id,
            problem_id=p_ai.id,
            judge_job_id=f"sub_e2e_gov_{p_ai.id}_{idx:016x}"[:36],
            context_type="practice",
            language="cpp20",
            bundle_id=b_ai.bundle_id,
            bundle_version=b_ai.version,
            status="finished",
            verdict="WA",
            passed_cases=0,
            total_cases=1,
            is_terminal=True,
            created_at=now,
            finished_at=now,
        )
        db.add(sub)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub.id, source_code="int main() { return 0; }"))

    db.commit()
    print(f"{p_promo.problem_code} {p_ai.problem_code}")

engine.dispose()
PY
)"
read -r E2E_PROMO_CODE E2E_AI_CODE <<<"$(printf '%s\n' "$E2E_CODES" | tail -n 1)"
[[ -n "$E2E_PROMO_CODE" && -n "$E2E_AI_CODE" ]] || fail "Failed to seed E2E governance problem codes: $E2E_CODES"

BOOTSTRAP_ADMIN_USER="$(grep '^BOOTSTRAP_SUPER_ADMIN_USERNAME=' "$ENV_FILE" | cut -d= -f2-)"
BOOTSTRAP_ADMIN_PASS="$(grep '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"

if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi

(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${NGINX_PORT}" \
  E2E_SUPER_ADMIN_USERNAME="$BOOTSTRAP_ADMIN_USER" \
  E2E_SUPER_ADMIN_PASSWORD="$BOOTSTRAP_ADMIN_PASS" \
  E2E_GOV_PROMO_CODE="$E2E_PROMO_CODE" \
  E2E_GOV_AI_CODE="$E2E_AI_CODE" \
  npx playwright test s6-problem-governance.spec.ts
)
pass "Playwright E2E suite (s6-problem-governance.spec.ts) passed through Nginx"

echo "=== 7. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S6 PROBLEM GOVERNANCE & GUARDED DATA ISSUE REPORT VERIFICATION CHECKS PASSED"
