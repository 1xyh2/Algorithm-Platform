#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="s3-importer-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s3-imp-$$"
API_TEST_IMAGE="algorithm-platform-api-test:s3-imp-$$"
WEB_IMAGE="algorithm-platform-web:s3-imp-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
PW_TMPDIR="$(mktemp -d /tmp/pw-s3imp-XXXXXX)"
ENV_FILE="$TMP_ROOT/s3imp.env"

cleanup_stack() {
  if [[ -f "$ENV_FILE" ]]; then
    docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
      -f "$REPO_ROOT/docker-compose.yml" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$API_TEST_IMAGE" "$WEB_IMAGE" >/dev/null 2>&1 || true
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

echo "=== 1. Build API (runtime + test) & Web images and run unit tests ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy --target test -t "$API_TEST_IMAGE" "$REPO_ROOT/apps/api"
docker_build_with_proxy -t "$WEB_IMAGE" "$REPO_ROOT/apps/web"
pass "Built API runtime, API test, and Web standalone images"

docker run --rm "$API_TEST_IMAGE" pytest -v tests/unit
if [[ ! -d "$REPO_ROOT/apps/web/node_modules" ]]; then
  (cd "$REPO_ROOT/apps/web" && npm ci)
fi
(cd "$REPO_ROOT/apps/web" && npm run typecheck && npm test)
heads_out="$(docker run --rm "$API_RUNTIME_IMAGE" alembic heads)"
[[ "$(printf '%s\n' "$heads_out" | grep -c '(head)' || true)" -eq 1 ]] || fail "expected single Alembic head, got: $heads_out"
pass "API and Web unit tests passed and Alembic reports single head ($heads_out)"

echo "=== 2. Generate ephemeral .env and boot real Compose stack (--profile proxy) ==="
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

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build \
  mysql redis-cache redis-mq api api-worker web nginx

for svc in mysql redis-cache redis-mq api api-worker web nginx; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" --profile proxy -f "$REPO_ROOT/docker-compose.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "All 7 real containers booted healthy (API=$API_PORT WEB=$WEB_PORT NGINX=$NGINX_PORT)"

mysql_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" ps -q mysql)"
api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" ps -q api)"

echo "=== 3. Verify Alembic upgrade from 20261203_0004 AND from empty MySQL 8 DB ==="
docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "
    CREATE DATABASE alembic_prior_check CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
    GRANT ALL PRIVILEGES ON alembic_prior_check.* TO '\''${MYSQL_USER}'\''@'\''%'\'';
    FLUSH PRIVILEGES;
  "
'

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps -e MYSQL_DATABASE=alembic_prior_check api \
  sh -ec '
    alembic upgrade 20261203_0004
    python -c "
from sqlalchemy import inspect
from app.core.config import Settings
from app.core.db import create_db_engine
eng = create_db_engine(Settings())
cols = {c[\"name\"] for c in inspect(eng).get_columns(\"test_bundles\")}
assert \"provenance\" not in cols, f\"unexpected provenance before 0005: {cols}\"
eng.dispose()
"
    alembic upgrade head
    python -c "
from sqlalchemy import inspect, text
from app.core.config import Settings
from app.core.db import create_db_engine
eng = create_db_engine(Settings())
cols = {c[\"name\"] for c in inspect(eng).get_columns(\"test_bundles\")}
assert \"provenance\" in cols, f\"missing provenance after 0005: {cols}\"
with eng.connect() as conn:
    assert conn.execute(text(\"SELECT version_num FROM alembic_version\")).scalar() == \"20261203_0005\"
eng.dispose()
"
  '

docker exec "$mysql_cid" sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h 127.0.0.1 -u root -e "DROP DATABASE alembic_prior_check;"
'
pass "Alembic upgraded cleanly from 20261203_0004 to 20261203_0005"

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api alembic upgrade head
pass "Alembic upgraded cleanly from empty MySQL 8 database to head"

echo "=== 4. Run idempotent python -m app.cli seed twice ==="
seed_run_1="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" run --rm --no-deps api python -m app.cli seed)"
seed_run_2="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" run --rm --no-deps api python -m app.cli seed)"

python3 - "$seed_run_1" "$seed_run_2" <<'PY'
import json, sys

def parse_records(raw: str) -> list[dict]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]

r1 = parse_records(sys.argv[1])
r2 = parse_records(sys.argv[2])

for hook in ("bootstrap_super_admin", "topic_tags"):
    h1 = [x for x in r1 if x.get("seed_hook") == hook]
    h2 = [x for x in r2 if x.get("seed_hook") == hook]
    assert len(h1) == 1 and h1[0]["seed_status"] == "applied", (hook, h1)
    assert len(h2) == 1 and h2[0]["seed_status"] == "unchanged", (hook, h2)
print("[PASS] Double seed verified idempotent")
PY

echo "=== 5. Run real-container pytest integration suite (Problem Bank + Importer/Bundles) ==="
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
  tests/integration/test_s3_problem_bank.py \
  tests/integration/test_s3_importer_bundles.py >/dev/null
docker network connect "${COMPOSE_PROJECT}_edge" "${COMPOSE_PROJECT}-pytest"
docker network connect "${COMPOSE_PROJECT}_judge-mq" "${COMPOSE_PROJECT}-pytest"
if ! docker start -a "${COMPOSE_PROJECT}-pytest"; then
  docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
  fail "Real-container pytest integration suite failed"
fi
docker rm -f "${COMPOSE_PROJECT}-pytest" >/dev/null 2>&1 || true
pass "Real-container pytest integration suite passed"

echo "=== 6. Seed E2E fixtures and run Playwright E2E smoke tests through Nginx ==="
docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" \
  run --rm --no-deps api python - <<'PY'
import hashlib, json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import Organization, Problem, ProblemStatement, ProblemTopicTag, TestBundle, TopicTag, User
from app.modules.auth.passwords import hash_password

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
    ensure_user(alpha.id, "e2e_teacher_a", "Lin Teacher", "teacher")
    ensure_user(alpha.id, "e2e_org_admin_a", "Zhou OrgAdmin", "org_admin")
    ensure_user(beta.id, "e2e_student_b", "Bob BetaStudent", "student")
    teacher_b = ensure_user(beta.id, "e2e_teacher_b", "Chen BetaTeacher", "teacher")

    admin_user = session.execute(select(User).where(User.role == "super_admin")).scalars().first()
    assert admin_user is not None
    segtree_tag = session.execute(select(TopicTag).where(TopicTag.slug == "segment-tree")).scalar_one_or_none()

    def ensure_published_problem(ext_id: str, visibility: str, org_id: int | None, creator_id: int, stmts: list[dict], tag_id: int | None = None) -> None:
        existing = session.execute(
            select(Problem).where(Problem.source_platform == "local", Problem.external_id == ext_id)
        ).scalar_one_or_none()
        if existing:
            return
        p = Problem(
            problem_code=f"__e2e_{ext_id}",
            visibility=visibility,
            status="draft",
            origin_org_id=org_id,
            created_by=creator_id,
            source_platform="local",
            external_id=ext_id,
            difficulty="medium",
            contest_series="NOIP",
            contest_year=2025,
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
        if tag_id is not None:
            session.add(ProblemTopicTag(problem_id=p.id, tag_id=tag_id))
        bundle_id = f"e2e-{ext_id}"
        b_dir = Path(settings.testcases_dir) / bundle_id / "1"
        (b_dir / "cases").mkdir(parents=True, exist_ok=True)
        in_b, out_b = b"1 2\n", b"3\n"
        (b_dir / "cases" / "1.in").write_bytes(in_b)
        (b_dir / "cases" / "1.out").write_bytes(out_b)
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
        m_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
        (b_dir / "manifest.json").write_bytes(m_bytes)
        b = TestBundle(
            problem_id=p.id,
            bundle_id=bundle_id,
            version=1,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=len(in_b) + len(out_b),
            manifest_sha256=hashlib.sha256(m_bytes).hexdigest(),
            storage_path=f"{bundle_id}/1",
            uploaded_by=creator_id,
        )
        session.add(b)
        session.flush()
        p.active_test_bundle_id = b.id
        p.status = "published"

    ensure_published_problem(
        "e2e_pub_segtree",
        "platform_public",
        None,
        admin_user.id,
        [
            {
                "lang": "zh",
                "title": "线段树区间求和模板",
                "description_md": "维护长度为 $n$ 的数组，支持区间加法与区间查询 $\\sum_{i=l}^{r} a_i$。",
                "samples": [{"input": "5 1\n1 2 3 4 5\n", "output": "15\n"}],
            },
            {
                "lang": "en",
                "title": "Segment Tree Range Sum",
                "description_md": "Maintain an array of length $n$ supporting range updates and range sums.",
                "samples": [{"input": "5 1\n1 2 3 4 5\n", "output": "15\n"}],
            },
        ],
        tag_id=segtree_tag.id if segtree_tag else None,
    )
    ensure_published_problem(
        "e2e_beta_secret",
        "org_only",
        beta.id,
        teacher_b.id,
        [{"lang": "en", "title": "Beta Secret Graph", "description_md": "Org Beta only."}],
    )
    session.commit()

engine.dispose()
print("[PASS] Seeded deterministic S3 importer & bundles E2E fixtures")
PY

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
  npx playwright test s3-problem-bank.spec.ts s3-importer-bundles.spec.ts
)
pass "Playwright E2E suites (Problem Bank + Importer/Test Bundles) passed through Nginx"

echo "=== 7. Audit live API JSON logs for zero secret leaks ==="
docker logs "$api_cid" >"$TMP_ROOT/api.log" 2>&1
python3 - "$TMP_ROOT/api.log" "$ENV_FILE" <<'PY'
import pathlib, sys

raw = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
env_path = pathlib.Path(sys.argv[2])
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
for line in env_path.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"secret {k} leaked in api container logs"
print("[PASS] API log audit passed with zero secret leaks")
PY

echo "=== 8. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S3 PROBLEM IMPORTER, IMMUTABLE TEST BUNDLES & PUBLISH GATE CHECKS PASSED"
