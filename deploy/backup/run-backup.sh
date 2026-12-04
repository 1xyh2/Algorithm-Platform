#!/usr/bin/env bash
set -euo pipefail

BACKUP_SCHEDULE_TIME="${BACKUP_SCHEDULE_TIME:-03:30}"
BACKUP_KEEP_DAILY="${BACKUP_KEEP_DAILY:-7}"
BACKUP_KEEP_WEEKLY="${BACKUP_KEEP_WEEKLY:-4}"
BACKUPS_DIR="${BACKUPS_DIR:-/backups}"
RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-${BACKUPS_DIR}/restic-repo}"
RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/tmp/restic-cache}"
RESTIC_HOST="${RESTIC_HOST:-algorithm-platform-backup}"
MYSQL_HOST="${MYSQL_HOST:-mysql}"
MYSQL_PORT="${MYSQL_PORT:-3306}"
MYSQL_DATABASE="${MYSQL_DATABASE:-algorithm_platform}"
MYSQL_USER="${MYSQL_USER:-algo_app}"
TESTCASES_DIR="${TESTCASES_DIR:-/data/testcases}"
ASSETS_DIR="${ASSETS_DIR:-/data/assets}"
LOCK_FILE="${BACKUPS_DIR}/.backup.lock"

export RESTIC_REPOSITORY
export RESTIC_CACHE_DIR

STOP_REQUESTED=0
STOP_SIGNAL_CODE=143
SLEEP_PID=""
ACTIVE_CHILD_PID=""
WORK_DIR=""
DUMP_STAGE_DIR=""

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

cleanup_work_dir() {
  if [[ -n "${WORK_DIR:-}" && -d "$WORK_DIR" ]]; then
    rm -rf "$WORK_DIR"
  fi
  WORK_DIR=""
  if [[ -n "${DUMP_STAGE_DIR:-}" && -d "$DUMP_STAGE_DIR" ]]; then
    rm -rf "$DUMP_STAGE_DIR"
  fi
  DUMP_STAGE_DIR=""
}

terminate_active_child() {
  local pid="$1"
  [[ -n "$pid" ]] || return 0
  kill -TERM "$pid" 2>/dev/null || true
  local i=0
  while kill -0 "$pid" 2>/dev/null && (( i < 50 )); do
    sleep 0.1
    i=$(( i + 1 ))
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL "$pid" 2>/dev/null || true
  fi
  wait "$pid" 2>/dev/null || true
}

