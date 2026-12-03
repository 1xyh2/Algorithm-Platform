#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

STD_PROJECT="s1-dod-std-$$"
CMP_PROJECT="s1-dod-cmp-$$"
SANDBOX_BASE_IMAGE="${S1_SANDBOX_IMAGE:-algorithm-platform-judge-sandbox:s0}"
ENGINE_IMAGE="algorithm-platform-judge-engine:s1-dod-$$"
IT_CONTAINER="s1-dod-it-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"

cleanup_project() {
  local project="$1"
  local env_file="$2"
  shift 2
  local compose_files=("$@")
  if [[ -f "$env_file" ]]; then
    docker compose -p "$project" --env-file "$env_file" "${compose_files[@]}" \
      down -v --remove-orphans >/dev/null 2>&1 || true
  fi
  docker image rm -f "${project}-judge-sandbox" "${project}-judge-engine" >/dev/null 2>&1 || true
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "$IT_CONTAINER" >/dev/null 2>&1 || true
  cleanup_project "$STD_PROJECT" "$TMP_ROOT/standard.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/timing-override.yml"
  cleanup_project "$CMP_PROJECT" "$TMP_ROOT/compact.env" \
    -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/timing-override.yml"
  docker image rm -f "$ENGINE_IMAGE" >/dev/null 2>&1 || true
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

  mkdir -p "$TMP_ROOT/gopath" "$TMP_ROOT/gocache" "$TMP_ROOT/out"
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

check_no_internet() {
  local label="$1"
  shift
  local net_out
  net_out="$("$@" python3 - <<'PY'
import errno, socket, sys

with open("/proc/net/route", "r", encoding="utf-8") as f:
    rows = [line.strip().split() for line in f if line.strip()][1:]
default_routes = [cols for cols in rows if len(cols) >= 2 and cols[1] == "00000000"]
if default_routes:
    print(f"FAIL: default route(s) present in /proc/net/route: {default_routes}", file=sys.stderr)
    sys.exit(1)

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(("1.1.1.1", 443))
    print("FAIL: container reached 1.1.1.1:443", file=sys.stderr)
    sys.exit(1)
except OSError as e:
    if isinstance(e, TimeoutError) or e.errno != errno.ENETUNREACH:
        print(f"FAIL: expected ENETUNREACH ({errno.ENETUNREACH}), got {type(e).__name__} errno={e.errno}: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"[PASS] no default route and outbound 1.1.1.1:443 failed with ENETUNREACH ({e})")
PY
)" || fail "$label network isolation check failed"
  [[ "$net_out" == *"[PASS]"* ]] || fail "$label network isolation check produced no confirmation: $net_out"
  pass "$label: ${net_out#\[PASS\] }"
}

probe_readyz() {
  local project="$1"
  local want_code="$2"
  local want_status="$3"
  local degraded_dep="${4:-}"
  local secret1="${5:-}"
  local secret2="${6:-}"
  local timeout="${7:-20}"

  local out
  out="$(docker run --rm -i --network "${project}_judge-mq" \
    -e "WANT_CODE=$want_code" \
    -e "WANT_STATUS=$want_status" \
    -e "DEGRADED_DEP=$degraded_dep" \
    -e "SECRET1=$secret1" \
    -e "SECRET2=$secret2" \
    -e "TIMEOUT=$timeout" \
    --entrypoint python3 "$SANDBOX_BASE_IMAGE" - <<'PY'
import json, os, sys, time, urllib.error, urllib.request

want_code = int(os.environ["WANT_CODE"])
want_status = os.environ["WANT_STATUS"]
degraded_dep = os.environ.get("DEGRADED_DEP", "")
secrets = [s for s in (os.environ.get("SECRET1", ""), os.environ.get("SECRET2", "")) if s]
deadline = time.monotonic() + float(os.environ.get("TIMEOUT", "20"))
last_err = ""

while time.monotonic() < deadline:
    code = 0
    body = ""
    try:
        with urllib.request.urlopen("http://judge-engine:8080/readyz", timeout=4) as resp:
            code = resp.status
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        code = e.code
        body = e.read().decode("utf-8", errors="replace")
    except Exception as e:
        last_err = f"request error: {e}"
        time.sleep(0.5)
        continue

    for sec in secrets:
        if sec in body:
            print(f"FAIL: /readyz leaked secret in response body: {body}", file=sys.stderr)
            sys.exit(1)

    try:
        data = json.loads(body)
    except Exception as e:
        last_err = f"HTTP {code} non-JSON body: {body} ({e})"
        time.sleep(0.5)
        continue

    if code == want_code and data.get("status") == want_status:
        deps = data.get("dependencies", {})
        if degraded_dep:
            dep = deps.get(degraded_dep, {})
            if dep.get("status") == "error" and dep.get("error"):
                print(f"HTTP {code} status={want_status} degraded={degraded_dep} ({dep.get('error')})")
                sys.exit(0)
            last_err = f"HTTP {code} expected {degraded_dep}=error, got {deps}"
        else:
            if all(deps.get(k, {}).get("status") == "ok" for k in ("redis_mq", "judge_sandbox", "consumer")):
                print(f"HTTP {code} status={want_status} deps=ok")
                sys.exit(0)
            last_err = f"HTTP {code} not all deps ok: {deps}"
    else:
        last_err = f"HTTP {code} body={body}"
    time.sleep(0.5)

print(f"FAIL: timed out waiting for /readyz HTTP {want_code} ({want_status}): last={last_err}", file=sys.stderr)
sys.exit(1)
PY
)" || return 1
  if [[ "$out" != "HTTP "* ]]; then
    printf 'FAIL: probe_readyz produced unexpected output: %q\n' "$out" >&2
    return 1
  fi
  printf '%s\n' "$out"
}

