#!/usr/bin/env bash
set -euo pipefail

BACKUP_SCHEDULE_TIME="${BACKUP_SCHEDULE_TIME:-03:30}"
BACKUP_KEEP_DAILY="${BACKUP_KEEP_DAILY:-7}"
BACKUP_KEEP_WEEKLY="${BACKUP_KEEP_WEEKLY:-4}"
BACKUPS_DIR="${BACKUPS_DIR:-/backups}"
RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-${BACKUPS_DIR}/restic-repo}"
RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/tmp/restic-cache}"
MYSQL_HOST="${MYSQL_HOST:-mysql}"
MYSQL_PORT="${MYSQL_PORT:-3306}"
MYSQL_DATABASE="${MYSQL_DATABASE:-algorithm_platform}"
MYSQL_USER="${MYSQL_USER:-algo_app}"
TESTCASES_DIR="${TESTCASES_DIR:-/data/testcases}"
ASSETS_DIR="${ASSETS_DIR:-/data/assets}"
DUMP_WORK_DIR="/tmp/backup-mysql"
LOCK_FILE="${BACKUPS_DIR}/.backup.lock"

export RESTIC_REPOSITORY
export RESTIC_CACHE_DIR

STOP_REQUESTED=0
SLEEP_PID=""

redact_text() {
  local text="${1:-}"
  local secret
  for secret in \
    "${MYSQL_PASSWORD:-}" \
    "${RESTIC_PASSWORD:-}" \
    "${RESTIC_REMOTE_PASSWORD:-}" \
    "${AWS_SECRET_ACCESS_KEY:-}"; do
    if [[ -n "$secret" ]]; then
      text="${text//"$secret"/[REDACTED]}"
    fi
  done
  printf '%s' "$text" | sed -E 's|(://[^:/@[:space:]]+:)[^@[:space:]]+(@)|\1[REDACTED]\2|g'
}

log_json() {
  local level="$1"
  local msg="$2"
  shift 2
  local ts clean_msg
  ts="$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)"
  clean_msg="$(redact_text "$msg")"
  jq -cn \
    --arg ts "$ts" \
    --arg level "$level" \
    --arg service "backup" \
    --arg msg "$clean_msg" \
    "$@" \
    '$ARGS.named'
}

cleanup_dump_dir() {
  rm -rf "$DUMP_WORK_DIR"
}

