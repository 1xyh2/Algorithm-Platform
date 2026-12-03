#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="s4-submissions-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s4-sub-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s4-sub-$$"
WEB_IMAGE="algorithm-platform-web:s4-sub-$$"
SANDBOX_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:s4-sub-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s4sub-XXXXXX)"
ENV_FILE="$TMP_ROOT/s4sub.env"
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
  local c n v
  c="$(docker ps -aq --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  n="$(docker network ls -q --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  v="$(docker volume ls -q --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}")"
  if [[ -n "$c" || -n "$n" || -n "$v" ]]; then
    fail "$COMPOSE_PROJECT left Docker resources behind (containers=$c networks=$n volumes=$v)"
  fi
  pass "$COMPOSE_PROJECT torn down cleanly with zero leftover Docker artifacts"
}

echo "=== 1. Build API, Web, and Judge Engine images and run unit tests ==="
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
(cd "$REPO_ROOT/apps/web" && npm run typecheck && npm test)
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
pass "API and Web unit tests passed and Alembic reports single head ($heads_out)"

echo "=== 2. Generate ephemeral .env and boot full real Compose stack ==="
read -r API_PORT WEB_PORT NGINX_PORT <<<"$(pick_free_ports 3)"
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
pass "All 9 real containers booted healthy"

api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api)"
worker_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q api-worker)"
mysql_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" ps -q mysql)"

echo "=== 3. Verify Alembic upgrade from empty DB and from prior revision 20261203_0007 ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api alembic upgrade 20261203_0007
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api alembic upgrade head

docker exec "$mysql_cid" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "CREATE DATABASE alembic_empty_check CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci; GRANT ALL ON alembic_empty_check.* TO '\''${MYSQL_USER}'\''@'\''%'\'';"'
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps -e MYSQL_DATABASE=alembic_empty_check api alembic upgrade head
table_cnt="$(docker exec "$mysql_cid" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -N -s -uroot -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = '\''alembic_empty_check'\'' AND table_name <> '\''alembic_version'\'';"' | tr -d '[:space:]')"
[[ "$table_cnt" -eq 20 ]] || fail "expected 20 locked Phase 1A tables in empty DB upgrade, got $table_cnt"
docker exec "$mysql_cid" sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "DROP DATABASE alembic_empty_check;"'

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python -m app.cli seed >/dev/null
pass "Alembic upgrade (empty -> head and 20261203_0007 -> head, 20 tables) and idempotent seed succeeded"

echo "=== 4. Run real-container pytest integration suite ==="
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
  "$API_TEST_IMAGE" pytest -v -m integration \
  tests/integration/test_s0_runtime.py \
  tests/integration/test_s4_submissions.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite passed"

echo "=== 5. Seed E2E fixtures with real Test Bundle and run Playwright E2E smoke through Nginx ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" -f "$COMPOSE_OVERRIDE" \
  run --rm --no-deps api python - <<'PY'
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import (
    Organization,
    Problem,
    ProblemStatement,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)

settings = Settings()
engine = create_db_engine(settings)
pw_hash = hash_password("E2eInitPass#2026")