echo "=== 1. Standalone & static isolation verification ==="
if grep -rnE 'apps/api|apps/web|go-sql-driver/mysql|gorm\.io|database/sql|\bmysql\b' \
  "$REPO_ROOT/services/judge-engine/cmd" \
  "$REPO_ROOT/services/judge-engine/internal" \
  "$REPO_ROOT/services/judge-engine/tests" \
  "$REPO_ROOT/services/judge-engine/go.mod" \
  "$REPO_ROOT/services/judge-engine/Dockerfile" \
  "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox"; then
  fail "services/judge-engine contains forbidden coupling to apps/api, apps/web, or MySQL"
fi
pass "Source scan confirmed zero references to apps/api, apps/web, or MySQL"

if ! docker image inspect "$SANDBOX_BASE_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy \
    -f "$REPO_ROOT/services/judge-engine/Dockerfile.sandbox" \
    -t "$SANDBOX_BASE_IMAGE" \
    "$REPO_ROOT/services/judge-engine"
fi
pass "judge-sandbox base image ready ($SANDBOX_BASE_IMAGE)"

deps_out="$(run_go_in_container 'go list -deps ./cmd/... ./internal/...')"
if printf '%s\n' "$deps_out" | grep -iE 'apps/api|apps/web|mysql|gorm|database/sql'; then
  fail "go list -deps revealed forbidden dependency on apps/api, apps/web, or MySQL"
fi
pass "go list -deps confirmed zero Go package dependencies on apps/api, apps/web, or MySQL"

run_go_in_container 'go vet ./... && go vet -tags=integration ./tests/integration/... && go test -race -count=1 ./internal/... ./cmd/...'
pass "go vet and unit tests (-race -count=1) passed"

echo "=== 2. Host preflight verification ==="
"$REPO_ROOT/deploy/scripts/preflight-check.sh"
pass "Host preflight check passed"

echo "=== 3. Static Compose config verification (standard & compact) ==="
mkdir -p "$TMP_ROOT/cfg-testcases"
ENV_FILE="$TMP_ROOT/cfg.env" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
python3 - "$TMP_ROOT/cfg.env" "$TMP_ROOT/cfg-testcases" <<'PY'
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
tc_dir = sys.argv[2].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
lines = env_path.read_text(encoding="utf-8").splitlines()
out = [f'JUDGE_TESTCASES_DIR="{tc_dir}"' if l.startswith("JUDGE_TESTCASES_DIR=") else l for l in lines]
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
chmod 600 "$TMP_ROOT/cfg.env"