validate_required_env() {
  local missing=()
  [[ -n "${MYSQL_HOST:-}" ]] || missing+=("MYSQL_HOST")
  [[ -n "${MYSQL_DATABASE:-}" ]] || missing+=("MYSQL_DATABASE")
  [[ -n "${MYSQL_USER:-}" ]] || missing+=("MYSQL_USER")
  [[ -n "${MYSQL_PASSWORD:-}" ]] || missing+=("MYSQL_PASSWORD")
  [[ -n "${RESTIC_REPOSITORY:-}" ]] || missing+=("RESTIC_REPOSITORY")
  [[ -n "${RESTIC_PASSWORD:-}" ]] || missing+=("RESTIC_PASSWORD")
  if [[ ${#missing[@]} -gt 0 ]]; then
    log_json "error" "missing required backup environment variables" \
      --arg missing "${missing[*]}"
    return 1
  fi
}

validate_schedule_time() {
  if [[ ! "$BACKUP_SCHEDULE_TIME" =~ ^([01][0-9]|2[0-3]):([0-5][0-9])$ ]]; then
    log_json "error" "invalid BACKUP_SCHEDULE_TIME format (expected HH:MM)" \
      --arg schedule_time "$BACKUP_SCHEDULE_TIME"
    return 1
  fi
}

ensure_restic_repo() {
  local err_file
  err_file="$(mktemp /tmp/restic-init-err.XXXXXX)"
  if restic cat config >/dev/null 2>"$err_file"; then
    rm -f "$err_file"
    return 0
  fi

  local err_out
  err_out="$(cat "$err_file" || true)"
  rm -f "$err_file"

  local should_init=0
  if [[ "$RESTIC_REPOSITORY" == /* && ! -f "${RESTIC_REPOSITORY}/config" ]]; then
    mkdir -p "$RESTIC_REPOSITORY"
    should_init=1
  elif grep -qiE 'Is there a repository|does not exist|no such file|unable to open config file' <<<"$err_out"; then
    should_init=1
  fi

  if [[ "$should_init" -eq 0 ]]; then
    log_json "error" "failed to open existing restic repository" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  err_file="$(mktemp /tmp/restic-init-err.XXXXXX)"
  if ! restic init >/dev/null 2>"$err_file"; then
    err_out="$(cat "$err_file" || true)"
    rm -f "$err_file"
    log_json "error" "restic init failed" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi
  rm -f "$err_file"
  log_json "info" "initialized restic repository" \
    --arg repository "$(redact_text "$RESTIC_REPOSITORY")"
}

sync_remote_repository() {
  local snapshot_id="$1"
  local remote_repo="${RESTIC_REMOTE_REPOSITORY:-}"
  if [[ -z "$remote_repo" ]]; then
    return 0
  fi

  local src_repo="$RESTIC_REPOSITORY"
  local src_pw="$RESTIC_PASSWORD"
  local remote_pw="${RESTIC_REMOTE_PASSWORD:-$src_pw}"
  local err_file err_out
  err_file="$(mktemp /tmp/restic-remote-err.XXXXXX)"

  if ! RESTIC_REPOSITORY="$remote_repo" RESTIC_PASSWORD="$remote_pw" \
    restic cat config >/dev/null 2>"$err_file"; then
    err_out="$(cat "$err_file" || true)"
    if [[ "$remote_repo" == /* && ! -f "${remote_repo}/config" ]] || \
      grep -qiE 'Is there a repository|does not exist|no such file|unable to open config file' <<<"$err_out"; then
      if [[ "$remote_repo" == /* ]]; then
        mkdir -p "$remote_repo"
      fi
      if ! RESTIC_REPOSITORY="$remote_repo" \
        RESTIC_PASSWORD="$remote_pw" \
        RESTIC_FROM_REPOSITORY="$src_repo" \
        RESTIC_FROM_PASSWORD="$src_pw" \
        restic init --from-repo "$src_repo" --copy-chunker-params >/dev/null 2>"$err_file"; then
        err_out="$(cat "$err_file" || true)"
        rm -f "$err_file"
        log_json "error" "remote restic init failed" \
          --arg remote_repository "$(redact_text "$remote_repo")" \
          --arg detail "$(redact_text "$err_out")"
        return 1
      fi
      log_json "info" "initialized remote restic repository" \
        --arg remote_repository "$(redact_text "$remote_repo")"
    else
      rm -f "$err_file"
      log_json "error" "failed to open remote restic repository" \
        --arg remote_repository "$(redact_text "$remote_repo")" \
        --arg detail "$(redact_text "$err_out")"
      return 1
    fi
  fi

  if ! RESTIC_REPOSITORY="$remote_repo" \
    RESTIC_PASSWORD="$remote_pw" \
    RESTIC_FROM_REPOSITORY="$src_repo" \
    RESTIC_FROM_PASSWORD="$src_pw" \
    restic copy --from-repo "$src_repo" "$snapshot_id" >/dev/null 2>"$err_file"; then
    err_out="$(cat "$err_file" || true)"
    rm -f "$err_file"
    log_json "error" "remote restic copy failed" \
      --arg snapshot_id "$snapshot_id" \
      --arg remote_repository "$(redact_text "$remote_repo")" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi
  rm -f "$err_file"
  log_json "info" "synced restic snapshot to remote repository" \
    --arg snapshot_id "$snapshot_id" \
    --arg remote_repository "$(redact_text "$remote_repo")"
}

run_backup_once() {
  validate_required_env || return 1

  mkdir -p "$BACKUPS_DIR" "$RESTIC_CACHE_DIR"

  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    log_json "warn" "another backup cycle is already running; skipping"
    exec 9>&-
    return 1
  fi

  local rc=0
  _run_backup_locked || rc=$?
  exec 9>&-
  return "$rc"
}

_run_backup_locked() {
  local start_epoch end_epoch duration_seconds timestamp_utc
  start_epoch="$(date +%s)"

  log_json "info" "starting mysql-first restic backup cycle" \
    --arg repository "$(redact_text "$RESTIC_REPOSITORY")" \
    --arg mysql_host "$MYSQL_HOST" \
    --arg mysql_database "$MYSQL_DATABASE"

  ensure_restic_repo || return 1

  cleanup_dump_dir
  mkdir -p "$DUMP_WORK_DIR"
  chmod 700 "$DUMP_WORK_DIR"

  local dump_file="${DUMP_WORK_DIR}/${MYSQL_DATABASE}.sql"
  local err_file err_out
  err_file="$(mktemp /tmp/backup-step-err.XXXXXX)"

  local dump_ok=1
  if ! MYSQL_PWD="$MYSQL_PASSWORD" mysqldump \
    --single-transaction \
    --routines \
    --triggers \
    --hex-blob \
    --default-character-set=utf8mb4 \
    --no-tablespaces \
    --set-gtid-purged=OFF \
    --ssl-mode=PREFERRED \
    --host="$MYSQL_HOST" \
    --port="$MYSQL_PORT" \
    --user="$MYSQL_USER" \
    --databases "$MYSQL_DATABASE" \
    --result-file="$dump_file" 2>"$err_file"; then
    dump_ok=0
  fi

  if [[ "$dump_ok" -eq 0 ]]; then
    err_out="$(cat "$err_file" || true)"
    rm -f "$err_file"
    cleanup_dump_dir
    log_json "error" "mysqldump failed" \
      --arg mysql_host "$MYSQL_HOST" \
      --arg mysql_database "$MYSQL_DATABASE" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  local mysql_dump_bytes
  mysql_dump_bytes="$(wc -c < "$dump_file" | tr -d ' ')"
  if [[ -z "$mysql_dump_bytes" || "$mysql_dump_bytes" -le 0 ]]; then
    rm -f "$err_file"
    cleanup_dump_dir
    log_json "error" "mysqldump produced an empty dump file" \
      --arg mysql_database "$MYSQL_DATABASE"
    return 1
  fi

  log_json "info" "mysql dump completed" \
    --arg mysql_database "$MYSQL_DATABASE" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes"

  local backup_paths=("$dump_file")
  if [[ -d "$TESTCASES_DIR" ]]; then
    backup_paths+=("$TESTCASES_DIR")
  else
    rm -f "$err_file"
    cleanup_dump_dir
    log_json "error" "testcases directory not found" --arg path "$TESTCASES_DIR"
    return 1
  fi
  if [[ -d "$ASSETS_DIR" ]]; then
    backup_paths+=("$ASSETS_DIR")
  else
    rm -f "$err_file"
    cleanup_dump_dir
    log_json "error" "assets directory not found" --arg path "$ASSETS_DIR"
    return 1
  fi

  local backup_out_file
  backup_out_file="$(mktemp /tmp/restic-backup-out.XXXXXX)"
  if ! restic backup \
    --json \
    --tag mysql-first \
    --exclude /data/staging \
    --exclude /data/exports \
    --exclude '*/.tmp-*' \
    "${backup_paths[@]}" >"$backup_out_file" 2>"$err_file"; then
    err_out="$(cat "$err_file" || true)"
    rm -f "$err_file" "$backup_out_file"
    cleanup_dump_dir
    log_json "error" "restic backup failed" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  local snapshot_id
  snapshot_id="$(jq -r 'select(.message_type == "summary") | .snapshot_id // empty' "$backup_out_file" | tail -n 1)"
  rm -f "$backup_out_file"
  cleanup_dump_dir

  if [[ -z "$snapshot_id" ]]; then
    rm -f "$err_file"
    log_json "error" "restic backup did not return a snapshot_id"
    return 1
  fi

  log_json "info" "restic snapshot created" \
    --arg snapshot_id "$snapshot_id" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes"

  if ! restic forget \
    --keep-daily "$BACKUP_KEEP_DAILY" \
    --keep-weekly "$BACKUP_KEEP_WEEKLY" \
    --prune >/dev/null 2>"$err_file"; then
    err_out="$(cat "$err_file" || true)"
    rm -f "$err_file"
    log_json "error" "restic forget/prune failed" \
      --arg snapshot_id "$snapshot_id" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi
  rm -f "$err_file"

  log_json "info" "restic retention prune completed" \
    --argjson keep_daily "$BACKUP_KEEP_DAILY" \
    --argjson keep_weekly "$BACKUP_KEEP_WEEKLY"

  sync_remote_repository "$snapshot_id" || return 1

  end_epoch="$(date +%s)"
  duration_seconds=$(( end_epoch - start_epoch ))
  if [[ "$duration_seconds" -lt 0 ]]; then
    duration_seconds=0
  fi
  timestamp_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  local tmp_status="${BACKUPS_DIR}/.last_success.json.tmp.$$"
  jq -n \
    --arg timestamp_utc "$timestamp_utc" \
    --arg completed_at "$timestamp_utc" \
    --arg snapshot_id "$snapshot_id" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes" \
    --argjson duration_seconds "$duration_seconds" \
    --arg status "ok" \
    '{
      timestamp_utc: $timestamp_utc,
      completed_at: $completed_at,
      snapshot_id: $snapshot_id,
      mysql_dump_bytes: $mysql_dump_bytes,
      duration_seconds: $duration_seconds,
      status: $status
    }' > "$tmp_status"
  chmod 0644 "$tmp_status"
  mv -f "$tmp_status" "${BACKUPS_DIR}/last_success.json"

  log_json "info" "backup cycle completed" \
    --arg timestamp_utc "$timestamp_utc" \
    --arg snapshot_id "$snapshot_id" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes" \
    --argjson duration_seconds "$duration_seconds" \
    --arg status "ok"
}

seconds_until_next_run() {
  local now_epoch today_str target_epoch tomorrow_str delta
  now_epoch="$(date +%s)"
  today_str="$(date +%Y-%m-%d)"
  target_epoch="$(date -d "${today_str} ${BACKUP_SCHEDULE_TIME}:00" +%s)"
  if [[ "$target_epoch" -le "$now_epoch" ]]; then
    tomorrow_str="$(date -d "${today_str} +1 day" +%Y-%m-%d)"
    target_epoch="$(date -d "${tomorrow_str} ${BACKUP_SCHEDULE_TIME}:00" +%s)"
  fi
  delta=$(( target_epoch - now_epoch ))
  if [[ "$delta" -lt 1 ]]; then
    delta=1
  fi
  printf '%s' "$delta"
}

handle_signal() {
  STOP_REQUESTED=1
  if [[ -n "$SLEEP_PID" ]]; then
    kill "$SLEEP_PID" 2>/dev/null || true
  fi
}

run_daemon() {
  validate_required_env || exit 1
  validate_schedule_time || exit 1
  trap handle_signal TERM INT
  trap cleanup_dump_dir EXIT

  log_json "info" "backup sidecar daemon started" \
    --arg schedule_time "$BACKUP_SCHEDULE_TIME" \
    --arg tz "${TZ:-UTC}" \
    --arg repository "$(redact_text "$RESTIC_REPOSITORY")"

  while [[ "$STOP_REQUESTED" -eq 0 ]]; do
    local sleep_secs next_run_iso
    sleep_secs="$(seconds_until_next_run)"
    next_run_iso="$(date -u -d "@$(( $(date +%s) + sleep_secs ))" +%Y-%m-%dT%H:%M:%SZ)"
    log_json "info" "scheduled next backup run" \
      --arg next_run_utc "$next_run_iso" \
      --argjson sleep_seconds "$sleep_secs"

    sleep "$sleep_secs" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" || true
    SLEEP_PID=""

    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      break
    fi

    if ! run_backup_once; then
      log_json "error" "scheduled backup cycle failed; waiting for next scheduled window"
    fi
  done

  log_json "info" "backup sidecar daemon stopped cleanly"
  exit 0
}

main() {
  local mode="daemon"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --once)
        mode="once"
        shift
        ;;
      -h|--help)
        cat <<'EOF'
Usage: run-backup.sh [--once]

Runs encrypted MySQL-first, files-second restic backups.
Without --once, stays running and executes daily at BACKUP_SCHEDULE_TIME (default 03:30).
EOF
        exit 0
        ;;
      *)
        log_json "error" "unknown argument" --arg arg "$1"
        exit 2
        ;;
    esac
  done

  if [[ "$mode" == "once" ]]; then
    trap cleanup_dump_dir EXIT
    run_backup_once
    exit $?
  fi

  run_daemon
}

main "$@"
