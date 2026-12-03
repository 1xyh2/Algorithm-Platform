#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="s0-smoke-std-$$"
CMP_PROJECT="s0-smoke-compact-$$"
PROBE_IMAGE="algorithm-platform-s0-probe:$$"
SANDBOX_BASE_IMAGE="algorithm-platform-judge-sandbox:s0"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup() {
  local rc=$?
  set +e
  if [[ -f "$TMP_ROOT/std.env" ]]; then
    docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
      -f "$REPO_ROOT/docker-compose.yml" down -v --remove-orphans >/dev/null 2>&1
  fi
  if [[ -f "$TMP_ROOT/cmp.env" ]]; then
    docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
      -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" \
      down -v --remove-orphans >/dev/null 2>&1
  fi
  docker image rm -f "$PROBE_IMAGE" \
    "${STD_PROJECT}-judge-sandbox" "${CMP_PROJECT}-judge-sandbox" >/dev/null 2>&1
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

echo "=== 1. Preflight check (host + simulated negative cases) ==="
"$REPO_ROOT/deploy/scripts/preflight-check.sh"

if PREFLIGHT_UNAME_R="5.18.9" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed on kernel 5.18.9"
fi
pass "preflight-check.sh fails on kernel < 5.19"

warn_out="$(PREFLIGHT_UNAME_R="5.19.0" "$REPO_ROOT/deploy/scripts/preflight-check.sh")"
[[ "$warn_out" == *"[WARN]"* ]] || fail "preflight-check.sh missing warning for kernel 5.19.0"
pass "preflight-check.sh warns on kernel 5.19 (< 6.1) and exits 0"

mkdir -p "$TMP_ROOT/cg-empty"
if PREFLIGHT_CGROUP_ROOT="$TMP_ROOT/cg-empty" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed without cgroup.controllers"
fi
pass "preflight-check.sh fails when cgroup v2 hierarchy is absent"

# cpuset must not substring-match cpu.
mkdir -p "$TMP_ROOT/cg-nocpu/system.slice"
printf 'cpuset io memory\n' > "$TMP_ROOT/cg-nocpu/cgroup.controllers"
printf 'max\n' > "$TMP_ROOT/cg-nocpu/system.slice/memory.swap.max"
if PREFLIGHT_CGROUP_ROOT="$TMP_ROOT/cg-nocpu" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed with missing cpu/pids controllers"
fi
pass "preflight-check.sh fails when required controllers are missing"

mkdir -p "$TMP_ROOT/cg-noswap/system.slice"
printf 'cpuset cpu io memory pids\n' > "$TMP_ROOT/cg-noswap/cgroup.controllers"
if PREFLIGHT_CGROUP_ROOT="$TMP_ROOT/cg-noswap" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed without memory.swap.max"
fi
pass "preflight-check.sh fails when memory.swap.max is missing"

printf 'max\n' > "$TMP_ROOT/cg-noswap/system.slice/memory.swap.max"
chmod 444 "$TMP_ROOT/cg-noswap/system.slice/memory.swap.max"
if PREFLIGHT_CGROUP_ROOT="$TMP_ROOT/cg-noswap" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed on read-only (0444) memory.swap.max"
fi
pass "preflight-check.sh fails when memory.swap.max is read-only (0444)"

chmod 644 "$TMP_ROOT/cg-noswap/system.slice/memory.swap.max"
PREFLIGHT_CGROUP_ROOT="$TMP_ROOT/cg-noswap" "$REPO_ROOT/deploy/scripts/preflight-check.sh" >/dev/null
pass "preflight-check.sh accepts writable child cgroup memory.swap.max"

echo "=== 2. init-env.sh permissions, credentials, and idempotency ==="
TEST_ENV="$TMP_ROOT/init-test.env"
ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

mode="$(stat -c '%a' "$TEST_ENV")"
[[ "$mode" == "600" ]] || fail "init-env.sh expected mode 600, got $mode"
grep -qE '^REDIS_MQ_PASSWORD=[0-9a-f]{64}$' "$TEST_ENV" || fail "weak or missing REDIS_MQ_PASSWORD"
grep -qE '^JUDGE_SANDBOX_AUTH_TOKEN=[0-9a-f]{64}$' "$TEST_ENV" || fail "weak or missing JUDGE_SANDBOX_AUTH_TOKEN"

cp "$TEST_ENV" "$TMP_ROOT/init-test.env.snap"
ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
diff -u "$TMP_ROOT/init-test.env.snap" "$TEST_ENV" || fail "init-env.sh was not idempotent on rerun"
pass "init-env.sh generates 0600 strong credentials and is idempotent"

ENV_FILE="$TEST_ENV" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" --force >/dev/null
if diff -q "$TMP_ROOT/init-test.env.snap" "$TEST_ENV" >/dev/null; then
  fail "init-env.sh --force did not regenerate secrets"
fi
[[ "$(stat -c '%a' "$TEST_ENV")" == "600" ]] || fail "init-env.sh --force lost mode 600"
pass "init-env.sh --force rotates credentials while preserving mode 600"

echo "=== 3. Compose config validation (standard & compact presets) ==="
mkdir -p "$TMP_ROOT/testcases/smoke"
printf '42 57\n' > "$TMP_ROOT/testcases/smoke/sample.in"

ENV_FILE="$TMP_ROOT/std.env" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
python3 - "$TMP_ROOT/std.env" "$TMP_ROOT/testcases" <<'PY'
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
tc_dir = sys.argv[2].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
lines = env_path.read_text(encoding="utf-8").splitlines()
out = [
    f'JUDGE_TESTCASES_DIR="{tc_dir}"' if line.startswith("JUDGE_TESTCASES_DIR=") else line
    for line in lines
]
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
        assert networks[net].get("internal") is True, f"{name}: network {net} must be internal: true"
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
        assert logging.get("driver") == "json-file", f"{name}/{svc_name}: expected json-file log driver"
        opts = logging.get("options", {})
        assert opts.get("max-size") == "50m", f"{name}/{svc_name}: expected max-size 50m"
        assert str(opts.get("max-file")) == "5", f"{name}/{svc_name}: expected max-file 5"
    assert set(services["judge-sandbox"]["networks"].keys()) == {"judge-internal"}, f"{name}: judge-sandbox must attach exclusively to judge-internal"
    assert set(services["redis-mq"]["networks"].keys()) == {"judge-mq"}, f"{name}: redis-mq must attach exclusively to judge-mq"

assert "-parallelism=4" in std["services"]["judge-sandbox"]["command"]
assert "-parallelism=2" in cmp_cfg["services"]["judge-sandbox"]["command"]
assert "384m" in std["services"]["redis-mq"]["command"]
assert "192m" in cmp_cfg["services"]["redis-mq"]["command"]
print("[PASS] docker compose config verified for both standard and compact presets")
PY

echo "=== 4. Build sandbox image & gRPC probe ==="
docker_build_with_proxy \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
  -t "$SANDBOX_BASE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"
docker tag "$SANDBOX_BASE_IMAGE" "${STD_PROJECT}-judge-sandbox"
docker tag "$SANDBOX_BASE_IMAGE" "${CMP_PROJECT}-judge-sandbox"

docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=$SANDBOX_BASE_IMAGE" \
  -f "$REPO_ROOT/deploy/scripts/s0-probe/Dockerfile" \
  -t "$PROBE_IMAGE" \
  "$REPO_ROOT/deploy/scripts/s0-probe"
pass "Built judge-sandbox image and static Go gRPC probe"

if docker run --rm --entrypoint bash \
  --mount type=bind,source=/sys/fs/cgroup,target=/mnt/cg,readonly \
  -v "$REPO_ROOT/deploy/scripts/preflight-check.sh:/tmp/preflight-check.sh:ro" \
  -e PREFLIGHT_CGROUP_ROOT=/mnt/cg \
  "$SANDBOX_BASE_IMAGE" /tmp/preflight-check.sh >/dev/null 2>&1; then
  fail "preflight-check.sh unexpectedly passed on a real read-only cgroup2 bind mount"
fi
pass "preflight-check.sh fails on real read-only cgroup2 bind mount"

echo "=== 5. Standard preset real-container verification ==="
docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build judge-sandbox redis-mq

std_redis="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" ps -q redis-mq)"
std_sandbox="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/std.env" \
  -f "$REPO_ROOT/docker-compose.yml" ps -q judge-sandbox)"