unset REDIS_MQ_PASSWORD JUDGE_SANDBOX_AUTH_TOKEN JUDGE_TESTCASES_DIR JUDGE_SLOTS JUDGE_SANDBOX_PARALLELISM

std_cfg_json="$(docker compose -p "$STD_PROJECT" --env-file "$TMP_ROOT/cfg.env" \
  -f "$REPO_ROOT/docker-compose.yml" config --format json)"
cmp_cfg_json="$(docker compose -p "$CMP_PROJECT" --env-file "$TMP_ROOT/cfg.env" \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" config --format json)"

python3 - "$std_cfg_json" "$cmp_cfg_json" <<'PY'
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

assert "-parallelism=4" in std["services"]["judge-sandbox"]["command"]
assert str(std["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"]) == "4"
assert "384m" in std["services"]["redis-mq"]["command"]

assert "-parallelism=2" in cmp_cfg["services"]["judge-sandbox"]["command"]
assert str(cmp_cfg["services"]["judge-engine"]["environment"]["JUDGE_SLOTS"]) == "2"
assert "192m" in cmp_cfg["services"]["redis-mq"]["command"]
print("[PASS] Unmodified docker-compose.yml and compose.compact.yml validated")
PY

echo "=== 4. Build judge-engine image and static integration binary ==="
docker_build_with_proxy \
  --build-arg "BUILDER_IMAGE=${S1_BUILDER_IMAGE:-$SANDBOX_BASE_IMAGE}" \
  -f "$REPO_ROOT/services/judge-engine/Dockerfile" \
  -t "$ENGINE_IMAGE" \
  "$REPO_ROOT/services/judge-engine"

run_go_in_container 'CGO_ENABLED=0 go test -c -tags=integration -o /out/s1-dod.test ./tests/integration'
pass "Built judge-engine image and static integration test binary"

# Timing-only override for fast deterministic lease/recovery tests; leaves all
# CPU, memory, shm, slot, parallelism, network, port, and logging caps untouched.
cat >"$TMP_ROOT/timing-override.yml" <<'YAML'
services:
  judge-engine:
    environment:
      JUDGE_LEASE_RENEW_INTERVAL: 1s
      JUDGE_RECOVERY_INTERVAL: 1s
      JUDGE_RECOVERY_MIN_IDLE: 3s
YAML

