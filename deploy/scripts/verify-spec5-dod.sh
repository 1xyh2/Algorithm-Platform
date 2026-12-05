#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../.."
source "$SCRIPT_DIR/lib/dod-docker.sh"

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

mode=full
case "$#:${1:-}" in
  0:) ;;
  1:--infrastructure-only) mode=infrastructure ;;
  *) fail "Usage: $0 [--infrastructure-only]" ;;
esac

suites=(s8-teaching-board s8-whiteboard s9-templates-discussions phase3-dod-regression)
if [[ $mode == full ]]; then
  node --experimental-strip-types --input-type=module <<'JS'
import { PLATFORM_FEATURE_FLAGS } from "./apps/web/src/lib/feature-flags.ts";
const flags = Object.entries(PLATFORM_FEATURE_FLAGS);
const disabled = flags.filter(([, enabled]) => enabled !== true);
if (flags.length !== 9 || disabled.length) {
  throw Error(`Expected nine enabled platform features, found ${flags.length} flags, disabled: ${disabled.map(([key]) => key)}`);
}
JS
  for suite in "${suites[@]}"; do
    [[ -s tests/e2e/$suite.spec.ts ]] || fail "Missing Playwright suite $suite"
  done
fi

if grep -rnEi 'apps/(api|web)|go-sql-driver/mysql|gorm\.io|database/sql|pymysql|sqlalchemy|\bmysql\b' \
    services/judge-engine/{cmd,internal,tests,go.mod,Dockerfile,Dockerfile.sandbox}; then
  fail "Found a judge-engine dependency on platform code or MySQL"
else
  [[ $? == 1 ]] || fail "Could not inspect judge-engine sources"
fi

