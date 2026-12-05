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

check_four_tier_isolation() {
  local preset="$1"
  local project="$2"
  local sandbox_cid="$3"
  local engine_cid="$4"
  local mysql_cid="$5"

  local mysql_ip
  mysql_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"${project}_app\").IPAddress}}" "$mysql_cid")"
  [[ -n "$mysql_ip" ]] || fail "$preset: failed to inspect mysql IP on ${project}_app"

  python3 - "$preset" "$project" <<'PY'
import json, subprocess, sys
preset, proj = sys.argv[1:3]
for net_suffix in ("judge-mq", "judge-internal"):
    info = json.loads(subprocess.check_output(["docker", "network", "inspect", f"{proj}_{net_suffix}"]))[0]
    assert info.get("Internal") is True, f"{preset}: {proj}_{net_suffix} must have Internal=true"
print(f"[PASS] {preset}: judge-mq and judge-internal networks confirmed internal: true")
PY

  probe_isolated_container() {
    local label="$1"
    shift
    local out
    out="$("$@" python3 - "$mysql_ip" <<'PY'
import errno, socket, sys

mysql_ip = sys.argv[1]

with open("/proc/net/route", "r", encoding="utf-8") as f:
    rows = [line.strip().split() for line in f if line.strip()][1:]
default_routes = [cols for cols in rows if len(cols) >= 2 and cols[1] == "00000000"]
if default_routes:
    print(f"FAIL: default route present: {default_routes}", file=sys.stderr)
    sys.exit(1)

for target_name, host, port in (
    ("internet 1.1.1.1:443", "1.1.1.1", 443),
    (f"mysql IP {mysql_ip}:3306", mysql_ip, 3306),
):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect((host, port))
        print(f"FAIL: unexpectedly connected to {target_name}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        if isinstance(exc, TimeoutError) or exc.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            print(f"FAIL: {target_name} raised unexpected {type(exc).__name__} errno={exc.errno}: {exc}", file=sys.stderr)
            sys.exit(1)
    finally:
        s.close()

try:
    socket.getaddrinfo("mysql", 3306)
    print("FAIL: DNS unexpectedly resolved mysql hostname", file=sys.stderr)
    sys.exit(1)
except socket.gaierror:
    pass

print(f"[PASS] no default route, 1.1.1.1:443 unreachable, mysql DNS unresolvable, {mysql_ip}:3306 unreachable")
PY
)" || fail "$label isolation check failed"
    [[ "$out" == *"[PASS]"* ]] || fail "$label isolation produced no PASS confirmation: $out"
    pass "$label: ${out#\[PASS\] }"
  }

  probe_isolated_container "$preset judge-sandbox" docker exec -i "$sandbox_cid"
  probe_isolated_container "$preset judge-engine" docker run --rm -i --network "container:$engine_cid" --entrypoint "" "$SANDBOX_IMAGE"
}