wait_healthy "$std_redis" 60
wait_healthy "$std_sandbox" 60
pass "Standard preset containers booted and reached healthy status"

set -a
# shellcheck source=/dev/null
source "$TMP_ROOT/std.env"
set +a

unauth_out="$(docker exec "$std_redis" redis-cli PING 2>&1 || true)"
[[ "$unauth_out" == *"NOAUTH"* ]] || fail "redis-mq did not reject unauthenticated PING: $unauth_out"
auth_pong="$(docker exec "$std_redis" redis-cli --no-auth-warning -a "$REDIS_MQ_PASSWORD" PING)"
[[ "$auth_pong" == "PONG" ]] || fail "redis-mq authenticated PING failed: $auth_pong"

check_redis_cfg() {
  local container="$1"
  local pw="$2"
  local key="$3"
  local expected="$4"
  local actual
  actual="$(docker exec "$container" redis-cli --no-auth-warning -a "$pw" CONFIG GET "$key" | tail -n 1)"
  [[ "$actual" == "$expected" ]] || fail "redis-mq $key expected '$expected', got '$actual'"
}

check_redis_cfg "$std_redis" "$REDIS_MQ_PASSWORD" maxmemory-policy noeviction
check_redis_cfg "$std_redis" "$REDIS_MQ_PASSWORD" appendonly yes
check_redis_cfg "$std_redis" "$REDIS_MQ_PASSWORD" appendfsync everysec
check_redis_cfg "$std_redis" "$REDIS_MQ_PASSWORD" aof-use-rdb-preamble yes
check_redis_cfg "$std_redis" "$REDIS_MQ_PASSWORD" maxmemory 384000000
pass "Standard redis-mq enforces auth, noeviction, AOF everysec, RDB preamble, and 384m maxmemory"