# Compose gives exported variables precedence over --env-file. Use this run's
# generated credentials, storage and service URLs even inside a deployment shell.
while read -r key; do unset "$key"; done < <(sed -nE 's/^([A-Z_][A-Z0-9_]*)=.*/\1/p' .env.example)
unset COMPOSE_PROFILES
mkdir -p tmp
TMPDIR="$(mktemp -d "$PWD/tmp/spec5-XXXXXXXX")"
export TMPDIR
run_id="${TMPDIR##*/}"
run_id="${run_id,,}"
compose=()
built_images=()
cleanup() {
  local rc=$?
  trap - EXIT
  if (( ${#compose[@]} )); then "${compose[@]}" down -v --remove-orphans || rc=1; fi
  if (( ${#built_images[@]} )); then docker image rm "${built_images[@]}" >/dev/null || rc=1; fi
  rm -r "$TMPDIR"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Prebuilt overrides must contain the corresponding code from the checkout under test.
build_image() {
  local target=$1 override=$2
  shift 2
  local image="algorithm-platform-${target,,}:$run_id"
  if [[ -n $override ]]; then
    docker tag "$override" "$image"
  else
    docker_build_with_proxy -t "$image" "$@"
  fi
  built_images+=("$image")
  printf -v "$target" '%s' "$image"
}

build_image API_IMAGE "${SPEC5_API_IMAGE:-}" --target runtime apps/api
build_image WEB_IMAGE "${SPEC5_WEB_IMAGE:-}" apps/web
build_image BACKUP_IMAGE "${SPEC5_BACKUP_IMAGE:-}" deploy/backup
build_image SANDBOX_IMAGE "${S1_SANDBOX_IMAGE:-}" -f services/judge-engine/Dockerfile.sandbox services/judge-engine
build_image ENGINE_IMAGE "${SPEC5_ENGINE_IMAGE:-}" --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_IMAGE}" services/judge-engine
export API_IMAGE WEB_IMAGE BACKUP_IMAGE

dc() { "${compose[@]}" "$@"; }
sql() {
  dc exec -T mysql sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -N -B -u root "$MYSQL_DATABASE" -e "$1"' sh "$1"
}
api_run() { dc run --rm --no-deps -T api "$@"; }
seed_rows() {
  sql 'SELECT * FROM users ORDER BY id; SELECT * FROM topic_tags ORDER BY id'
}

check_migration() {
  local table_count="SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE' AND table_name <> 'alembic_version'"
  [[ $(sql "$table_count") == 0 ]] || fail "$preset database must start empty"
  local heads
  heads="$(api_run alembic heads)"
  [[ $heads == '20261206_0016 (head)' ]] || fail "Unexpected Alembic heads: $heads"
  if [[ $preset == standard ]]; then
    api_run alembic upgrade 20261205_0014
    [[ $(sql "$table_count") == 34 ]] || fail "Expected 34 business tables at 0014"
    api_run python -m app.cli seed
    [[ $(sql 'SELECT COUNT(*) FROM users WHERE role="super_admin"') == 1 ]] || fail "Missing 0014 bootstrap admin"
    [[ $(sql 'SELECT COUNT(*) FROM topic_tags') -gt 0 ]] || fail "Missing 0014 topic tags"
    seed_rows >"$TMPDIR/legacy.rows"
    sql 'SHOW CREATE TABLE submissions' >"$TMPDIR/submissions.ddl"
  fi
  sql "SET GLOBAL log_output='TABLE'; SET GLOBAL general_log=ON"
  api_run alembic upgrade head
  sql 'SET GLOBAL general_log=OFF'
  [[ $(sql "SELECT COUNT(*) FROM mysql.general_log WHERE LOWER(REPLACE(CONVERT(argument USING utf8mb4), CHAR(96), '')) REGEXP '^[[:space:]]*alter[[:space:]]+table[[:space:]]+([^[:space:]]+[.])?submissions([[:space:]]|$)'") == 0 ]] || fail "Migration altered submissions"
  if [[ $preset == standard ]]; then
    sql 'SHOW CREATE TABLE submissions' | diff "$TMPDIR/submissions.ddl" -
    seed_rows | cmp "$TMPDIR/legacy.rows" - || fail "Migration changed seeded rows"
  fi
  [[ $(sql "$table_count") == 44 ]] || fail "Expected 44 business tables"
  [[ $(sql 'SELECT version_num FROM alembic_version') == 20261206_0016 ]] || fail "Unexpected database revision"
  [[ $(sql 'SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=DATABASE()') == 0 ]] || fail "Found SQL triggers"
  api_run python -m app.cli seed
  seed_rows >"$TMPDIR/seed.rows"
  api_run python -m app.cli seed
  seed_rows | cmp "$TMPDIR/seed.rows" - || fail "Second seed changed rows"
  pass "$preset migration, 44 business tables, zero triggers, single head and repeatable seed"
}

# Docker allocates the published ports. All writable mounts belong to this project.
export API_HOST_PORT=0 WEB_HOST_PORT=0 NGINX_LISTEN_ADDR=127.0.0.1 NGINX_HTTP_PORT=0
export APP_ENV=test COOKIE_SECURE=false
cat >"$TMPDIR/images.yml" <<EOF
services:
  judge-engine:
    image: $ENGINE_IMAGE
  judge-sandbox:
    image: $SANDBOX_IMAGE
EOF

for preset in standard compact; do
  project="$run_id-$preset"
  env_file="$TMPDIR/$preset.env"
  ENV_FILE="$env_file" ENV_EXAMPLE_FILE="$PWD/.env.example" "$SCRIPT_DIR/init-env.sh"
  compose=(docker compose -p "$project" --env-file "$env_file" --profile proxy -f docker-compose.yml)
  if [[ $preset == compact ]]; then compose+=(-f compose.compact.yml); fi
  compose+=(-f "$TMPDIR/images.yml")
  dc up -d --no-build --wait mysql
  check_migration
  dc up -d --no-build --no-deps nginx
  APP_BASE_URL="http://$(dc port nginx 80)"
  export APP_BASE_URL
  dc up -d --no-build --wait --wait-timeout 240
  check_four_tier_isolation "$preset" "$project" "$(dc ps -q judge-sandbox)" "$(dc ps -q judge-engine)" "$(dc ps -q mysql)"

  fixture="$(dc exec -T api python - < "$SCRIPT_DIR/lib/seed-teaching-board.py")"
  read -r student_id problem_code <<<"${fixture##*$'\n'}"
  class_id="$(sql "SELECT id FROM classes WHERE name='OI Live Class A'")"
  dc exec -T api python - "$class_id" "$problem_code" < "$SCRIPT_DIR/lib/check-spec5-proxy.py"
  dc exec -T backup /usr/local/bin/run-backup.sh --once
  "$SCRIPT_DIR/verify-backup.sh" --repo-volume "${project}_backups_data" --env-file "$env_file" \
    --backup-image "$BACKUP_IMAGE" --sample-bundles 0 | tee "$TMPDIR/restore.log"
  grep -Eq '^\[PASS\] Verified restored core table row counts: .*total_tables=44$' "$TMPDIR/restore.log" || fail "$preset restore must contain 44 tables"
  pass "$preset proxy, authenticated WebSocket and 44-table restore"

  if [[ $preset == standard && $mode == full ]]; then
    export E2E_BASE_URL="$APP_BASE_URL" E2E_LIVE_STU1_ID="$student_id" E2E_LIVE_PROBLEM_CODE="$problem_code"
    E2E_SUPER_ADMIN_PASSWORD="$(sed -n 's/^BOOTSTRAP_SUPER_ADMIN_PASSWORD=//p' "$env_file")"
    export E2E_SUPER_ADMIN_PASSWORD
    (
      cd tests/e2e
      npm ci
      for suite in "${suites[@]}"; do
        npx --no-install playwright test "$suite.spec.ts" --output="$TMPDIR/playwright"
      done
    )
  fi
  dc down -v --remove-orphans
  compose=()
done
pass "Spec 5 $mode gate"
