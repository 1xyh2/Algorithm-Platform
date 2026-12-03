#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

PROJECT="s1-t26-$$"
SANDBOX_BASE_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_BASE_IMAGE="algorithm-platform-judge-engine:s1-t26-$$"
IT_CONTAINER="s1-t26-it-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup() {
  local rc=$?
  set +e
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1
  if [[ -f "$TMP_ROOT/test.env" && -f "$TMP_ROOT/compose.override.yml" ]]; then
    docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" \
      -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" \
      down -v --remove-orphans >/dev/null 2>&1
  fi
  docker image rm -f "$ENGINE_BASE_IMAGE" \
    "${PROJECT}-judge-sandbox" "${PROJECT}-judge-engine" >/dev/null 2>&1
  rm -rf "$TMP_ROOT"
  exit "$rc"
}
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

wait_healthy() {
  local container="$1"
  local timeout="${2:-60}"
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

run_go_in_container() {
  local proxy_args=()
  [[ -n "${HTTP_PROXY:-}" ]] && proxy_args+=(-e "HTTP_PROXY=$HTTP_PROXY")
  [[ -n "${HTTPS_PROXY:-}" ]] && proxy_args+=(-e "HTTPS_PROXY=$HTTPS_PROXY")
  [[ -n "${NO_PROXY:-}" ]] && proxy_args+=(-e "NO_PROXY=$NO_PROXY")
  [[ -n "${http_proxy:-}" ]] && proxy_args+=(-e "http_proxy=$http_proxy")
  [[ -n "${https_proxy:-}" ]] && proxy_args+=(-e "https_proxy=$https_proxy")
  [[ -n "${no_proxy:-}" ]] && proxy_args+=(-e "no_proxy=$no_proxy")

  mkdir -p "$TMP_ROOT/gopath" "$TMP_ROOT/gocache"
  docker run --rm --network=host \
    "${proxy_args[@]}" \
    -e GOPATH=/cache/gopath \
    -e GOCACHE=/cache/gocache \
    -v "$TMP_ROOT/gopath:/cache/gopath" \
    -v "$TMP_ROOT/gocache:/cache/gocache" \
    -v "$REPO_ROOT/services/judge-engine:/src:ro" \
    -v "$TMP_ROOT/out:/out" \
    -w /src \
    --entrypoint bash \
    "$SANDBOX_BASE_IMAGE" -c "$1"
}

run_it_binary() {
  local extra_env=("$@")
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1 || true
  docker create --name "$IT_CONTAINER" \
    --network "${PROJECT}_judge-mq" \
    -e "JUDGE_REDIS_MQ_ADDR=redis-mq:6379" \
    -e "REDIS_MQ_PASSWORD=$REDIS_MQ_PASSWORD" \
    -e "JUDGE_SANDBOX_GRPC_ADDR=judge-sandbox:5051" \
    -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
    -e "JUDGE_ENGINE_HTTP_URL=http://judge-engine:8080" \
    -e "JUDGE_LEASE_RENEW_INTERVAL=1s" \
    -e "JUDGE_RECOVERY_INTERVAL=1s" \
    -e "JUDGE_RECOVERY_MIN_IDLE=3s" \
    ${extra_env[@]+"${extra_env[@]}"} \
    -v "$TMP_ROOT/out/s1-scheduler-integration.test:/s1-integration.test:ro" \
    --entrypoint /s1-integration.test \
    debian:bookworm-slim "${IT_TEST_ARGS[@]}" >/dev/null
  docker network connect "${PROJECT}_judge-internal" "$IT_CONTAINER"
  local rc=0
  docker start -a "$IT_CONTAINER" || rc=$?
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1 || true
  return "$rc"
}

echo "=== 1. Ensure judge-sandbox image is built ==="
docker_build_with_proxy \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
  -t "$SANDBOX_BASE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
pass "judge-sandbox image ready"

echo "=== 2. Run Go vet and unit tests with -race ==="
mkdir -p "$TMP_ROOT/out"
run_go_in_container 'go vet ./internal/... ./cmd/... && go test -race -v ./internal/... ./cmd/...'
pass "Go unit tests passed with -race"

echo "=== 3. Build judge-engine image and static integration test binary ==="
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_BASE_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_BASE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

docker tag "$SANDBOX_BASE_IMAGE" "${PROJECT}-judge-sandbox"
docker tag "$ENGINE_BASE_IMAGE" "${PROJECT}-judge-engine"

run_go_in_container 'CGO_ENABLED=0 go test -c -tags=integration -o /out/s1-scheduler-integration.test ./tests/integration'
pass "Built judge-engine image and static integration test binary"

echo "=== 4. Boot isolated Compose stack ($PROJECT) with fast recovery/lease test override ==="
mkdir -p "$TMP_ROOT/testcases"
ENV_FILE="$TMP_ROOT/test.env" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$TMP_ROOT/test.env" "$TMP_ROOT/testcases" <<'PY'
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
tc_dir = sys.argv[2].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
lines = env_path.read_text(encoding="utf-8").splitlines()
out = [f'JUDGE_TESTCASES_DIR="{tc_dir}"' if l.startswith("JUDGE_TESTCASES_DIR=") else l for l in lines]
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
chmod 600 "$TMP_ROOT/test.env"

cat >"$TMP_ROOT/compose.override.yml" <<'YAML'
services:
  judge-engine:
    restart: "no"
    stop_grace_period: 25s
    environment:
      JUDGE_SLOTS: 4
      JUDGE_LEASE_RENEW_INTERVAL: 1s
      JUDGE_RECOVERY_INTERVAL: 1s
      JUDGE_RECOVERY_MIN_IDLE: 3s
      JUDGE_SHUTDOWN_DRAIN_TIMEOUT: 15s
YAML

docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" up -d --no-build redis-mq judge-sandbox judge-engine

redis_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q redis-mq)"
sandbox_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-sandbox)"
engine_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/compose.override.yml" ps -q judge-engine)"