run_preset_dod() {
  local preset="$1"
  local project="$2"
  local expected_slots="$3"
  local expected_parallelism="$4"
  local expected_sb_cpus="$5"
  local expected_sb_mem_mb="$6"
  local expected_sb_shm_mb="$7"
  local expected_eng_cpus="$8"
  local expected_eng_mem_mb="$9"
  local expected_rd_cpus="${10}"
  local expected_rd_mem_mb="${11}"
  local expected_rd_maxmem="${12}"
  shift 12
  local compose_files=("$@")

  echo ""
  echo "========================================================================"
  echo "=== Spec 1 DoD Gate: ${preset^^} preset (project=$project, slots=$expected_slots, parallelism=$expected_parallelism) ==="
  echo "========================================================================"

  local env_file="$TMP_ROOT/${preset}.env"
  local tc_dir="$TMP_ROOT/${preset}-testcases"
  local canary="SPEC1_DOD_SECRET_CANARY_${preset}_$$"

  mkdir -p "$tc_dir"
  printf 'immutable-canary-v1\n' > "$tc_dir/canary.txt"
  chmod 0755 "$TMP_ROOT" "$tc_dir"
  chmod 0644 "$tc_dir/canary.txt"
  chown -R 65532:65532 "$tc_dir"

  ENV_FILE="$env_file" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
    "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null
  python3 - "$env_file" "$tc_dir" <<'PY'
import pathlib, sys
env_path = pathlib.Path(sys.argv[1])
tc_dir = sys.argv[2].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
lines = env_path.read_text(encoding="utf-8").splitlines()
out = [f'JUDGE_TESTCASES_DIR="{tc_dir}"' if l.startswith("JUDGE_TESTCASES_DIR=") else l for l in lines]
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
  chmod 600 "$env_file"

  docker tag "$SANDBOX_BASE_IMAGE" "${project}-judge-sandbox"
  docker tag "$ENGINE_IMAGE" "${project}-judge-engine"

  # Ensure no previously exported preset variables override --env-file.
  unset REDIS_MQ_PASSWORD JUDGE_SANDBOX_AUTH_TOKEN JUDGE_TESTCASES_DIR JUDGE_SLOTS JUDGE_SANDBOX_PARALLELISM

  docker compose -p "$project" --env-file "$env_file" "${compose_files[@]}" up -d --no-build redis-mq judge-sandbox judge-engine

  local redis_cid sandbox_cid engine_cid
  redis_cid="$(docker compose -p "$project" --env-file "$env_file" "${compose_files[@]}" ps -q redis-mq)"
  sandbox_cid="$(docker compose -p "$project" --env-file "$env_file" "${compose_files[@]}" ps -q judge-sandbox)"
  engine_cid="$(docker compose -p "$project" --env-file "$env_file" "${compose_files[@]}" ps -q judge-engine)"

  wait_healthy "$redis_cid" 60
  wait_healthy "$sandbox_cid" 60
  wait_healthy "$engine_cid" 60
  pass "$preset: all containers booted and reached healthy status"

  # Load preset credentials as non-exported shell variables so subsequent
  # docker compose invocations always read cleanly from their own --env-file.
  # shellcheck source=/dev/null
  source "$env_file"

  local ready_out
  ready_out="$(probe_readyz "$project" 200 ready "" "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" 20)"
  pass "$preset: initial /readyz healthy ($ready_out)"

  # Verify live container resource caps, security hardening, zero host ports,
  # internal: true networks, json-file 50m x 5 logging, and redis maxmemory.
  local actual_maxmem
  actual_maxmem="$(docker exec "$redis_cid" redis-cli --no-auth-warning -a "$REDIS_MQ_PASSWORD" CONFIG GET maxmemory | tail -n 1)"
  [[ "$actual_maxmem" == "$expected_rd_maxmem" ]] || fail "$preset: redis-mq maxmemory = $actual_maxmem, want $expected_rd_maxmem"

  python3 - "$preset" "$project" "$sandbox_cid" "$engine_cid" "$redis_cid" \
    "$expected_slots" "$expected_parallelism" \
    "$expected_sb_cpus" "$expected_sb_mem_mb" "$expected_sb_shm_mb" \
    "$expected_eng_cpus" "$expected_eng_mem_mb" \
    "$expected_rd_cpus" "$expected_rd_mem_mb" <<'PY'
import json, subprocess, sys

(preset, proj, sb_id, eng_id, rd_id,
 want_slots, want_par,
 sb_cpus, sb_mem_mb, sb_shm_mb,
 eng_cpus, eng_mem_mb,
 rd_cpus, rd_mem_mb) = sys.argv[1:15]

sb = json.loads(subprocess.check_output(["docker", "inspect", sb_id]))[0]
eng = json.loads(subprocess.check_output(["docker", "inspect", eng_id]))[0]
rd = json.loads(subprocess.check_output(["docker", "inspect", rd_id]))[0]

def check_common(name, info):
    assert not info["HostConfig"]["PortBindings"], f"{preset}/{name}: unexpected port bindings {info['HostConfig']['PortBindings']}"
    log_cfg = info["HostConfig"]["LogConfig"]
    assert log_cfg["Type"] == "json-file", f"{preset}/{name}: log driver {log_cfg}"
    assert log_cfg["Config"].get("max-size") == "50m", f"{preset}/{name}: log max-size {log_cfg}"
    assert log_cfg["Config"].get("max-file") == "5", f"{preset}/{name}: log max-file {log_cfg}"

for n, i in [("judge-sandbox", sb), ("judge-engine", eng), ("redis-mq", rd)]:
    check_common(n, i)

for net_suffix in ("judge-mq", "judge-internal"):
    net_info = json.loads(subprocess.check_output(["docker", "network", "inspect", f"{proj}_{net_suffix}"]))[0]
    assert net_info.get("Internal") is True, f"{preset}: network {proj}_{net_suffix} must have Internal=true"

assert sb["HostConfig"]["Privileged"] is True
assert sb["HostConfig"]["NanoCpus"] == int(sb_cpus), sb["HostConfig"]["NanoCpus"]
assert sb["HostConfig"]["Memory"] == int(sb_mem_mb) * 1024 * 1024, sb["HostConfig"]["Memory"]
assert sb["HostConfig"]["MemorySwap"] == int(sb_mem_mb) * 1024 * 1024, sb["HostConfig"]["MemorySwap"]
assert sb["HostConfig"]["ShmSize"] == int(sb_shm_mb) * 1024 * 1024, sb["HostConfig"]["ShmSize"]
assert sb["HostConfig"]["PidsLimit"] == 512, sb["HostConfig"]["PidsLimit"]
assert f"-parallelism={want_par}" in sb["Config"]["Cmd"], sb["Config"]["Cmd"]
assert set(sb["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-internal"}

assert eng["HostConfig"]["NanoCpus"] == int(eng_cpus), eng["HostConfig"]["NanoCpus"]
assert eng["HostConfig"]["Memory"] == int(eng_mem_mb) * 1024 * 1024, eng["HostConfig"]["Memory"]
assert eng["HostConfig"]["ReadonlyRootfs"] is True
assert "ALL" in (eng["HostConfig"]["CapDrop"] or [])
assert any("no-new-privileges" in opt for opt in (eng["HostConfig"]["SecurityOpt"] or []))
assert f"JUDGE_SLOTS={want_slots}" in eng["Config"]["Env"], eng["Config"]["Env"]
assert set(eng["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-mq", f"{proj}_judge-internal"}
tc_mounts = [m for m in eng["Mounts"] if m["Destination"] == "/data/testcases"]
assert len(tc_mounts) == 1 and tc_mounts[0]["RW"] is False, tc_mounts

assert rd["HostConfig"]["NanoCpus"] == int(rd_cpus), rd["HostConfig"]["NanoCpus"]
assert rd["HostConfig"]["Memory"] == int(rd_mem_mb) * 1024 * 1024, rd["HostConfig"]["Memory"]
assert set(rd["NetworkSettings"]["Networks"].keys()) == {f"{proj}_judge-mq"}

print(f"[PASS] {preset}: verified container resource caps, hardening, :ro mount, zero ports, internal networks, and json-file 50m x 5 logging")
PY

  # Verify /data/testcases:ro rejects writes with EROFS from judge-engine's mount view.
  local ro_out
  ro_out="$(docker run --rm --volumes-from "$engine_cid" --user 65532:65532 \
    --entrypoint python3 "$SANDBOX_BASE_IMAGE" -c '
import errno, sys
try:
    with open("/data/testcases/.dod-write-probe", "w") as f:
        f.write("blocked")
    print("FAIL: write to /data/testcases succeeded", file=sys.stderr)
    sys.exit(1)
except OSError as e:
    if e.errno != errno.EROFS:
        print(f"FAIL: expected EROFS, got errno={e.errno}: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"[PASS] /data/testcases:ro rejected write with EROFS ({e})")
')"
  [[ "$ro_out" == *"[PASS]"* ]] || fail "$preset: /data/testcases:ro check failed: $ro_out"
  pass "$preset: ${ro_out#\[PASS\] }"

  # Verify BOTH judge-sandbox AND judge-engine have zero default routes and fail outbound 1.1.1.1:443 with ENETUNREACH.
  check_no_internet "$preset judge-sandbox" docker exec -i "$sandbox_cid"
  check_no_internet "$preset judge-engine" docker run --rm -i --network "container:$engine_cid" --entrypoint "" "$SANDBOX_BASE_IMAGE"

  # Resolve the live staging volume name mounted into judge-engine.
  local staging_vol
  staging_vol="$(python3 - "$engine_cid" <<'PY'
import json, subprocess, sys
info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]]))[0]
for m in info["Mounts"]:
    if m["Destination"] == "/data/staging":
        print(m["Name"])
        sys.exit(0)