run_interruptible() {
  if [[ "$STOP_REQUESTED" -ne 0 ]]; then
    return "$STOP_SIGNAL_CODE"
  fi
  "$@" &
  ACTIVE_CHILD_PID=$!
  if [[ "$STOP_REQUESTED" -ne 0 ]]; then
    terminate_active_child "$ACTIVE_CHILD_PID"
    ACTIVE_CHILD_PID=""
    return "$STOP_SIGNAL_CODE"
  fi
  local rc=0
  while true; do
    if wait "$ACTIVE_CHILD_PID"; then
      rc=0
      break
    else
      rc=$?
    fi
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      terminate_active_child "$ACTIVE_CHILD_PID"
      ACTIVE_CHILD_PID=""
      return "$STOP_SIGNAL_CODE"
    fi
    if ! kill -0 "$ACTIVE_CHILD_PID" 2>/dev/null; then
      break
    fi
  done
  ACTIVE_CHILD_PID=""
  return "$rc"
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
  local err_file err_out
  err_file="$(mktemp "${WORK_DIR}/restic-init-err.XXXXXX")" || {
    log_json "error" "failed to create temp file for restic repo check"
    return 1
  }
  if run_interruptible restic cat config >/dev/null 2>"$err_file"; then
    rm -f "$err_file"
    return 0
  fi
  if [[ "$STOP_REQUESTED" -ne 0 ]]; then
    rm -f "$err_file"
    return "$STOP_SIGNAL_CODE"
  fi

  err_out="$(cat "$err_file" 2>/dev/null || true)"
  rm -f "$err_file"

  local should_init=0
  if [[ "$RESTIC_REPOSITORY" == /* && ! -f "${RESTIC_REPOSITORY}/config" ]]; then
    if ! mkdir -p "$RESTIC_REPOSITORY" 2>/dev/null; then
      log_json "error" "failed to create restic repository directory" \
        --arg repository "$(redact_text "$RESTIC_REPOSITORY")"
      return 1
    fi
    should_init=1
  elif grep -qiE 'Is there a repository|does not exist|no such file|unable to open config file' <<<"$err_out"; then
    should_init=1
  fi

  if [[ "$should_init" -eq 0 ]]; then
    log_json "error" "failed to open existing restic repository" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  err_file="$(mktemp "${WORK_DIR}/restic-init-err.XXXXXX")" || {
    log_json "error" "failed to create temp file for restic init"
    return 1
  }
  if ! run_interruptible restic init >/dev/null 2>"$err_file"; then
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      rm -f "$err_file"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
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
  err_file="$(mktemp "${WORK_DIR}/restic-remote-err.XXXXXX")" || {
    log_json "error" "failed to create temp file for remote restic sync"
    return 1
  }

  if ! run_interruptible env \
    RESTIC_REPOSITORY="$remote_repo" \
    RESTIC_PASSWORD="$remote_pw" \
    restic cat config >/dev/null 2>"$err_file"; then
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      rm -f "$err_file"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    if [[ "$remote_repo" == /* && ! -f "${remote_repo}/config" ]] || \
      grep -qiE 'Is there a repository|does not exist|no such file|unable to open config file' <<<"$err_out"; then
      if [[ "$remote_repo" == /* ]]; then
        if ! mkdir -p "$remote_repo" 2>/dev/null; then
          rm -f "$err_file"
          log_json "error" "failed to create remote restic repository directory" \
            --arg remote_repository "$(redact_text "$remote_repo")"
          return 1
        fi
      fi
      if ! run_interruptible env \
        RESTIC_REPOSITORY="$remote_repo" \
        RESTIC_PASSWORD="$remote_pw" \
        RESTIC_FROM_REPOSITORY="$src_repo" \
        RESTIC_FROM_PASSWORD="$src_pw" \
        restic init --from-repo "$src_repo" --copy-chunker-params >/dev/null 2>"$err_file"; then
        if [[ "$STOP_REQUESTED" -ne 0 ]]; then
          rm -f "$err_file"
          return "$STOP_SIGNAL_CODE"
        fi
        err_out="$(cat "$err_file" 2>/dev/null || true)"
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

  if ! run_interruptible env \
    RESTIC_REPOSITORY="$remote_repo" \
    RESTIC_PASSWORD="$remote_pw" \
    RESTIC_FROM_REPOSITORY="$src_repo" \
    RESTIC_FROM_PASSWORD="$src_pw" \
    restic copy --from-repo "$src_repo" "$snapshot_id" >/dev/null 2>"$err_file"; then
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      rm -f "$err_file"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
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

write_last_success_json() {
  local timestamp_utc="$1"
  local snapshot_id="$2"
  local mysql_dump_bytes="$3"
  local duration_seconds="$4"
  local status_path="${BACKUPS_DIR}/last_success.json"
  local tmp_status err_file err_out

  err_file="$(mktemp "${WORK_DIR}/status-err.XXXXXX")" || {
    log_json "error" "failed to create temp error file while publishing backup status" \
      --arg status_path "$status_path"
    return 1
  }

  if ! tmp_status="$(mktemp "${BACKUPS_DIR}/.last_success.json.tmp.XXXXXX" 2>"$err_file")"; then
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    rm -f "$err_file"
    log_json "error" "failed to create temporary backup status file" \
      --arg status_path "$status_path" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  if ! jq -n \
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
    }' > "$tmp_status" 2>"$err_file"; then
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    rm -f "$tmp_status" "$err_file"
    log_json "error" "failed to write backup status file" \
      --arg status_path "$status_path" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  if ! chmod 0644 "$tmp_status" 2>"$err_file"; then
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    rm -f "$tmp_status" "$err_file"
    log_json "error" "failed to set permissions on backup status file" \
      --arg status_path "$status_path" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  if ! mv -fT "$tmp_status" "$status_path" 2>"$err_file"; then
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    rm -f "$tmp_status" "$err_file"
    log_json "error" "failed to publish backup status file" \
      --arg status_path "$status_path" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  rm -f "$err_file"
  return 0
}

run_backup_once() {
  validate_required_env || return 1

  if ! mkdir -p "$BACKUPS_DIR" "$RESTIC_CACHE_DIR" 2>/dev/null; then
    log_json "error" "failed to prepare backup directories" \
      --arg backups_dir "$BACKUPS_DIR" \
      --arg cache_dir "$RESTIC_CACHE_DIR"
    return 1
  fi

  if ! exec 9>"$LOCK_FILE" 2>/dev/null; then
    log_json "error" "failed to open backup lock file" \
      --arg lock_file "$LOCK_FILE"
    return 1
  fi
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

  WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/alg-backup-XXXXXX")" || {
    log_json "error" "failed to create backup working directory"
    return 1
  }
  if ! chmod 700 "$WORK_DIR"; then
    cleanup_work_dir
    log_json "error" "failed to secure backup working directory"
    return 1
  fi

  # Deterministic SQL dump staging path (safe because flock -n 9 is already held)
  # so restic sees identical target paths across cycles and matches the parent snapshot.
  DUMP_STAGE_DIR="${TMPDIR:-/tmp}/alg-backup-dump"
  rm -rf "$DUMP_STAGE_DIR"
  if ! mkdir -p "$DUMP_STAGE_DIR" || ! chmod 700 "$DUMP_STAGE_DIR"; then
    cleanup_work_dir
    log_json "error" "failed to prepare backup dump directory"
    return 1
  fi

  if ! ensure_restic_repo; then
    cleanup_work_dir
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      log_json "warn" "backup interrupted by signal"
      return "$STOP_SIGNAL_CODE"
    fi
    return 1
  fi

  local dump_file="${DUMP_STAGE_DIR}/${MYSQL_DATABASE}.sql"
  local err_file err_out
  err_file="$(mktemp "${WORK_DIR}/backup-step-err.XXXXXX")" || {
    cleanup_work_dir
    log_json "error" "failed to create temp error file"
    return 1
  }

  if ! run_interruptible env MYSQL_PWD="$MYSQL_PASSWORD" mysqldump \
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
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      cleanup_work_dir
      log_json "warn" "backup interrupted by signal during mysqldump"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    cleanup_work_dir
    log_json "error" "mysqldump failed" \
      --arg mysql_host "$MYSQL_HOST" \
      --arg mysql_database "$MYSQL_DATABASE" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  local mysql_dump_bytes
  mysql_dump_bytes="$(wc -c < "$dump_file" | tr -d ' ')"
  if [[ -z "$mysql_dump_bytes" || "$mysql_dump_bytes" -le 0 ]]; then
    cleanup_work_dir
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
    cleanup_work_dir
    log_json "error" "testcases directory not found" --arg path "$TESTCASES_DIR"
    return 1
  fi
  if [[ -d "$ASSETS_DIR" ]]; then
    backup_paths+=("$ASSETS_DIR")
  else
    cleanup_work_dir
    log_json "error" "assets directory not found" --arg path "$ASSETS_DIR"
    return 1
  fi

  local backup_out_file
  backup_out_file="$(mktemp "${WORK_DIR}/restic-backup-out.XXXXXX")" || {
    cleanup_work_dir
    log_json "error" "failed to create temp file for restic backup output"
    return 1
  }
  if ! run_interruptible restic backup \
    --json \
    --host "$RESTIC_HOST" \
    --tag mysql-first \
    --exclude /data/staging \
    --exclude /data/exports \
    --exclude '*/.tmp-*' \
    "${backup_paths[@]}" >"$backup_out_file" 2>"$err_file"; then
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      cleanup_work_dir
      log_json "warn" "backup interrupted by signal during restic backup"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    cleanup_work_dir
    log_json "error" "restic backup failed" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi

  local snapshot_id
  snapshot_id="$(jq -r 'select(.message_type == "summary") | .snapshot_id // empty' "$backup_out_file" | tail -n 1)"
  rm -f "$backup_out_file" "$dump_file"

  if [[ -z "$snapshot_id" ]]; then
    cleanup_work_dir
    log_json "error" "restic backup did not return a snapshot_id"
    return 1
  fi

  log_json "info" "restic snapshot created" \
    --arg snapshot_id "$snapshot_id" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes"

  if ! run_interruptible restic forget \
    --group-by "" \
    --keep-daily "$BACKUP_KEEP_DAILY" \
    --keep-weekly "$BACKUP_KEEP_WEEKLY" \
    --prune >/dev/null 2>"$err_file"; then
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      cleanup_work_dir
      log_json "warn" "backup interrupted by signal during restic forget"
      return "$STOP_SIGNAL_CODE"
    fi
    err_out="$(cat "$err_file" 2>/dev/null || true)"
    cleanup_work_dir
    log_json "error" "restic forget/prune failed" \
      --arg snapshot_id "$snapshot_id" \
      --arg detail "$(redact_text "$err_out")"
    return 1
  fi
  rm -f "$err_file"

  log_json "info" "restic retention prune completed" \
    --argjson keep_daily "$BACKUP_KEEP_DAILY" \
    --argjson keep_weekly "$BACKUP_KEEP_WEEKLY"

  if ! sync_remote_repository "$snapshot_id"; then
    cleanup_work_dir
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      log_json "warn" "backup interrupted by signal during remote sync"
      return "$STOP_SIGNAL_CODE"
    fi
    return 1
  fi

  end_epoch="$(date +%s)"
  duration_seconds=$(( end_epoch - start_epoch ))
  if [[ "$duration_seconds" -lt 0 ]]; then
    duration_seconds=0
  fi
  timestamp_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  if ! write_last_success_json "$timestamp_utc" "$snapshot_id" "$mysql_dump_bytes" "$duration_seconds"; then
    cleanup_work_dir
    return 1
  fi

  cleanup_work_dir
  log_json "info" "backup cycle completed" \
    --arg timestamp_utc "$timestamp_utc" \
    --arg snapshot_id "$snapshot_id" \
    --argjson mysql_dump_bytes "$mysql_dump_bytes" \
    --argjson duration_seconds "$duration_seconds" \
    --arg status "ok"
}

resolve_local_schedule_epoch() {
  local target_date="$1"
  local schedule_hhmm="$2"
  local target_key="${target_date} ${schedule_hhmm}:00"
  local candidate roundtrip utc_ref lo hi mid mid_local

  if candidate="$(date -d "$target_key" +%s 2>/dev/null)" && [[ -n "$candidate" ]]; then
    roundtrip="$(date -d "@${candidate}" '+%Y-%m-%d %H:%M')"
    if [[ "$roundtrip" == "${target_date} ${schedule_hhmm}" ]]; then
      printf '%s' "$candidate"
      return 0
    fi
  fi

  utc_ref="$(date -u -d "$target_key" +%s)"
  lo=$(( utc_ref - 57600 ))
  hi=$(( utc_ref + 115200 ))
  while (( lo < hi )); do
    mid=$(( (lo + hi) / 2 ))
    mid_local="$(date -d "@${mid}" '+%Y-%m-%d %H:%M:%S')"
    if [[ "$mid_local" < "$target_key" ]]; then
      lo=$(( mid + 1 ))
    else
      hi=$mid
    fi
  done
  printf '%s' "$lo"
}

next_target_epoch() {
  local now_epoch="${1:-$(date +%s)}"
  local today_str today_noon_utc candidate_date target_epoch day_offset
  today_str="$(date -d "@${now_epoch}" +%Y-%m-%d)"
  today_noon_utc="$(date -u -d "${today_str} 12:00:00" +%s)"
  for day_offset in 0 1 2; do
    candidate_date="$(date -u -d "@$(( today_noon_utc + day_offset * 86400 ))" +%Y-%m-%d)"
    target_epoch="$(resolve_local_schedule_epoch "$candidate_date" "$BACKUP_SCHEDULE_TIME")"
    if (( target_epoch > now_epoch )); then
      printf '%s' "$target_epoch"
      return 0
    fi
  done
  return 1
}

seconds_until_next_run() {
  local now_epoch="${1:-$(date +%s)}"
  local target_epoch
  target_epoch="$(next_target_epoch "$now_epoch")"
  printf '%s' "$(( target_epoch - now_epoch ))"
}

handle_signal() {
  local sig="${1:-TERM}"
  STOP_REQUESTED=1
  if [[ "$sig" == "INT" ]]; then
    STOP_SIGNAL_CODE=130
  else
    STOP_SIGNAL_CODE=143
  fi
  if [[ -n "$SLEEP_PID" ]]; then
    kill -TERM "$SLEEP_PID" 2>/dev/null || true
  fi
  if [[ -n "$ACTIVE_CHILD_PID" ]]; then
    kill -TERM "$ACTIVE_CHILD_PID" 2>/dev/null || true
  fi
}

run_daemon() {
  validate_required_env || exit 1
  validate_schedule_time || exit 1
  trap 'handle_signal TERM' TERM
  trap 'handle_signal INT' INT
  trap cleanup_work_dir EXIT

  log_json "info" "backup sidecar daemon started" \
    --arg schedule_time "$BACKUP_SCHEDULE_TIME" \
    --arg tz "${TZ:-UTC}" \
    --arg repository "$(redact_text "$RESTIC_REPOSITORY")"

  while [[ "$STOP_REQUESTED" -eq 0 ]]; do
    local now_epoch target_epoch sleep_secs next_run_iso
    now_epoch="$(date +%s)"
    target_epoch="$(next_target_epoch "$now_epoch")"
    sleep_secs=$(( target_epoch - now_epoch ))
    next_run_iso="$(date -u -d "@${target_epoch}" +%Y-%m-%dT%H:%M:%SZ)"
    log_json "info" "scheduled next backup run" \
      --arg next_run_utc "$next_run_iso" \
      --argjson sleep_seconds "$sleep_secs"

    sleep "$sleep_secs" &
    SLEEP_PID=$!
    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      kill -TERM "$SLEEP_PID" 2>/dev/null || true
    fi
    wait "$SLEEP_PID" || true
    SLEEP_PID=""

    if [[ "$STOP_REQUESTED" -ne 0 ]]; then
      break
    fi

    if ! run_backup_once; then
      if [[ "$STOP_REQUESTED" -ne 0 ]]; then
        break
      fi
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
    trap 'handle_signal TERM' TERM
    trap 'handle_signal INT' INT
    trap cleanup_work_dir EXIT
    local rc=0
    run_backup_once || rc=$?
    exit "$rc"
  fi

  run_daemon
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
