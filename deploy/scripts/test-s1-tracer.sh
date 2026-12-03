#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="s1-tracer-std-$$"
CMP_PROJECT="s1-tracer-cmp-$$"
SANDBOX_BASE_IMAGE="algorithm-platform-judge-sandbox:s0"
ENGINE_BASE_IMAGE="algorithm-platform-judge-engine:s1-$$"
IT_CONTAINER="s1-it-runner-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup() {
  local rc=$?
  set +e
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1
  if [[ -f "$TMP_ROOT/std.env" ]]; then
    docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
      -f "$REPO_ROOT/docker-compose.yml" down -v --remove-orphans >/dev/null 2>&1
  fi
  if [[ -f "$TMP_ROOT/cmp.env" ]]; then
    docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
      -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
      down -v --remove-orphans >/dev/null 2>&1
  fi
  docker image rm -f "$ENGINE_BASE_IMAGE" \
    "${STD_PROJECT}-judge-sandbox" "${STD_PROJECT}-judge-engine" \
    "${CMP_PROJECT}-judge-sandbox" "${CMP_PROJECT}-judge-engine" >/dev/null 2>&1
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

echo "=== 1. Build judge-sandbox image (builder & runtime base) ==="
docker_build_with_proxy \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
  -t "$SANDBOX_BASE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
pass "Built judge-sandbox image"

echo "=== 2. Standalone Go isolation & unit test verification (-race) ==="
if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io' "$REPO_ROOT/services/judge-engine/cmd" "$REPO_ROOT/services/judge-engine/internal" "$REPO_ROOT/services/judge-engine/go.mod"; then
  fail "services/judge-engine references platform or MySQL dependencies"
fi
pass "Verified zero platform/MySQL imports or references in services/judge-engine"

mkdir -p "$TMP_ROOT/out"
run_go_in_container 'go vet ./internal/... ./cmd/... && go test -race -v ./internal/... ./cmd/...'
pass "Standalone Go unit tests passed with -race"

echo "=== 3. Compose config validation (standard & compact presets) ==="
mkdir -p "$TMP_ROOT/testcases"

ENV_FILE="$TMP_ROOT/std.env" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$TMP_ROOT/std.env" "$TMP_ROOT/testcases" <<'PY'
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
cp "$TMP_ROOT/std.env" "$TMP_ROOT/cmp.env"
chmod 600 "$TMP_ROOT/std.env" "$TMP_ROOT/cmp.env"

std_json="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" config --format json)"
cmp_json="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --format json)"

python3 - "$std_json" "$cmp_json" <<'PY'
import json, sys

std = json.loads(sys.argv[1])
cmp_cfg = json.loads(sys.argv[2])

spec1_services = {"judge-sandbox", "redis-mq", "judge-engine"}
internal_fullstack_services = {"mysql", "redis-cache", "api-worker"}
loopback_services = {"api": ("127.0.0.1", 8000), "web": ("127.0.0.1", 3000)}

for name, cfg in [("standard", std), ("compact", cmp_cfg)]:
    services = cfg["services"]
    assert spec1_services <= set(services.keys()), f"{name}: missing Spec 1 services in {set(services)}"
    assert internal_fullstack_services <= set(services.keys()), f"{name}: missing internal full-stack services in {set(services)}"
    assert set(loopback_services) <= set(services.keys()), f"{name}: missing loopback services in {set(services)}"
    networks = cfg["networks"]
    for net in ("judge-mq", "judge-internal"):
        assert networks[net].get("internal") is True, f"{name}: {net} must be internal: true"
    for svc_name, svc in services.items():
        if svc_name in loopback_services:
            host_ip, target = loopback_services[svc_name]
            ports = svc.get("ports") or []
            assert len(ports) == 1, f"{name}/{svc_name}: expected 1 loopback port binding, got {ports}"
            assert ports[0].get("host_ip") == host_ip, f"{name}/{svc_name}: must bind {host_ip} only, got {ports[0]}"
            assert int(ports[0].get("target")) == target, f"{name}/{svc_name}: expected target {target}, got {ports[0]}"
        else:
            assert not svc.get("ports"), f"{name}/{svc_name}: must expose zero host ports"
        logging = svc.get("logging", {})
        assert logging.get("driver") == "json-file"
        assert logging.get("options", {}).get("max-size") == "50m"
        assert str(logging.get("options", {}).get("max-file")) == "5"
    je = services["judge-engine"]
    assert set(je["networks"].keys()) == {"judge-mq", "judge-internal"}, f"{name}: wrong judge-engine networks"
    assert je.get("read_only") is True, f"{name}: judge-engine must be read_only: true"
    assert je.get("cap_drop") == ["ALL"], f"{name}: judge-engine must cap_drop ALL"
    assert "no-new-privileges:true" in je.get("security_opt", []), f"{name}: missing no-new-privileges:true"
    assert "judge_staging_data" in cfg.get("volumes", {}), f"{name}: missing judge_staging_data named volume"

