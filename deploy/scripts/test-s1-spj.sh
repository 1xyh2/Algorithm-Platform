#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

PROJECT="s1-t27-$$"
SANDBOX_BASE_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_IMAGE="algorithm-platform-judge-engine:${PROJECT}"
IT_CONTAINER="s1-t27-it-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup() {
  local rc=$?
  set +e
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1
  if [[ -f "$TMP_ROOT/test.env" ]]; then
    docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" \
      -f "$REPO_ROOT/docker-compose.yml" down -v --remove-orphans >/dev/null 2>&1
  fi
  docker image rm -f "$ENGINE_IMAGE" \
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

echo "=== 1. Ensure judge-sandbox base image ==="
if ! docker image inspect "$SANDBOX_BASE_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy \
    -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
    -t "$SANDBOX_BASE_IMAGE" \
    "$REPO_ROOT/services/judge-engine"
fi
pass "judge-sandbox base image ready"

echo "=== 2. Standalone Go unit tests (-race) & isolation check ==="
if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io' \
  "$REPO_ROOT/services/judge-engine/cmd" \
  "$REPO_ROOT/services/judge-engine/internal" \
  "$REPO_ROOT/services/judge-engine/go.mod"; then
  fail "services/judge-engine references platform or MySQL dependencies"
fi

mkdir -p "$TMP_ROOT/out"
run_go_in_container 'go vet ./internal/... ./cmd/... && go test -race -v ./internal/... ./cmd/...'
pass "Go vet and unit tests (-race) passed"

echo "=== 3. Build judge-engine image and static integration test binary ==="
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_BASE_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

docker tag "$SANDBOX_BASE_IMAGE" "${PROJECT}-judge-sandbox"
docker tag "$ENGINE_IMAGE" "${PROJECT}-judge-engine"

run_go_in_container 'CGO_ENABLED=0 go test -c -tags=integration -o /out/s1-integration.test ./tests/integration'
pass "Built judge-engine image and static integration binary"

echo "=== 4. Boot isolated Compose stack ($PROJECT) ==="
mkdir -p "$TMP_ROOT/testcases"
chmod 0755 "$TMP_ROOT" "$TMP_ROOT/testcases"

ENV_FILE="$TMP_ROOT/test.env" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$TMP_ROOT/test.env" "$TMP_ROOT/testcases" <<'PY'
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
def esc(p: str) -> str:
    return p.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
tc_dir = esc(sys.argv[2])
lines = env_path.read_text(encoding="utf-8").splitlines()
out = []
for line in lines:
    if line.startswith("JUDGE_TESTCASES_DIR="):
        out.append(f'JUDGE_TESTCASES_DIR="{tc_dir}"')
    else:
        out.append(line)
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
chmod 600 "$TMP_ROOT/test.env"

docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build redis-mq judge-sandbox judge-engine

redis_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" ps -q redis-mq)"
sandbox_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" ps -q judge-sandbox)"
engine_cid="$(docker compose -p "$PROJECT" --env-file "$TMP_ROOT/test.env" -f "$REPO_ROOT/docker-compose.yml" ps -q judge-engine)"

wait_healthy "$redis_cid" 60
wait_healthy "$sandbox_cid" 60
wait_healthy "$engine_cid" 60
pass "Compose stack $PROJECT healthy"

echo "=== 5. Run real-container SPJ, submission & custom_run contract tests ==="
set -a
# shellcheck source=/dev/null
source "$TMP_ROOT/test.env"
set +a

docker create --name "$IT_CONTAINER" \
  --network "${PROJECT}_judge-mq" \
  -e "JUDGE_REDIS_MQ_ADDR=redis-mq:6379" \
  -e "REDIS_MQ_PASSWORD=$REDIS_MQ_PASSWORD" \
  -e "JUDGE_SANDBOX_GRPC_ADDR=judge-sandbox:5051" \
  -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
  -e "JUDGE_ENGINE_HTTP_URL=http://judge-engine:8080" \
  -e "JUDGE_TESTCASES_DIR=/data/testcases" \
  -v "$TMP_ROOT/testcases:/data/testcases:rw" \
  -v "$TMP_ROOT/out/s1-integration.test:/s1-integration.test:ro" \
  --entrypoint /s1-integration.test \
  debian:bookworm-slim -test.v -test.count=1 >/dev/null
docker network connect "${PROJECT}_judge-internal" "$IT_CONTAINER"
docker start -a "$IT_CONTAINER"
docker rm -f "$IT_CONTAINER" >/dev/null 2>&1
pass "All real-container SPJ & submission integration tests passed"

echo ""
echo "=== ALL S1 SPECIAL JUDGE (SPJ) CHECKS PASSED ==="
