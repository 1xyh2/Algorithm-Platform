#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

ENV_EXAMPLE_FILE="${ENV_EXAMPLE_FILE:-$REPO_ROOT/.env.example}"
ENV_FILE="${ENV_FILE:-$REPO_ROOT/.env}"
FORCE=false

usage() {
  cat <<'EOF'
Usage: init-env.sh [--force]

Idempotently creates or updates .env from .env.example with strong random
credentials (chmod 600). Existing non-placeholder values are preserved unless
--force is specified.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      FORCE=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ ! -f "$ENV_EXAMPLE_FILE" ]]; then
  printf 'Template file not found: %s\n' "$ENV_EXAMPLE_FILE" >&2
  exit 1
fi

generate_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
    printf '\n'
  fi
}

is_secret_key() {
  case "$1" in
    MYSQL_ROOT_PASSWORD|MYSQL_PASSWORD|REDIS_CACHE_PASSWORD|REDIS_MQ_PASSWORD|JUDGE_SANDBOX_AUTH_TOKEN|SESSION_SECRET_SALT|FORTUNE_SECRET_SALT|BOOTSTRAP_SUPER_ADMIN_PASSWORD|RESTIC_PASSWORD)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

is_placeholder() {
  local val="$1"
  [[ -z "$val" || "$val" == CHANGE_ME_* ]]
}

umask 077
tmp_file="$(mktemp "${ENV_FILE}.tmp.XXXXXX")"
trap 'rm -f "$tmp_file"' EXIT

declare -A seen_keys=()

if [[ "$FORCE" == false && -f "$ENV_FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      seen_keys["$key"]=1
      if is_secret_key "$key" && is_placeholder "$val"; then
        val="$(generate_secret)"
      fi
      printf '%s=%s\n' "$key" "$val" >> "$tmp_file"
    else
      printf '%s\n' "$line" >> "$tmp_file"
    fi
  done < "$ENV_FILE"

  appended_header=false
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      if [[ -z "${seen_keys[$key]+x}" ]]; then
        if [[ "$appended_header" == false ]]; then
          printf '\n' >> "$tmp_file"
          appended_header=true
        fi
        if is_secret_key "$key" && is_placeholder "$val"; then
          val="$(generate_secret)"
        fi
        printf '%s=%s\n' "$key" "$val" >> "$tmp_file"
      fi
    fi
  done < "$ENV_EXAMPLE_FILE"
else
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      if is_secret_key "$key" && is_placeholder "$val"; then
        val="$(generate_secret)"
      fi
      printf '%s=%s\n' "$key" "$val" >> "$tmp_file"
    else
      printf '%s\n' "$line" >> "$tmp_file"
    fi
  done < "$ENV_EXAMPLE_FILE"
fi

chmod 600 "$tmp_file"
mv "$tmp_file" "$ENV_FILE"
trap - EXIT

ensure_host_data_dir() {
  local raw="$1"
  if [[ "$raw" == \"*\" && "$raw" == *\" ]]; then
    raw="${raw:1:${#raw}-2}"
  elif [[ "$raw" == \'*\' && "$raw" == *\' ]]; then
    raw="${raw:1:${#raw}-2}"
  fi
  case "$raw" in
    /*|./*|../*)
      local target="$raw"
      if [[ "$target" != /* ]]; then
        target="$(cd "$(dirname "$ENV_FILE")" && pwd)/$target"
      fi
      mkdir -p "$target"
      chmod 0755 "$target"
      if [[ "$(id -u)" -eq 0 ]]; then
        chown 65532:65532 "$target"
      fi
      ;;
  esac
}

while IFS= read -r line || [[ -n "$line" ]]; do
  if [[ "$line" =~ ^(JUDGE_TESTCASES_DIR|PLATFORM_ASSETS_DIR|JUDGE_STAGING_VOLUME|PLATFORM_EXPORTS_DIR|BACKUPS_VOLUME)=(.*)$ ]]; then
    ensure_host_data_dir "${BASH_REMATCH[2]}"
  fi
done < "$ENV_FILE"

printf 'Initialized %s (mode 600).\n' "$ENV_FILE"