sys.exit(1)
PY
)"
  [[ -n "$staging_vol" ]] || fail "$preset: failed to inspect judge-engine /data/staging volume"

  run_it_suite() {
    local extra_env=()
    while [[ $# -gt 0 && "$1" != "--" ]]; do
      extra_env+=("$1")
      shift
    done
    [[ "${1:-}" == "--" ]] && shift
    local test_args=("$@")

    docker rm -f "$IT_CONTAINER" >/dev/null 2>&1 || true
    docker create --name "$IT_CONTAINER" \
      --user 65532:65532 \
      --network "${project}_judge-mq" \
      -e "JUDGE_REDIS_MQ_ADDR=redis-mq:6379" \
      -e "REDIS_MQ_PASSWORD=$REDIS_MQ_PASSWORD" \
      -e "JUDGE_SANDBOX_GRPC_ADDR=judge-sandbox:5051" \
      -e "JUDGE_SANDBOX_AUTH_TOKEN=$JUDGE_SANDBOX_AUTH_TOKEN" \
      -e "JUDGE_ENGINE_HTTP_URL=http://judge-engine:8080" \
      -e "JUDGE_TESTCASES_DIR=/data/testcases" \
      -e "JUDGE_TESTCASES_ROOT=/data/testcases" \
      -e "JUDGE_STAGING_ROOT=/data/staging" \
      -e "JUDGE_SLOTS=$expected_slots" \
      -e "JUDGE_LEASE_RENEW_INTERVAL=1s" \
      -e "JUDGE_RECOVERY_INTERVAL=1s" \
      -e "JUDGE_RECOVERY_MIN_IDLE=3s" \
      -e "JUDGE_LOG_CANARY=$canary" \
      ${extra_env[@]+"${extra_env[@]}"} \
      -v "$tc_dir:/data/testcases:rw" \
      -v "$staging_vol:/data/staging:rw" \
      -v "$TMP_ROOT/out/s1-dod.test:/s1-dod.test:ro" \
      --entrypoint /s1-dod.test \
      debian:bookworm-slim "${test_args[@]}" >/dev/null
    docker network connect "${project}_judge-internal" "$IT_CONTAINER"

    local out rc=0
    out="$(docker start -a "$IT_CONTAINER" 2>&1)" || rc=$?
    docker rm -f "$IT_CONTAINER" >/dev/null 2>&1 || true
    printf '%s\n' "$out"
    if (( rc != 0 )); then
      docker logs "$engine_cid" | tail -n 40 >&2 || true
      fail "$preset: integration suite failed (exit=$rc)"
    fi
    if printf '%s\n' "$out" | grep -q -- '--- SKIP:'; then
      fail "$preset: unexpected skipped integration test"
    fi
  }

  echo "--- $preset Phase A: Full real-container functional suite (4 languages x 3 job types x SPJ x priority/recovery/DLQ) ---"
  run_it_suite -- -test.v -test.count=1 -test.timeout=10m \
    -test.skip '^(TestScheduler_GracefulShutdownDrainPhase|TestDoD_MetricsSnapshot)$'
  pass "$preset: all functional, multi-language, SPJ, batch_run, and scheduler contract tests passed"

  echo "--- $preset Phase B: Live /readyz 503 degradation & recovery check ---"
  docker stop "$sandbox_cid" >/dev/null
  local sb_deg
  sb_deg="$(probe_readyz "$project" 503 not_ready judge_sandbox "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" 15)"
  pass "$preset: /readyz degraded cleanly while judge-sandbox stopped ($sb_deg)"

  docker start "$sandbox_cid" >/dev/null
  wait_healthy "$sandbox_cid" 60
  local sb_rec
  sb_rec="$(probe_readyz "$project" 200 ready "" "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" 25)"
  pass "$preset: /readyz recovered cleanly after judge-sandbox restart ($sb_rec)"

  docker stop "$redis_cid" >/dev/null
  local rd_deg
  rd_deg="$(probe_readyz "$project" 503 not_ready redis_mq "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" 15)"
  pass "$preset: /readyz degraded cleanly while redis-mq stopped ($rd_deg)"

  docker start "$redis_cid" >/dev/null
  wait_healthy "$redis_cid" 60
  local rd_rec
  rd_rec="$(probe_readyz "$project" 200 ready "" "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" 25)"
  pass "$preset: /readyz recovered cleanly after redis-mq restart ($rd_rec)"

  echo "--- $preset Phase C: Prometheus /metrics completeness & counter advancement ---"
  run_it_suite -e "JUDGE_DOD_METRICS_PHASE=verify" -- -test.v -test.count=1 -test.run '^TestDoD_MetricsSnapshot$'
  pass "$preset: all Prometheus /metrics series verified and advanced deterministically"

  echo "--- $preset Phase D: Container stability audit & graceful SIGTERM drain ---"
  python3 - "$preset" "$engine_cid" <<'PY'
import json, subprocess, sys
preset, cid = sys.argv[1:3]
info = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
assert info["RestartCount"] == 0, f"{preset}: judge-engine restarted {info['RestartCount']} times"
assert info["State"]["OOMKilled"] is False, f"{preset}: judge-engine was OOMKilled"
print(f"[PASS] {preset}: judge-engine stayed stable (RestartCount=0, OOMKilled=false)")
PY

  local drain_job_id="s1-dod-drain-${preset}-$$"
  local drain_reply_to="judge:results:${drain_job_id}"
  run_it_suite \
    -e "JUDGE_DRAIN_TEST_PHASE=enqueue" \
    -e "JUDGE_DRAIN_JOB_ID=$drain_job_id" \
    -e "JUDGE_DRAIN_REPLY_TO=$drain_reply_to" \
    -- -test.v -test.count=1 -test.run '^TestScheduler_GracefulShutdownDrainPhase$'

  docker stop -t 25 "$engine_cid" >/dev/null
  local exit_code
  exit_code="$(docker inspect --format '{{.State.ExitCode}}' "$engine_cid")"
  if [[ "$exit_code" != "0" ]]; then
    docker logs "$engine_cid" >&2 || true
    fail "$preset: judge-engine exited with code $exit_code after SIGTERM (expected 0)"
  fi

  run_it_suite \
    -e "JUDGE_DRAIN_TEST_PHASE=verify" \
    -e "JUDGE_DRAIN_JOB_ID=$drain_job_id" \
    -e "JUDGE_DRAIN_REPLY_TO=$drain_reply_to" \
    -- -test.v -test.count=1 -test.run '^TestScheduler_GracefulShutdownDrainPhase$'
  pass "$preset: graceful SIGTERM drain completed in-flight job, XACKed it, leaked 0 fileIDs, and exited 0"

  echo "--- $preset Phase E: Structured single-line JSON log schema, shutdown log sequence, and redaction audit ---"
  local logs_file="$TMP_ROOT/${preset}-engine.log"
  docker logs "$engine_cid" >"$logs_file" 2>&1

  python3 - "$preset" "$logs_file" "$REDIS_MQ_PASSWORD" "$JUDGE_SANDBOX_AUTH_TOKEN" "$canary" <<'PY'
import datetime, json, pathlib, sys

preset, log_path, redis_pw, sb_tok, canary = sys.argv[1:6]
raw = pathlib.Path(log_path).read_text(encoding="utf-8")

for name, secret in [("REDIS_MQ_PASSWORD", redis_pw), ("JUDGE_SANDBOX_AUTH_TOKEN", sb_tok), ("source_code canary", canary)]:
    count = raw.count(secret)
    assert count == 0, f"{preset}: {name} appeared {count} time(s) in judge-engine logs!"

lines = [l for l in raw.splitlines() if l.strip()]
assert len(lines) > 0, f"{preset}: judge-engine produced no log lines"

required_job_keys = {"ts", "level", "service", "job_id", "caller_id", "job_type", "language", "verdict", "latency_ms", "msg"}
valid_levels = {"debug", "info", "warn", "error"}
job_lines = 0
seen_job_types = set()
seen_langs = set()
msgs = []

for idx, line in enumerate(lines, 1):
    try:
        obj = json.loads(line)
    except Exception as e:
        raise AssertionError(f"{preset}: log line {idx} is not valid single-line JSON: {line!r} ({e})")
    assert isinstance(obj, dict), f"{preset}: log line {idx} is not a JSON object"
    assert obj.get("service") == "judge-engine", f"{preset}: line {idx} service={obj.get('service')!r}"
    assert obj.get("level") in valid_levels, f"{preset}: line {idx} invalid level={obj.get('level')!r}"
    assert "time" not in obj, f"{preset}: line {idx} has slog default 'time' instead of 'ts'"
    ts = obj.get("ts")
    assert isinstance(ts, str) and ts, f"{preset}: line {idx} missing ts"
    datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    assert isinstance(obj.get("msg"), str), f"{preset}: line {idx} missing msg"
    msgs.append(obj["msg"])

    if "job_id" in obj:
        job_lines += 1
        missing = required_job_keys - set(obj.keys())
        assert not missing, f"{preset}: job log line {idx} missing keys {sorted(missing)}: {line}"
        assert isinstance(obj["latency_ms"], (int, float)) and obj["latency_ms"] >= 0, f"{preset}: line {idx} invalid latency_ms"
        if obj.get("job_type"):
            seen_job_types.add(obj["job_type"])
        if obj.get("language"):
            seen_langs.add(obj["language"])

assert job_lines >= 20, f"{preset}: expected >= 20 job log entries, got {job_lines}"
want_jt = {"custom_run", "submission", "batch_run"}
want_langs = {"cpp17", "cpp20", "python3", "java21", "go"}
assert want_jt <= seen_job_types, f"{preset}: job logs missing job_types {want_jt - seen_job_types}"
assert want_langs <= seen_langs, f"{preset}: job logs missing languages {want_langs - seen_langs}"
for expected in ("shutdown signal received", "scheduler draining in-flight jobs", "judge-engine stopped cleanly"):
    assert expected in msgs, f"{preset}: missing expected shutdown log {expected!r} in {msgs[-15:]}"
print(f"[PASS] {preset}: audited {len(lines)} JSON log lines ({job_lines} job logs, clean shutdown sequence); 0 secret/source_code leaks")
PY

  # Tear down this preset completely and verify zero leftover resources.
  cleanup_project "$project" "$env_file" "${compose_files[@]}"
  local leftover_c leftover_n leftover_v
  leftover_c="$(docker ps -aq --filter "label=com.docker.compose.project=${project}")"
  leftover_n="$(docker network ls -q --filter "label=com.docker.compose.project=${project}")"
  leftover_v="$(docker volume ls -q --filter "label=com.docker.compose.project=${project}")"
  if [[ -n "$leftover_c" || -n "$leftover_n" || -n "$leftover_v" ]]; then
    fail "$preset: leftover Docker resources after teardown (containers=$leftover_c networks=$leftover_n volumes=$leftover_v)"
  fi
  pass "$preset: stack torn down cleanly with zero leftover Docker artifacts"
}

run_preset_dod standard "$STD_PROJECT" 4 4 \
  4000000000 4608 1024 \
  500000000 256 \
  500000000 512 384000000 \
  -f "$REPO_ROOT/docker-compose.yml" -f "$TMP_ROOT/timing-override.yml"

run_preset_dod compact "$CMP_PROJECT" 2 2 \
  2000000000 2252 512 \
  250000000 192 \
  250000000 256 192000000 \
  -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/compose.compact.yml" -f "$TMP_ROOT/timing-override.yml"

echo ""
echo "=== ALL SPEC 1 CROSS-PRESET DOD GATE CHECKS PASSED (STANDARD + COMPACT) ==="