with Session(engine) as session:
    def ensure_org(name: str, slug: str) -> Organization:
        existing = session.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
        if existing:
            return existing
        org = Organization(name=name, slug=slug, timezone="Asia/Shanghai", status="active")
        session.add(org)
        session.flush()
        return org

    alpha = ensure_org("Xinghuo OI Academy", "xinghuo-oi")
    beta = ensure_org("Haidian Algo Club", "haidian-algo")

    def ensure_user(org_id: int, username: str, display_name: str, role: str) -> User:
        existing = session.execute(select(User).where(User.username == username)).scalar_one_or_none()
        if existing:
            return existing
        u = User(
            org_id=org_id,
            username=username,
            display_name=display_name,
            password_hash=pw_hash,
            role=role,
            status="active",
            must_change_password=False,
        )
        session.add(u)
        session.flush()
        return u

    ensure_user(alpha.id, "e2e_student_a", "Alice Student", "student")
    ensure_user(beta.id, "e2e_student_b", "Bob BetaStudent", "student")

    admin_user = session.execute(select(User).where(User.role == "super_admin")).scalars().first()
    assert admin_user is not None

    def ensure_published_problem(ext_id: str, stmts: list[dict], files: list[tuple[str, bytes]]) -> None:
        existing = session.execute(
            select(Problem).where(Problem.source_platform == "local", Problem.external_id == ext_id)
        ).scalar_one_or_none()
        if existing:
            return
        p = Problem(
            problem_code=f"__e2e_{ext_id}",
            visibility="platform_public",
            status="draft",
            origin_org_id=None,
            created_by=admin_user.id,
            source_platform="local",
            external_id=ext_id,
            difficulty="easy",
        )
        session.add(p)
        session.flush()
        p.problem_code = f"P{1000 + p.id}"
        for st in stmts:
            session.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang=st["lang"],
                    title=st["title"],
                    description_md=st["description_md"],
                    input_format_md=st.get("input_format_md", ""),
                    output_format_md=st.get("output_format_md", ""),
                    constraints_and_hints_md=st.get("constraints_and_hints_md", ""),
                    samples_json=st.get("samples", []),
                )
            )
        session.flush()
        spec = build_validated_bundle_from_files(files)
        create_test_bundle_for_problem(
            session,
            problem=p,
            uploaded_by=admin_user.id,
            provenance="manual",
            spec=spec,
            testcases_dir=settings.testcases_dir,
            commit=False,
        )
        p.status = "published"

    ensure_published_problem(
        "e2e_pub_aplusb",
        [
            {
                "lang": "en",
                "title": "A + B Problem",
                "description_md": "Given two integers $a$ and $b$, output $a + b$.",
                "samples": [
                    {"input": "2 3\n", "output": "5\n"},
                    {"input": "10 25\n", "output": "35\n"},
                ],
            }
        ],
        [
            ("1.in", b"2 3\n"),
            ("1.out", b"5\n"),
            ("2.in", b"10 25\n"),
            ("2.out", b"35\n"),
        ],
    )
    ensure_published_problem(
        "e2e_pub_segtree",
        [
            {
                "lang": "zh",
                "title": "线段树区间求和模板",
                "description_md": "维护长度为 $n$ 的数组，支持区间加法与区间查询。",
                "samples": [{"input": "5 1\n1 2 3 4 5\n", "output": "15\n"}],
            }
        ],
        [
            ("1.in", b"5 1\n1 2 3 4 5\n"),
            ("1.out", b"15\n"),
        ],
    )
    session.commit()

engine.dispose()
print("[PASS] Seeded S4 Submission E2E fixtures with real test bundles")
PY

if [[ ! -d "$REPO_ROOT/tests/e2e/node_modules" ]]; then
  (cd "$REPO_ROOT/tests/e2e" && npm ci)
fi

(
  cd "$REPO_ROOT/tests/e2e"
  TMPDIR="$PW_TMPDIR" \
  TEMP="$PW_TMPDIR" \
  TMP="$PW_TMPDIR" \
  E2E_BASE_URL="http://127.0.0.1:${NGINX_PORT}" \
  npx playwright test s4-submissions.spec.ts s4-custom-run.spec.ts
)
pass "Playwright E2E suite (s4-submissions + s4-custom-run) passed behind Nginx"

echo "=== 6. Audit live api and api-worker JSON logs for zero secret or source_code leaks ==="
docker logs "$api_cid" >"$TMP_ROOT/api.log" 2>&1
docker logs "$worker_cid" >"$TMP_ROOT/worker.log" 2>&1
python3 - "$TMP_ROOT/api.log" "$TMP_ROOT/worker.log" "$ENV_FILE" <<'PY'
import pathlib, sys

api_raw = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
worker_raw = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
env_path = pathlib.Path(sys.argv[3])
source_sentinels = (
    "S4_SUBMISSION_NEVER_LOG_SOURCE_SENTINEL_9c4e1b7a",
    "S4_CUSTOM_RUN_NEVER_LOG_SOURCE_SENTINEL_7f9a3e2c",
)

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
secrets_list = []
for line in env_path.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            secrets_list.append((k, v))

for svc_name, raw in (("api", api_raw), ("api-worker", worker_raw)):
    for sentinel in source_sentinels:
        assert sentinel not in raw, f"source_code sentinel {sentinel} leaked in {svc_name} logs"
    for k, v in secrets_list:
        assert v not in raw, f"secret {k} leaked in {svc_name} logs"

print("[PASS] api and api-worker log audits passed with zero secret or source_code leaks")
PY

echo "=== 7. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S4 SUBMISSION CHECKS PASSED"