python3 - "$std_sandbox" "$std_redis" "$STD_PROJECT" <<'PY'
import json, subprocess, sys

sb_id, rd_id, proj = sys.argv[1:4]
sb = json.loads(subprocess.check_output(["docker", "inspect", sb_id]))[0]
rd = json.loads(subprocess.check_output(["docker", "inspect", rd_id]))[0]

assert sb["HostConfig"]["Privileged"] is True
assert sb["HostConfig"]["NanoCpus"] == 4_000_000_000, sb["HostConfig"]["NanoCpus"]
assert sb["HostConfig"]["Memory"] == 4608 * 1024 * 1024, sb["HostConfig"]["Memory"]
assert sb["HostConfig"]["MemorySwap"] == 4608 * 1024 * 1024, sb["HostConfig"]["MemorySwap"]
assert sb["HostConfig"]["ShmSize"] == 1024 * 1024 * 1024, sb["HostConfig"]["ShmSize"]
assert sb["HostConfig"]["PidsLimit"] == 512, sb["HostConfig"]["PidsLimit"]
assert not sb["HostConfig"]["PortBindings"], sb["HostConfig"]["PortBindings"]
assert set(sb["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-internal"}

tc_mounts = [m for m in sb["Mounts"] if m["Destination"] == "/data/testcases"]
assert len(tc_mounts) == 1 and tc_mounts[0]["RW"] is False, tc_mounts

assert rd["HostConfig"]["NanoCpus"] == 500_000_000, rd["HostConfig"]["NanoCpus"]
assert rd["HostConfig"]["Memory"] == 512 * 1024 * 1024, rd["HostConfig"]["Memory"]
assert not rd["HostConfig"]["PortBindings"], rd["HostConfig"]["PortBindings"]
assert set(rd["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-mq"}
print("[PASS] Standard preset HostConfig caps, networks, and :ro testcase mount verified via docker inspect")
PY

sb_logs="$(docker logs "$std_sandbox" 2>&1)"
grep -q "NoFallback:true" <<< "$sb_logs" || { printf '%s\n' "$sb_logs" >&2; fail "judge-sandbox missing NoFallback:true in startup config"; }
grep -q "creating nesting api cgroup" <<< "$sb_logs" || { printf '%s\n' "$sb_logs" >&2; fail "judge-sandbox did not initialize cgroup v2 nesting"; }
if grep -qiE "rlimit|rusage|fallback to r" <<< "$sb_logs"; then
  printf '%s\n' "$sb_logs" >&2
  fail "judge-sandbox degraded to rlimit/rusage despite -no-fallback"
fi
sb_cfg="$(docker exec "$std_sandbox" python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:5050/config', timeout=3).read().decode())")"
python3 - "$sb_cfg" <<'PY'
import json, sys
cfg = json.loads(sys.argv[1])
rc = cfg.get("runnerConfig", {})
assert rc.get("cgroupType") == 2, rc
assert rc.get("memorySwapLimitEnabled") is True, rc
assert rc.get("seccomp") is True, rc
controllers = set(rc.get("cgroupControllers", []))
assert {"cpu", "memory", "pids"} <= controllers, controllers
print(f"[PASS] judge-sandbox /config verified cgroup v2, swap limit, seccomp, and controllers={sorted(controllers)}")
PY

net_out="$(docker exec -i "$std_sandbox" python3 - <<'PY'
import errno, socket, sys

with open("/proc/net/route", "r", encoding="utf-8") as f:
    rows = [line.strip().split() for line in f if line.strip()][1:]
default_routes = [cols for cols in rows if len(cols) >= 2 and cols[1] == "00000000"]
if default_routes:
    print(f"FAIL: judge-sandbox has default route(s) in /proc/net/route: {default_routes}", file=sys.stderr)
    sys.exit(1)

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(("1.1.1.1", 443))
    print("FAIL: judge-sandbox reached public internet", file=sys.stderr)
    sys.exit(1)
except OSError as e:
    if isinstance(e, TimeoutError) or e.errno != errno.ENETUNREACH:
        print(f"FAIL: expected ENETUNREACH ({errno.ENETUNREACH}), got {type(e).__name__} errno={e.errno}: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"[PASS] judge-sandbox has no default route and outbound connect failed with ENETUNREACH ({e})")
PY
)"
[[ "$net_out" == *"[PASS]"* ]] || fail "judge-sandbox container network check produced no confirmation"
printf '%s\n' "$net_out"

docker run --rm --network "${STD_PROJECT}_judge-internal" \
  -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
  "$PROBE_IMAGE" \
  -addr=judge-sandbox:5051 \
  -mode=full \
  -testcase-file=/data/testcases/smoke/sample.in

swap_max="$(docker exec "$std_sandbox" cat /sys/fs/cgroup/memory.swap.max)"
[[ "$swap_max" == "0" ]] || fail "Expected judge-sandbox /sys/fs/cgroup/memory.swap.max == 0, got '$swap_max'"
pass "Verified judge-sandbox outer cgroup /sys/fs/cgroup/memory.swap.max=0"

docker run --rm --network "${STD_PROJECT}_judge-internal" \
  -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
  "$PROBE_IMAGE" \
  -addr=judge-sandbox:5051 \
  -mode=sleep &
sleep_probe_pid=$!

child_swap_hit="$(docker exec -i "$std_sandbox" python3 - <<'PY'
import glob, os, time

deadline = time.monotonic() + 8.0
while time.monotonic() < deadline:
    for swap_path in glob.glob("/sys/fs/cgroup/*/containers/*/memory.swap.max"):
        cg_dir = os.path.dirname(swap_path)
        procs_path = os.path.join(cg_dir, "cgroup.procs")
        try:
            with open(procs_path, "r", encoding="utf-8") as fp:
                procs = [p.strip() for p in fp if p.strip()]
            if not procs:
                continue
            with open(swap_path, "r", encoding="utf-8") as fs:
                val = fs.read().strip()
        except OSError:
            continue
        if val == "0":
            print(f"{swap_path}=0 (procs={','.join(procs)})")
            raise SystemExit(0)
    time.sleep(0.1)
raise SystemExit(1)
PY
)" || child_swap_hit=""

