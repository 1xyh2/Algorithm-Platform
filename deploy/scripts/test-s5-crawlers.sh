#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COMPOSE_PROJECT="spec3-s5-t61-$$"
API_RUNTIME_IMAGE="algorithm-platform-api:s5-t61-$$"
CRAWLER_IMAGE="algorithm-platform-crawler-test:s5-t61-$$"

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
ENV_FILE="$TMP_ROOT/s5t61.env"

cleanup_stack() {
  if [[ -f "$ENV_FILE" ]]; then
    docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
      -f "$REPO_ROOT/docker-compose.yml" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  set +e
  docker rm -f "${COMPOSE_PROJECT}-crawler-runner" >/dev/null 2>&1 || true
  cleanup_stack
  docker image rm -f "$API_RUNTIME_IMAGE" "$CRAWLER_IMAGE" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT"
  exit "$rc"
}
trap cleanup EXIT

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

pick_api_port() {
  python3 - <<'PY'
import socket
for cand in (18330, 0):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", cand))
        print(s.getsockname()[1])
        s.close()
        break
    except OSError:
        s.close()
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

echo "=== 1. Verify hard decoupling boundaries between tools/crawlers/ and apps/api/ ==="
python3 - "$REPO_ROOT" <<'PY'
import ast, pathlib, sys

root = pathlib.Path(sys.argv[1])
crawler_src = root / "tools" / "crawlers" / "src"
for py_file in sorted(crawler_src.rglob("*.py")):
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not (alias.name == "app" or alias.name.startswith("app.") or alias.name.startswith("apps.")), (
                    f"Forbidden apps/api import in {py_file}: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not (node.module == "app" or node.module.startswith("app.") or node.module.startswith("apps.")), (
                f"Forbidden apps/api import in {py_file}: {node.module}"
            )

api_src = root / "apps" / "api" / "app"
for py_file in sorted(api_src.rglob("*.py")):
    text = py_file.read_text(encoding="utf-8")
    assert "alg_crawl" not in text and "tools/crawlers" not in text, (
        f"Forbidden crawler reference in {py_file}"
    )

print("[PASS] Verified zero imports from apps/api in tools/crawlers and zero crawler references in apps/api")
PY

echo "=== 2. Build clean standalone Python 3.12 crawler image and run offline pytest suite ==="
cat >"$TMP_ROOT/Dockerfile.crawler" <<'DOCKERFILE'
FROM python:3.12-slim
WORKDIR /opt/crawlers
COPY . /opt/crawlers
RUN pip install --no-cache-dir ".[dev]"
DOCKERFILE

docker_build_with_proxy \
  -f "$TMP_ROOT/Dockerfile.crawler" \
  -t "$CRAWLER_IMAGE" \
  "$REPO_ROOT/tools/crawlers"

docker run --rm "$CRAWLER_IMAGE" sh -ec 'alg-crawl --help >/dev/null && pytest -v'
pass "Clean Python 3.12 container installed tools/crawlers cleanly and passed full offline pytest suite"

echo "=== 3. Build API runtime image and boot isolated Compose stack ==="
docker_build_with_proxy --target runtime -t "$API_RUNTIME_IMAGE" "$REPO_ROOT/apps/api"

API_PORT="$(pick_api_port)"
ENV_FILE="$ENV_FILE" ENV_EXAMPLE_FILE="$REPO_ROOT/.env.example" \
  "$REPO_ROOT/deploy/scripts/init-env.sh" >/dev/null

python3 - "$ENV_FILE" "$API_PORT" "$API_RUNTIME_IMAGE" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
overrides = {
    "API_HOST_PORT": sys.argv[2],
    "API_IMAGE": sys.argv[3],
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

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
  -f "$REPO_ROOT/docker-compose.yml" up -d --no-build \
  mysql redis-cache redis-mq api

for svc in mysql redis-cache redis-mq api; do
  cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" ps -q "$svc")"
  wait_healthy "$cid" 120
done
pass "Isolated Compose stack booted healthy (COMPOSE_PROJECT=$COMPOSE_PROJECT API_PORT=$API_PORT)"

api_cid="$(docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$REPO_ROOT/docker-compose.yml" ps -q api)"

docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" \
  -f "$REPO_ROOT/docker-compose.yml" run --rm --no-deps api sh -ec '
    alembic upgrade head && python -m app.cli seed >/dev/null
  '
pass "Ran alembic upgrade head and idempotent seed on isolated MySQL database"

echo "=== 4. Issue real Import API Token, run alg-crawl convert + push, and verify live API & assets ==="
BOOTSTRAP_ADMIN_USER="$(grep '^BOOTSTRAP_SUPER_ADMIN_USERNAME=' "$ENV_FILE" | cut -d= -f2-)"
BOOTSTRAP_ADMIN_PASS="$(grep '^BOOTSTRAP_SUPER_ADMIN_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"

docker run --rm -i --name "${COMPOSE_PROJECT}-crawler-runner" \
  --network "${COMPOSE_PROJECT}_app" \
  -e API_BASE_URL="http://api:8000" \
  -e ADMIN_USER="$BOOTSTRAP_ADMIN_USER" \
  -e ADMIN_PASS="$BOOTSTRAP_ADMIN_PASS" \
  "$CRAWLER_IMAGE" python - <<'PY'
import json, os, pathlib, re, shutil, subprocess, tempfile
import httpx

api_url = os.environ["API_BASE_URL"]
admin_user = os.environ["ADMIN_USER"]
admin_pass = os.environ["ADMIN_PASS"]
fixtures = pathlib.Path("/opt/crawlers/tests/fixtures")

with httpx.Client(base_url=api_url, timeout=30.0) as client:
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": admin_user, "password": admin_pass},
    )
    assert login_resp.status_code == 200, login_resp.text

    tok_resp = client.post(
        "/api/v1/admin/import-tokens",
        json={"name": "s5-t61-live-crawler", "default_visibility": "platform_public"},
    )
    assert tok_resp.status_code == 201, tok_resp.text
    import_token = tok_resp.json()["token"]
    assert import_token.startswith("alg_imp_")

    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        cache_dir = tmp / ".crawler-cache"

        lg_dir = tmp / "lg"
        lg_dir.mkdir()
        shutil.copy(fixtures / "luogu" / "P1001.html", lg_dir / "P1001.html")
        shutil.copy(fixtures / "assets" / "sample.png", lg_dir / "sample.png")

        cf_dir = tmp / "cf"
        cf_dir.mkdir()
        shutil.copy(fixtures / "codeforces" / "1900A_modern.html", cf_dir / "1900A.html")
        shutil.copy(fixtures / "codeforces" / "1900_api_standings.json", cf_dir / "1900_api_standings.json")
        shutil.copy(fixtures / "assets" / "sample.png", cf_dir / "sample.png")

        at_dir = tmp / "at"
        at_dir.mkdir()
        shutil.copy(fixtures / "atcoder" / "abc350_b_ja_only_table_svg.html", at_dir / "abc350_b.html")
        shutil.copy(fixtures / "assets" / "diagram.svg", at_dir / "diagram.svg")

        def run_cli(*cli_args: str) -> str:
            env = dict(os.environ)
            env["ALG_IMPORT_TOKEN"] = import_token
            proc = subprocess.run(
                ["alg-crawl", *cli_args],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            assert proc.returncode == 0, f"alg-crawl {cli_args} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            assert import_token not in proc.stdout, "Token leaked to stdout!"
            assert import_token not in proc.stderr, "Token leaked to stderr!"
            return proc.stdout

        for site, target, html_file in (
            ("luogu", "P1001", lg_dir / "P1001.html"),
            ("codeforces", "1900A", cf_dir / "1900A.html"),
            ("atcoder", "abc350_b", at_dir / "abc350_b.html"),
        ):
            run_cli("fetch", site, target, "--from-html", str(html_file), "--cache-dir", str(cache_dir))
            out_zip = tmp / f"{site}_{target}.zip"
            conv_rep = tmp / f"{site}_{target}.convert.json"
            push_rep = tmp / f"{site}_{target}.push.json"

            run_cli(
                "convert",
                site,
                target,
                "--cache-dir",
                str(cache_dir),
                "--output",
                str(out_zip),
                "--report-json",
                str(conv_rep),
            )
            conv_data = json.loads(conv_rep.read_text(encoding="utf-8"))
            assert conv_data["converted"] == 1, conv_data

            run_cli("push", str(out_zip), "--dry-run")
            run_cli(
                "push",
                str(out_zip),
                "--api-url",
                api_url,
                "--on-conflict",
                "skip",
                "--report-json",
                str(push_rep),
            )
            push_data = json.loads(push_rep.read_text(encoding="utf-8"))
            assert push_data["created"] == 1 and push_data["failed"] == 0, push_data

            repush_rep = tmp / f"{site}_{target}.repush.json"
            run_cli(
                "push",
                str(out_zip),
                "--api-url",
                api_url,
                "--on-conflict",
                "update_statement",
                "--report-json",
                str(repush_rep),
            )
            repush_data = json.loads(repush_rep.read_text(encoding="utf-8"))
            assert repush_data["updated"] == 1 and repush_data["failed"] == 0, repush_data

    list_resp = client.get("/api/v1/admin/problems", params={"page_size": 50})
    assert list_resp.status_code == 200, list_resp.text
    by_ext = {item["external_id"]: item for item in list_resp.json()["items"]}
    assert {"P1001", "1900A", "abc350_b"}.issubset(by_ext.keys()), by_ext.keys()

    raw_html_re = re.compile(r"</?(?:table|tr|td|th|br|var|img|script|b|div|span)\b", re.IGNORECASE)
    asset_url_re = re.compile(r"/api/v1/assets/[0-9a-fA-F-]+")

    for ext_id, expected_platform, expected_lang in (
        ("P1001", "luogu", "zh"),
        ("1900A", "codeforces", "en"),
        ("abc350_b", "atcoder", "ja"),
    ):
        prob_id = by_ext[ext_id]["id"]
        detail_resp = client.get(f"/api/v1/admin/problems/{prob_id}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["source_platform"] == expected_platform
        assert len(detail["statements"]) == 1
        stmt = detail["statements"][0]
        assert stmt["lang"] == expected_lang
        assert stmt["is_original"] is True

        for sec_key in ("description_md", "input_format_md", "output_format_md", "constraints_and_hints_md"):
            text = stmt[sec_key]
            outside_fences = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
            assert not raw_html_re.search(outside_fences), f"Raw HTML found in {ext_id}.{sec_key}: {text}"

        asset_urls = asset_url_re.findall(stmt["description_md"])
        assert len(asset_urls) >= 1, f"Expected rewritten /api/v1/assets/ link in {ext_id}: {stmt['description_md']}"
        for asset_path in asset_urls:
            a_resp = client.get(asset_path)
            assert a_resp.status_code == 200, (ext_id, asset_path, a_resp.status_code)
            assert a_resp.headers["content-type"].startswith("image/png"), (ext_id, a_resp.headers)
            assert a_resp.content.startswith(b"\x89PNG\r\n\x1a\n"), f"Asset {asset_path} is not valid PNG"

    p1001_tags = {t["name"] for t in by_ext["P1001"]["tags"]}
    assert {"模拟", "数学"}.issubset(p1001_tags), p1001_tags
    cf1900a_tags = {t["name"] for t in by_ext["1900A"]["tags"]}
    assert {"贪心", "模拟"}.issubset(cf1900a_tags), cf1900a_tags

print("[PASS] Live alg-crawl convert + push verified across Luogu, Codeforces, and AtCoder (including SVG->PNG asset retrieval and zero raw HTML)")
PY
pass "Live-container alg-crawl convert + push integration verified against real MySQL/API"

echo "=== 5. Audit live API logs for zero secret or plaintext token leaks ==="
docker logs "$api_cid" >"$TMP_ROOT/api.log" 2>&1
python3 - "$TMP_ROOT/api.log" "$ENV_FILE" <<'PY'
import pathlib, re, sys

raw = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
env_path = pathlib.Path(sys.argv[2])
secret_keys = {
    "MYSQL_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "REDIS_CACHE_PASSWORD",
    "REDIS_MQ_PASSWORD",
    "SESSION_SECRET_SALT",
    "BOOTSTRAP_SUPER_ADMIN_PASSWORD",
}
for line in env_path.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        if k in secret_keys and v:
            assert v not in raw, f"Secret {k} leaked in api container logs"

leaked_tokens = re.findall(r"alg_imp_[A-Za-z0-9_-]{20,}", raw)
assert not leaked_tokens, f"Plaintext import token leaked in api logs: {leaked_tokens[:3]}"
print("[PASS] API log audit passed with zero secret or plaintext token leaks")
PY

echo "=== 6. Tear down and assert zero leftover Docker resources ==="
cleanup_stack
assert_zero_leftovers
echo "ALL S5 STANDALONE CRAWLER TOOLCHAIN CHECKS PASSED"