assert float(std["services"]["judge-engine"]["cpus"]) == 0.5
assert int(std["services"]["judge-engine"]["mem_limit"]) == 256 * 1024 * 1024
assert str(std["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"]) == "4"

assert float(cmp_cfg["services"]["judge-engine"]["cpus"]) == 0.25
assert int(cmp_cfg["services"]["judge-engine"]["mem_limit"]) == 192 * 1024 * 1024
assert str(cmp_cfg["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"]) == "2"
print("[PASS] docker compose config validated for standard and compact presets")
PY

echo "=== 4. Build judge-engine image and static integration test binary ==="
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_BASE_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_BASE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

docker tag "$SANDBOX_BASE_IMAGE" "${STD_PROJECT}-judge-sandbox"
docker tag "$SANDBOX_BASE_IMAGE" "${CMP_PROJECT}-judge-sandbox"
docker tag "$ENGINE_BASE_IMAGE" "${STD_PROJECT}-judge-engine"
docker tag "$ENGINE_BASE_IMAGE" "${CMP_PROJECT}-judge-engine"

run_go_in_container 'CGO_ENABLED=0 go test -c -tags=integration -o /out/s1-integration.test ./tests/integration'
pass "Built minimal non-root judge-engine image and static integration contract test binary"

echo "=== 5. Boot real Standard Compose stack & run contract tests ==="
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build redis-mq judge-sandbox judge-engine

std_redis="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q redis-mq)"
std_sandbox="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q judge-sandbox)"
std_engine="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" -f "$REPO_ROOT/docker-compose.yml" ps -q judge-engine)"

wait_healthy "$std_redis" 60
wait_healthy "$std_sandbox" 60
wait_healthy "$std_engine" 60
pass "All Standard preset services (redis-mq, judge-sandbox, judge-engine) reached healthy status"

set -a
# shellcheck source=/dev/null
source "$TMP_ROOT/std.env"
set +a

docker create --name "$IT_CONTAINER" \
  --network "${STD_PROJECT}_judge-mq" \
  -e "JUDGE_REDIS_MQ_ADDR=redis-mq:6379" \
  -e "REDIS_MQ_PASSWORD=$REDIS_MQ_PASSWORD" \
  -e "JUDGE_SANDBOX_GRPC_ADDR=judge-sandbox:5051" \
  -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
  -e "JUDGE_ENGINE_HTTP_URL=http://judge-engine:8080" \
  -v "$TMP_ROOT/out/s1-integration.test:/s1-integration.test:ro" \
  --entrypoint /s1-integration.test \
  debian:bookworm-slim -test.v -test.count=1 >/dev/null
docker network connect "${STD_PROJECT}_judge-internal" "$IT_CONTAINER"
docker start -a "$IT_CONTAINER"
docker rm -f "$IT_CONTAINER" >/dev/null 2>&1
pass "Real-container Go contract tests passed"

echo "=== 6. Verify judge-engine runtime hardening, :ro mount, network isolation & redacted JSON logs ==="
python3 - "$std_engine" "$STD_PROJECT" <<'PY'
import json, subprocess, sys

