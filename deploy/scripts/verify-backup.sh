#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

REPO_VOLUME=""
REPO_DIR=""
REPO_SUBPATH="restic-repo"
RESTIC_PASSWORD_ARG=""
ENV_FILE=""
BACKUP_IMAGE="${BACKUP_IMAGE:-algorithm-platform-backup:local}"
MYSQL_IMAGE="${MYSQL_IMAGE:-mysql:8.0}"
MYSQL_DATABASE_ARG=""
SAMPLE_BUNDLES=50

usage() {
  cat <<'EOF'
Usage: verify-backup.sh [options]

Performs a repeatable, non-destructive disaster recovery restore drill:
  1. Mounts the restic backup repository read-only (--no-lock) and extracts the
     latest snapshot into a temporary directory.
  2. Verifies ephemeral /data/staging and /data/exports are absent from the snapshot.
  3. Boots an ephemeral MySQL 8 container (zero host ports), replays the extracted
     SQL dump, and verifies core table row counts (organizations, users, problems,
     test_bundles, submissions) are all non-empty (> 0).
  4. Verifies sampled test_bundles manifest.json + case/SPJ files (and attached
     media_assets) exist on disk and match their recorded SHA-256 digests.
  5. Destroys the ephemeral container, network, and temp directory on EXIT.

Options:
  --repo-volume <name>     Docker named volume containing the restic repository
  --repo-dir <path>        Host directory containing the restic repository
  --repo-subpath <path>    Subpath inside --repo-volume (default: restic-repo)
  --restic-password <pw>   Restic repository password (or set RESTIC_PASSWORD / --env-file)
  --env-file <path>        Env file containing RESTIC_PASSWORD / MYSQL_DATABASE / BACKUPS_VOLUME
  --backup-image <image>   Backup image with restic (default: algorithm-platform-backup:local)
  --mysql-image <image>    MySQL 8 image for ephemeral restore (default: mysql:8.0)
  --mysql-database <name>  Database name to verify (default: algorithm_platform)
  --sample-bundles <N>     Max test_bundles rows to verify; 0 = all (default: 50)
  -h, --help               Show this help
EOF
}

pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-volume)
      [[ $# -ge 2 ]] || fail "--repo-volume requires a value"
      REPO_VOLUME="$2"
      shift 2
      ;;
    --repo-dir)
      [[ $# -ge 2 ]] || fail "--repo-dir requires a value"
      REPO_DIR="$2"
      shift 2
      ;;
    --repo-subpath)
      [[ $# -ge 2 ]] || fail "--repo-subpath requires a value"
      REPO_SUBPATH="$2"
      shift 2
      ;;
    --restic-password)
      [[ $# -ge 2 ]] || fail "--restic-password requires a value"
      RESTIC_PASSWORD_ARG="$2"
      shift 2
      ;;
    --env-file)
      [[ $# -ge 2 ]] || fail "--env-file requires a value"
      ENV_FILE="$2"
      shift 2
      ;;
    --backup-image)
      [[ $# -ge 2 ]] || fail "--backup-image requires a value"
      BACKUP_IMAGE="$2"
      shift 2
      ;;
    --mysql-image)
      [[ $# -ge 2 ]] || fail "--mysql-image requires a value"
      MYSQL_IMAGE="$2"
      shift 2
      ;;
    --mysql-database)
      [[ $# -ge 2 ]] || fail "--mysql-database requires a value"
      MYSQL_DATABASE_ARG="$2"
      shift 2
      ;;
    --sample-bundles)
      [[ $# -ge 2 ]] || fail "--sample-bundles requires a value"
      SAMPLE_BUNDLES="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "Unknown argument: $1"
      ;;
  esac
done

read_env_key() {
  local file="$1"
  local target_key="$2"
  local line val
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^[[:space:]]*# || -z "${line// }" ]]; then
      continue
    fi
    if [[ "$line" == "${target_key}="* ]]; then
      val="${line#*=}"
      if [[ "$val" == \"*\" && "$val" == *\" ]]; then
        val="${val:1:${#val}-2}"
      elif [[ "$val" == \'*\' && "$val" == *\' ]]; then
        val="${val:1:${#val}-2}"
      fi
      printf '%s' "$val"
      return 0
    fi
  done < "$file"
  return 1
}

if [[ -n "$ENV_FILE" ]]; then
  [[ -f "$ENV_FILE" ]] || fail "Env file not found: $ENV_FILE"
  if [[ -z "$RESTIC_PASSWORD_ARG" && -z "${RESTIC_PASSWORD:-}" ]]; then
    RESTIC_PASSWORD_ARG="$(read_env_key "$ENV_FILE" "RESTIC_PASSWORD" || true)"
  fi
  if [[ -z "$MYSQL_DATABASE_ARG" ]]; then
    MYSQL_DATABASE_ARG="$(read_env_key "$ENV_FILE" "MYSQL_DATABASE" || true)"
  fi
  if [[ -z "$REPO_VOLUME" && -z "$REPO_DIR" ]]; then
    env_backups_vol="$(read_env_key "$ENV_FILE" "BACKUPS_VOLUME" || true)"
    if [[ -n "$env_backups_vol" ]]; then
      case "$env_backups_vol" in
        /*|./*|../*) REPO_DIR="$env_backups_vol" ;;
        *) REPO_VOLUME="$env_backups_vol" ;;
      esac
    fi
  fi
fi

if [[ -n "$REPO_VOLUME" && -n "$REPO_DIR" ]]; then
  fail "Specify at most one of --repo-volume or --repo-dir"
fi
if [[ -z "$REPO_VOLUME" && -z "$REPO_DIR" ]]; then
  fail "Either --repo-volume or --repo-dir (or --env-file with BACKUPS_VOLUME) is required"
fi

EFFECTIVE_RESTIC_PASSWORD="${RESTIC_PASSWORD_ARG:-${RESTIC_PASSWORD:-}}"
[[ -n "$EFFECTIVE_RESTIC_PASSWORD" ]] || fail "Restic password is required (--restic-password, RESTIC_PASSWORD, or --env-file)"
MYSQL_DATABASE="${MYSQL_DATABASE_ARG:-${MYSQL_DATABASE:-algorithm_platform}}"

if [[ ! "$SAMPLE_BUNDLES" =~ ^[0-9]+$ ]]; then
  fail "--sample-bundles must be a non-negative integer (got '$SAMPLE_BUNDLES')"
fi

if [[ -n "$REPO_DIR" ]]; then
  [[ -d "$REPO_DIR" ]] || fail "Repository directory not found: $REPO_DIR"
  REPO_DIR="$(cd "$REPO_DIR" && pwd)"
fi

if [[ -n "${TMPDIR:-}" ]]; then
  mkdir -p "$TMPDIR"
fi
TMP_ROOT="$(mktemp -d)"
RESTORE_DIR="${TMP_ROOT}/restore"
RESTIC_ENV_FILE="${TMP_ROOT}/restic.env"
mkdir -p "$RESTORE_DIR"

DRILL_ID="verify-backup-$$-$(date +%s)"
DRILL_NET="${DRILL_ID}-net"
DRILL_MYSQL="${DRILL_ID}-mysql"

cleanup() {
  local rc=$?
  set +e
  docker rm -fv "$DRILL_MYSQL" >/dev/null 2>&1 || true
  docker network rm "$DRILL_NET" >/dev/null 2>&1 || true
  rm -rf "$TMP_ROOT" >/dev/null 2>&1 || true
  exit "$rc"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT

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

if ! docker image inspect "$BACKUP_IMAGE" >/dev/null 2>&1; then
  docker_build_with_proxy -t "$BACKUP_IMAGE" "$REPO_ROOT/deploy/backup" >/dev/null
fi

REPO_MOUNT_SPEC=""
CONTAINER_REPO_PATH=""
if [[ -n "$REPO_VOLUME" ]]; then
  REPO_MOUNT_SPEC="${REPO_VOLUME}:/backups:ro"
  if [[ "$REPO_SUBPATH" == "." || -z "$REPO_SUBPATH" ]]; then
    CONTAINER_REPO_PATH="/backups"
  else
    CONTAINER_REPO_PATH="/backups/${REPO_SUBPATH#/}"
  fi
else
  REPO_MOUNT_SPEC="${REPO_DIR}:/backups:ro"
  if [[ -f "${REPO_DIR}/config" ]]; then
    CONTAINER_REPO_PATH="/backups"
  elif [[ -f "${REPO_DIR}/${REPO_SUBPATH#/}/config" ]]; then
    CONTAINER_REPO_PATH="/backups/${REPO_SUBPATH#/}"
  else
    fail "No restic repository config found in ${REPO_DIR} or ${REPO_DIR}/${REPO_SUBPATH#/}"
  fi
fi

umask 077
{
  printf 'RESTIC_REPOSITORY=%s\n' "$CONTAINER_REPO_PATH"
  printf 'RESTIC_PASSWORD=%s\n' "$EFFECTIVE_RESTIC_PASSWORD"
  printf 'RESTIC_CACHE_DIR=/tmp/restic-cache\n'
} > "$RESTIC_ENV_FILE"
chmod 600 "$RESTIC_ENV_FILE"

run_restic_ro() {
  docker run --rm \
    --user "$(id -u):$(id -g)" \
    --env-file "$RESTIC_ENV_FILE" \
    -v "$REPO_MOUNT_SPEC" \
    -v "${RESTORE_DIR}:/restore:rw" \
    --entrypoint restic \
    "$BACKUP_IMAGE" \
    --no-lock --no-cache "$@"
}

echo "=== 1. Inspect latest restic snapshot (read-only) ==="
SNAPSHOTS_JSON_FILE="${TMP_ROOT}/snapshots.json"
run_restic_ro snapshots --latest 1 --json > "$SNAPSHOTS_JSON_FILE"
LATEST_SNAPSHOT_ID="$(python3 - "$SNAPSHOTS_JSON_FILE" <<'PY'
import json, pathlib, sys
items = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")) or []
if not items:
    sys.exit(1)
snap = items[-1]
print(snap.get("short_id") or snap.get("id") or "")
PY
)" || fail "No restic snapshots found in repository"
[[ -n "$LATEST_SNAPSHOT_ID" ]] || fail "Failed to resolve latest restic snapshot ID"
pass "Resolved latest restic snapshot: $LATEST_SNAPSHOT_ID"

echo "=== 2. Verify ephemeral /data/staging and /data/exports are absent from snapshot ==="
SNAPSHOT_PATHS_FILE="${TMP_ROOT}/snapshot-paths.txt"
run_restic_ro ls "$LATEST_SNAPSHOT_ID" > "$SNAPSHOT_PATHS_FILE"
python3 - "$SNAPSHOT_PATHS_FILE" <<'PY'
import pathlib, sys
forbidden = []
with pathlib.Path(sys.argv[1]).open("r", encoding="utf-8", errors="replace") as fh:
    for raw in fh:
        p = raw.strip()
        if p == "/data/staging" or p.startswith("/data/staging/") or p == "/data/exports" or p.startswith("/data/exports/"):
            forbidden.append(p)
if forbidden:
    raise SystemExit(f"Found forbidden ephemeral paths in restic snapshot: {forbidden[:10]}")
PY
pass "Confirmed /data/staging and /data/exports are absent from restic snapshot $LATEST_SNAPSHOT_ID"

echo "=== 3. Restore snapshot $LATEST_SNAPSHOT_ID into temporary directory ==="
run_restic_ro restore "$LATEST_SNAPSHOT_ID" --target /restore >/dev/null
if [[ -e "${RESTORE_DIR}/data/staging" || -e "${RESTORE_DIR}/data/exports" ]]; then
  fail "Restored tree unexpectedly contains data/staging or data/exports"
fi

mapfile -t sql_dumps < <(find "$RESTORE_DIR" -type f -name '*.sql' | sort)
if [[ ${#sql_dumps[@]} -eq 0 ]]; then
  fail "No SQL dump file found in restored snapshot $LATEST_SNAPSHOT_ID"
fi
if [[ ${#sql_dumps[@]} -gt 1 ]]; then
  fail "Expected 1 SQL dump file in restored snapshot, found ${#sql_dumps[@]}: ${sql_dumps[*]}"
fi
SQL_DUMP_FILE="${sql_dumps[0]}"
SQL_DUMP_BYTES="$(wc -c < "$SQL_DUMP_FILE" | tr -d ' ')"
[[ "$SQL_DUMP_BYTES" -gt 0 ]] || fail "Restored SQL dump file is empty: $SQL_DUMP_FILE"
pass "Restored snapshot ($SQL_DUMP_BYTES byte SQL dump + immutable data files)"

echo "=== 4. Boot ephemeral MySQL 8 container and replay SQL dump ==="
EPHEMERAL_ROOT_PW="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
docker network create --internal "$DRILL_NET" >/dev/null
docker run -d \
  --name "$DRILL_MYSQL" \
  --network "$DRILL_NET" \
  -e "MYSQL_ROOT_PASSWORD=${EPHEMERAL_ROOT_PW}" \
  -e "TZ=UTC" \
  "$MYSQL_IMAGE" \
  --character-set-server=utf8mb4 \
  --collation-server=utf8mb4_0900_ai_ci \
  --default-time-zone=+00:00 \
  --ngram-token-size=2 \
  --innodb-buffer-pool-size=128M >/dev/null

ready=0
for _ in $(seq 1 90); do
  if docker exec -e "MYSQL_PWD=${EPHEMERAL_ROOT_PW}" "$DRILL_MYSQL" \
    mysql -h 127.0.0.1 -u root -e "SELECT 1" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" -ne 1 ]]; then
  docker logs "$DRILL_MYSQL" >&2 || true
  fail "Timed out waiting for ephemeral MySQL 8 container to become ready"
fi

docker exec -i -e "MYSQL_PWD=${EPHEMERAL_ROOT_PW}" "$DRILL_MYSQL" \
  mysql --default-character-set=utf8mb4 -u root < "$SQL_DUMP_FILE"
pass "Replayed SQL dump into ephemeral MySQL 8 container ($DRILL_MYSQL)"

echo "=== 5. Verify core table row counts in restored database ==="
table_counts_tsv="$(docker exec -e "MYSQL_PWD=${EPHEMERAL_ROOT_PW}" "$DRILL_MYSQL" \
  mysql -N -B -u root "$MYSQL_DATABASE" -e "
    SELECT 'organizations', COUNT(*) FROM organizations
    UNION ALL SELECT 'users', COUNT(*) FROM users
    UNION ALL SELECT 'problems', COUNT(*) FROM problems
    UNION ALL SELECT 'test_bundles', COUNT(*) FROM test_bundles
    UNION ALL SELECT 'submissions', COUNT(*) FROM submissions
    UNION ALL SELECT 'alembic_version', COUNT(*) FROM alembic_version
    UNION ALL SELECT 'total_tables', COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name <> 'alembic_version';
  ")"

python3 - "$table_counts_tsv" <<'PY'
import sys

counts = {}
for line in sys.argv[1].splitlines():
    line = line.strip()
    if not line:
        continue
    name, raw_cnt = line.split("\t", 1)
    counts[name] = int(raw_cnt)

required = ("organizations", "users", "problems", "test_bundles", "submissions", "alembic_version")
for tbl in required:
    if tbl not in counts:
        raise SystemExit(f"Missing count for core table {tbl}")
    if counts[tbl] <= 0:
        raise SystemExit(f"Expected core table {tbl} to be non-empty, got {counts[tbl]}")

if counts.get("total_tables", 0) < 20:
    raise SystemExit(f"Expected restored schema to contain at least 20 tables, got {counts.get('total_tables')}")

summary = ", ".join(f"{tbl}={counts[tbl]}" for tbl in (*required, "total_tables"))
print(f"[PASS] Verified restored core table row counts: {summary}")
PY

echo "=== 6. Verify test_bundles manifest.json + SHA-256 files and attached media_assets ==="
bundle_limit_sql=""
if [[ "$SAMPLE_BUNDLES" -gt 0 ]]; then
  bundle_limit_sql="LIMIT ${SAMPLE_BUNDLES}"
fi

BUNDLES_TSV_FILE="${TMP_ROOT}/bundles.tsv"
docker exec -e "MYSQL_PWD=${EPHEMERAL_ROOT_PW}" "$DRILL_MYSQL" \
  mysql -N -B -u root "$MYSQL_DATABASE" -e "
    SELECT id, bundle_id, version, checker_type, testcase_count, manifest_sha256, storage_path
    FROM test_bundles
    ORDER BY id ASC
    ${bundle_limit_sql};
  " > "$BUNDLES_TSV_FILE"

ASSETS_TSV_FILE="${TMP_ROOT}/assets.tsv"
docker exec -e "MYSQL_PWD=${EPHEMERAL_ROOT_PW}" "$DRILL_MYSQL" \
  mysql -N -B -u root "$MYSQL_DATABASE" -e "
    SELECT id, public_id, sha256, storage_rel_path
    FROM media_assets
    WHERE status = 'attached'
    ORDER BY id ASC
    LIMIT 50;
  " > "$ASSETS_TSV_FILE"

python3 - "$RESTORE_DIR" "$BUNDLES_TSV_FILE" "$ASSETS_TSV_FILE" <<'PY'
import hashlib
import json
import pathlib
import sys

restore_root = pathlib.Path(sys.argv[1]).resolve()
testcases_root = (restore_root / "data" / "testcases").resolve()
assets_root = (restore_root / "data" / "assets").resolve()
bundles_raw = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
assets_raw = pathlib.Path(sys.argv[3]).read_text(encoding="utf-8")

def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def safe_resolve(base: pathlib.Path, rel: str) -> pathlib.Path:
    cleaned = rel.strip().lstrip("/")
    if not cleaned or ".." in pathlib.PurePosixPath(cleaned).parts:
        raise SystemExit(f"Unsafe relative path in backup metadata: {rel!r}")
    candidate = (base / cleaned).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise SystemExit(f"Path escapes restore root: {rel!r}") from exc
    return candidate

bundle_lines = [l for l in bundles_raw.splitlines() if l.strip()]
if not bundle_lines:
    raise SystemExit("Expected at least one test_bundles row to verify")

verified_bundles = 0
verified_case_files = 0
for line in bundle_lines:
    bid, bundle_id, version, checker_type, tc_count_raw, manifest_sha, storage_path = line.split("\t")
    tc_count = int(tc_count_raw)
    bundle_dir = safe_resolve(testcases_root, storage_path)
    if not bundle_dir.is_dir():
        raise SystemExit(f"test_bundle id={bid} ({bundle_id}/v{version}): missing dir {bundle_dir}")

    manifest_path = safe_resolve(bundle_dir, "manifest.json")
    if not manifest_path.is_file():
        raise SystemExit(f"test_bundle id={bid}: missing manifest.json at {manifest_path}")

    actual_manifest_sha = sha256_file(manifest_path)
    if actual_manifest_sha != manifest_sha.lower():
        raise SystemExit(
            f"test_bundle id={bid}: manifest.json sha256 mismatch "
            f"(expected {manifest_sha.lower()}, got {actual_manifest_sha})"
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "1.0":
        raise SystemExit(f"test_bundle id={bid}: unexpected manifest schema_version={manifest.get('schema_version')!r}")
    cases = manifest.get("cases")
    if not isinstance(cases, list) or len(cases) != tc_count or len(cases) == 0:
        raise SystemExit(f"test_bundle id={bid}: case count mismatch (db={tc_count}, manifest={len(cases) if isinstance(cases, list) else 'invalid'})")

    for idx, case in enumerate(cases, start=1):
        for kind, path_key, sha_key in (
            ("input", "input_file", "input_sha256"),
            ("output", "output_file", "output_sha256"),
        ):
            rel_file = case.get(path_key)
            exp_sha = case.get(sha_key)
            if not isinstance(rel_file, str) or not isinstance(exp_sha, str) or not exp_sha:
                raise SystemExit(f"test_bundle id={bid} case #{idx}: missing {path_key}/{sha_key}")
            fp = safe_resolve(bundle_dir, rel_file)
            if not fp.is_file():
                raise SystemExit(f"test_bundle id={bid} case #{idx}: missing {kind} file {fp}")
            act_sha = sha256_file(fp)
            if act_sha != exp_sha.lower():
                raise SystemExit(
                    f"test_bundle id={bid} case #{idx} {kind} sha256 mismatch "
                    f"(expected {exp_sha.lower()}, got {act_sha})"
                )
            verified_case_files += 1

    checker = manifest.get("checker") if isinstance(manifest.get("checker"), dict) else {}
    spj_source = checker.get("spj_source")
    if checker_type == "custom_spj" or checker.get("mode") == "custom_spj" or spj_source:
        spj_rel = spj_source or "spj/checker.cpp"
        spj_exp_sha = checker.get("spj_sha256")
        if not isinstance(spj_exp_sha, str) or not spj_exp_sha:
            raise SystemExit(f"test_bundle id={bid}: custom_spj missing spj_sha256 in manifest.json")
        spj_path = safe_resolve(bundle_dir, spj_rel)
        if not spj_path.is_file():
            raise SystemExit(f"test_bundle id={bid}: missing SPJ file {spj_path}")
        spj_act_sha = sha256_file(spj_path)
        if spj_act_sha != spj_exp_sha.lower():
            raise SystemExit(
                f"test_bundle id={bid}: SPJ sha256 mismatch "
                f"(expected {spj_exp_sha.lower()}, got {spj_act_sha})"
            )

    verified_bundles += 1

asset_lines = [l for l in assets_raw.splitlines() if l.strip()]
verified_assets = 0
for line in asset_lines:
    aid, pub_id, exp_sha, storage_rel = line.split("\t")
    asset_path = safe_resolve(assets_root, storage_rel)
    if not asset_path.is_file():
        raise SystemExit(f"media_asset id={aid} ({pub_id}): missing file {asset_path}")
    act_sha = sha256_file(asset_path)
    if act_sha != exp_sha.lower():
        raise SystemExit(
            f"media_asset id={aid} ({pub_id}): sha256 mismatch "
            f"(expected {exp_sha.lower()}, got {act_sha})"
        )
    verified_assets += 1

print(
    f"[PASS] Verified {verified_bundles} test_bundle(s) ({verified_case_files} testcase files) "
    f"and {verified_assets} attached media_asset(s) match SHA-256 digests"
)
PY

pass "Restore drill succeeded cleanly for snapshot $LATEST_SNAPSHOT_ID"