wait_healthy "$redis_cid" 60
wait_healthy "$sandbox_cid" 60
wait_healthy "$engine_cid" 60
pass "All stack services reached healthy status under project $PROJECT"

set -a
# shellcheck source=/dev/null
source "$TMP_ROOT/test.env"
set +a

echo "=== 5. Run real-container scheduler contract tests ==="
IT_TEST_ARGS=(-test.v -test.count=1 -test.run '^TestScheduler_(RedisRenewLease|ReservedFastSlot|LowLaneConcurrency|LeaseRenewal|AutoClaim|PoisonJob)')
it_out="$(run_it_binary 2>&1)" || { printf '%s\n' "$it_out" >&2; fail "Scheduler contract tests failed"; }
printf '%s\n' "$it_out"
if printf '%s\n' "$it_out" | grep -q -- '--- SKIP:'; then
  fail "Unexpected skipped scheduler contract test"
fi
pass "All 6 real-container scheduler contract tests passed"

echo "=== 6. Verify graceful SIGTERM drain finishes in-flight job, XACKs, and leaks 0 fileIDs ==="
drain_job_id="s1-t26-drain-$$"
drain_reply_to="judge:results:${drain_job_id}"

IT_TEST_ARGS=(-test.v -test.count=1 -test.run '^TestScheduler_GracefulShutdownDrainPhase$')
run_it_binary \
  -e "JUDGE_DRAIN_TEST_PHASE=enqueue" \
  -e "JUDGE_DRAIN_JOB_ID=$drain_job_id" \
  -e "JUDGE_DRAIN_REPLY_TO=$drain_reply_to"

docker kill --signal=SIGTERM "$engine_cid" >/dev/null
exit_code="$(docker wait "$engine_cid")"
if [[ "$exit_code" != "0" ]]; then
  docker logs "$engine_cid" >&2 || true
  fail "judge-engine exited with code $exit_code after SIGTERM (expected 0)"
fi

run_it_binary \
  -e "JUDGE_DRAIN_TEST_PHASE=verify" \
  -e "JUDGE_DRAIN_JOB_ID=$drain_job_id" \
  -e "JUDGE_DRAIN_REPLY_TO=$drain_reply_to"

engine_logs="$(docker logs "$engine_cid" 2>&1)"
python3 - "$engine_logs" <<'PY'
import json, sys
logs = sys.argv[1]
msgs = [json.loads(line).get("msg", "") for line in logs.splitlines() if line.strip()]
for expected in ("shutdown signal received", "scheduler draining in-flight jobs", "judge-engine stopped cleanly"):
    assert expected in msgs, f"missing expected shutdown log {expected!r} in {msgs[-15:]}"
print("[PASS] Verified graceful shutdown drain logs and clean exit code 0")
PY
pass "Graceful SIGTERM drain finished in-flight job, XACKed it, and left 0 leaked fileIDs"

echo ""
echo "=== ALL S1 SCHEDULER, RECOVERY, DLQ & SHUTDOWN TESTS PASSED ==="