wait "$sleep_probe_pid" || fail "Sleep probe failed during per-execution cgroup swap inspection"
[[ -n "$child_swap_hit" ]] || fail "Did not observe any active go-judge per-execution child cgroup with memory.swap.max=0"
pass "Verified live per-execution child cgroup $child_swap_hit"

echo "=== 6. Compact preset real-container verification ==="
docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" up -d --no-build judge-sandbox redis-mq

cmp_redis="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q redis-mq)"
cmp_sandbox="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cmp.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" ps -q judge-sandbox)"

wait_healthy "$cmp_redis" 60
wait_healthy "$cmp_sandbox" 60
pass "Compact preset containers booted and reached healthy status"

check_redis_cfg "$cmp_redis" "$REDIS_MQ_PASSWORD" maxmemory 192000000
pass "Compact redis-mq enforces 192m maxmemory"

python3 - "$cmp_sandbox" "$cmp_redis" "$CMP_PROJECT" <<'PY'
import json, subprocess, sys

sb_id, rd_id, proj = sys.argv[1:4]
sb = json.loads(subprocess.check_output(["docker", "inspect", sb_id]))[0]
rd = json.loads(subprocess.check_output(["docker", "inspect", rd_id]))[0]

assert sb["HostConfig"]["NanoCpus"] == 2_000_000_000, sb["HostConfig"]["NanoCpus"]
assert sb["HostConfig"]["Memory"] == 2252 * 1024 * 1024, sb["HostConfig"]["Memory"]
assert sb["HostConfig"]["MemorySwap"] == 2252 * 1024 * 1024, sb["HostConfig"]["MemorySwap"]
assert sb["HostConfig"]["ShmSize"] == 512 * 1024 * 1024, sb["HostConfig"]["ShmSize"]
assert sb["HostConfig"]["PidsLimit"] == 512, sb["HostConfig"]["PidsLimit"]
assert "-parallelism=2" in sb["Config"]["Cmd"], sb["Config"]["Cmd"]
assert set(sb["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-internal"}

assert rd["HostConfig"]["NanoCpus"] == 250_000_000, rd["HostConfig"]["NanoCpus"]
assert rd["HostConfig"]["Memory"] == 256 * 1024 * 1024, rd["HostConfig"]["Memory"]
assert set(rd["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-mq"}
print("[PASS] Compact preset HostConfig caps and -parallelism=2 verified via docker inspect")
PY

docker run --rm --network "${CMP_PROJECT}_judge-internal" \
  -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
  "$PROBE_IMAGE" \
  -addr=judge-sandbox:5051 \
  -mode=quick

echo ""
echo "=== ALL S0 REAL-CONTAINER SMOKE CHECKS PASSED ==="