cid, proj = sys.argv[1:3]
info = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
hc = info["HostConfig"]
assert hc["ReadonlyRootfs"] is True, hc
assert hc["CapDrop"] == ["ALL"], hc["CapDrop"]
assert "no-new-privileges:true" in (hc.get("SecurityOpt") or []), hc.get("SecurityOpt")
assert not hc.get("Privileged"), hc
assert hc["NanoCpus"] == 500_000_000, hc["NanoCpus"]
assert hc["Memory"] == 256 * 1024 * 1024, hc["Memory"]
assert not hc.get("PortBindings"), hc.get("PortBindings")
assert info["Config"]["User"] == "65532:65532", info["Config"]["User"]
assert set(info["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-mq", f"{proj}_judge-internal"}

mounts = {m["Destination"]: m for m in info["Mounts"]}
assert mounts["/data/testcases"]["RW"] is False, mounts["/data/testcases"]
assert mounts["/data/staging"]["RW"] is True, mounts["/data/staging"]
assert mounts["/data/staging"]["Type"] == "volume", mounts["/data/staging"]
print("[PASS] judge-engine HostConfig, non-root user, mounts, and internal networks verified via docker inspect")
PY

ro_out="$(docker run --rm --volumes-from "$std_engine" --user 65532:65532 \
  --entrypoint python3 "$SANDBOX_BASE_IMAGE" -c '
import errno, sys
try:
    with open("/data/testcases/.write-probe", "w") as f:
        f.write("x")
    print("FAIL: write succeeded")
    sys.exit(1)
except OSError as e:
    if e.errno != errno.EROFS:
        print(f"FAIL: expected EROFS, got errno={e.errno}: {e}")
        sys.exit(1)
    print(f"[PASS] /data/testcases:ro rejected write with EROFS ({e})")
')"
[[ "$ro_out" == *"[PASS]"* ]] || fail "judge-engine /data/testcases:ro check failed: $ro_out"
printf '%s\n' "$ro_out"

rw_out="$(docker run --rm --volumes-from "$std_engine" --user 65532:65532 \
  --entrypoint python3 "$SANDBOX_BASE_IMAGE" -c '
import os, pathlib, sys
st = os.stat("/data/staging")
if st.st_uid != 65532 or st.st_gid != 65532:
    print(f"FAIL: /data/staging owner={st.st_uid}:{st.st_gid}, want 65532:65532", file=sys.stderr)
    sys.exit(1)
probe = pathlib.Path("/data/staging/.write-probe")
probe.write_text("ok", encoding="utf-8")
data = probe.read_text(encoding="utf-8")
probe.unlink()
if data != "ok":
    print(f"FAIL: /data/staging probe read back {data!r}", file=sys.stderr)
    sys.exit(1)
print(f"[PASS] /data/staging cold-boot write/delete succeeded as UID 65532:65532 (mode={oct(st.st_mode & 0o777)})")
')"
[[ "$rw_out" == *"[PASS]"* ]] || fail "judge-engine /data/staging cold-boot write check failed: $rw_out"
printf '%s\n' "$rw_out"

net_out="$(docker run --rm --network "container:$std_engine" \
  --entrypoint python3 "$SANDBOX_BASE_IMAGE" -c '
import errno, socket, sys

with open("/proc/net/route", "r", encoding="utf-8") as f:
    rows = [line.strip().split() for line in f if line.strip()][1:]
default_routes = [cols for cols in rows if len(cols) >= 2 and cols[1] == "00000000"]
if default_routes:
    print(f"FAIL: judge-engine has default route(s): {default_routes}", file=sys.stderr)
    sys.exit(1)

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(("1.1.1.1", 443))
    print("FAIL: judge-engine reached public internet", file=sys.stderr)
    sys.exit(1)
except OSError as e:
    if isinstance(e, TimeoutError) or e.errno != errno.ENETUNREACH:
        print(f"FAIL: expected ENETUNREACH, got {type(e).__name__} errno={e.errno}: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"[PASS] judge-engine has no default route and outbound connect failed with ENETUNREACH ({e})")
')"
[[ "$net_out" == *"[PASS]"* ]] || fail "judge-engine network isolation check failed: $net_out"
printf '%s\n' "$net_out"

engine_logs="$(docker logs "$std_engine" 2>&1)"
python3 - "$engine_logs" "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" <<'PY'
import json, sys

logs, redis_pw, sb_tok = sys.argv[1:4]
lines = [l for l in logs.splitlines() if l.strip()]
assert len(lines) >= 2, f"expected structured logs from judge-engine, got {len(lines)} lines"
assert redis_pw not in logs, "REDIS_MQ_PASSWORD leaked in judge-engine logs"
assert sb_tok not in logs, "JUDGE_SANDBOX_AUTH_TOKEN leaked in judge-engine logs"
assert "deep_sum" not in logs and "std::cin >> a >> b" not in logs, "user source_code leaked in judge-engine logs"

saw_job = False
for l in lines:
    rec = json.loads(l)
    for k in ("ts", "level", "service", "msg"):
        assert k in rec, f"missing field {k} in log line: {rec}"
    assert rec["service"] == "judge-engine", rec
    if rec.get("msg") == "job completed":
        for k in ("job_id", "caller_id", "job_type", "language", "verdict", "latency_ms"):
            assert k in rec, f"missing job field {k} in {rec}"
        saw_job = True

assert saw_job, "did not find any 'job completed' structured log entry"
print(f"[PASS] Verified {len(lines)} redacted single-line JSON log entries from judge-engine")
PY

echo "=== 7. Verify Compact Compose preset boot & judge-engine limits ==="
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" up -d --no-build redis-mq judge-sandbox judge-engine

cmp_redis="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q redis-mq)"
cmp_sandbox="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q judge-sandbox)"
cmp_engine="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q judge-engine)"

wait_healthy "$cmp_redis" 60
wait_healthy "$cmp_sandbox" 60
wait_healthy "$cmp_engine" 60

python3 - "$cmp_engine" <<'PY'
import json, subprocess, sys
info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]]))[0]
hc = info["HostConfig"]
assert hc["NanoCpus"] == 250_000_000, hc["NanoCpus"]
assert hc["Memory"] == 192 * 1024 * 1024, hc["Memory"]
assert "JUDGE_SLOTS=2" in info["Config"]["Env"], info["Config"]["Env"]
print("[PASS] Compact preset judge-engine limits (0.25 CPU / 192 MiB / JUDGE_SLOTS=2) verified")
PY

echo ""
echo "=== ALL S1 TRACER BULLET VERIFICATION CHECKS PASSED ==="
