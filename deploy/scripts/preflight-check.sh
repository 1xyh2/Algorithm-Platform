#!/usr/bin/env bash
set -euo pipefail

KERNEL_RELEASE="${PREFLIGHT_UNAME_R:-$(uname -r)}"
CGROUP_ROOT="${PREFLIGHT_CGROUP_ROOT:-/sys/fs/cgroup}"

failures=0
warnings=0

pass() {
  printf '[PASS] %s\n' "$1"
}

warn() {
  printf '[WARN] %s\n' "$1"
  warnings=$((warnings + 1))
}

fail() {
  printf '[FAIL] %s\n' "$1" >&2
  if [[ -n "${2:-}" ]]; then
    printf '       Remediation: %s\n' "$2" >&2
  fi
  failures=$((failures + 1))
}

check_kernel() {
  if [[ ! "$KERNEL_RELEASE" =~ ^([0-9]+)\.([0-9]+) ]]; then
    fail "Unable to parse Linux kernel version from '$KERNEL_RELEASE'." \
         "Run on a Linux host with kernel >= 5.19 (recommended >= 6.1)."
    return
  fi

  local major=$((10#${BASH_REMATCH[1]}))
  local minor=$((10#${BASH_REMATCH[2]}))

  if (( major < 5 || (major == 5 && minor < 19) )); then
    fail "Linux kernel $KERNEL_RELEASE is below required minimum 5.19 (cgroup v2 memory.peak is unavailable)." \
         "Upgrade to Linux >= 5.19 (recommended >= 6.1, e.g., Debian 12, Ubuntu 22.04 HWE, or Ubuntu 24.04 LTS)."
  elif (( major == 5 || (major == 6 && minor < 1) )); then
    warn "Linux kernel $KERNEL_RELEASE meets minimum 5.19, but is below 6.1 (cgroup v2 pids.peak is unavailable)."
  else
    pass "Linux kernel $KERNEL_RELEASE (>= 6.1)"
  fi
}

check_cgroup_v2() {
  local controllers_file="$CGROUP_ROOT/cgroup.controllers"
  if [[ ! -r "$controllers_file" ]]; then
    fail "Unified cgroup v2 hierarchy not found at '$controllers_file'." \
         "Enable cgroup v2 (systemd.unified_cgroup_hierarchy=1) and ensure cgroup2 is mounted at /sys/fs/cgroup."
    return 1
  fi
  pass "Unified cgroup v2 hierarchy detected at $CGROUP_ROOT"

  local controllers
  controllers="$(cat "$controllers_file")"

  local missing=()
  local req
  for req in cpu memory pids; do
    if [[ " $controllers " != *" $req "* ]]; then
      missing+=("$req")
    fi
  done

  if (( ${#missing[@]} > 0 )); then
    fail "Missing required cgroup v2 controllers in $controllers_file: ${missing[*]} (found: $controllers)." \
         "Enable cpu, memory, and pids controllers in kernel config / boot parameters (remove cgroup_disable=...)."
  else
    pass "Required cgroup v2 controllers available: cpu memory pids"
  fi
}

is_mount_readonly() {
  local target="$1"
  local opts=""
  if command -v findmnt >/dev/null 2>&1; then
    opts="$(findmnt -n -o OPTIONS -T "$target" 2>/dev/null | head -n 1 || true)"
  elif [[ -r /proc/self/mounts ]]; then
    local resolved
    resolved="$(cd "$(dirname "$target")" && pwd -P)"
    opts="$(awk -v p="$resolved" '
      {
        mp = $2
        if (p == mp || mp == "/" || index(p, mp "/") == 1) {
          if (length(mp) > best_len) {
            best_len = length(mp)
            best_opts = $4
          }
        }
      }
      END { print best_opts }
    ' /proc/self/mounts)"
  fi
  [[ ",$opts," == *",ro,"* ]]
}

is_swap_file_writable() {
  local path="$1"
  [[ -r "$path" && -w "$path" ]] || return 1
  if is_mount_readonly "$path"; then
    return 1
  fi
  # Guard against root bypassing 0444 mode bits on simulated/mock cgroup dirs.
  local perms
  perms="$(stat -c '%A' "$path" 2>/dev/null || true)"
  [[ "$perms" == *w* ]]
}

check_swap_accounting() {
  # On Linux cgroup v2, memory.swap.max is typically exposed on child cgroups
  # (e.g. init.scope or system.slice) rather than the root /sys/fs/cgroup itself.
  local candidate=""
  local readonly_candidate=""
  local path
  for path in \
    "$CGROUP_ROOT/memory.swap.max" \
    "$CGROUP_ROOT/init.scope/memory.swap.max" \
    "$CGROUP_ROOT/system.slice/memory.swap.max" \
    "$CGROUP_ROOT/user.slice/memory.swap.max"; do
    if [[ -r "$path" ]]; then
      if is_swap_file_writable "$path"; then
        candidate="$path"
        break
      elif [[ -z "$readonly_candidate" ]]; then
        readonly_candidate="$path"
      fi
    fi
  done

  if [[ -z "$candidate" && -d "$CGROUP_ROOT" ]]; then
    while IFS= read -r path; do
      [[ -n "$path" ]] || continue
      if is_swap_file_writable "$path"; then
        candidate="$path"
        break
      elif [[ -z "$readonly_candidate" ]]; then
        readonly_candidate="$path"
      fi
    done < <(find "$CGROUP_ROOT" -maxdepth 2 -name memory.swap.max -readable 2>/dev/null | head -n 16 || true)
  fi

  if [[ -n "$candidate" ]]; then
    pass "Cgroup v2 swap accounting enabled and writable ($candidate)"
  elif [[ -n "$readonly_candidate" ]]; then
    fail "Cgroup v2 swap accounting file '$readonly_candidate' is not writable (read-only mount or permissions)." \
         "Ensure cgroup2 is mounted rw and memory.swap.max is writable so go-judge can enforce memory.swap.max=0."
  else
    fail "Cgroup v2 swap accounting (memory.swap.max) not found under '$CGROUP_ROOT'." \
         "Enable CONFIG_MEMCG_SWAP / remove swapaccount=0 from kernel boot args so go-judge can enforce memory.swap.max=0."
  fi
}

check_kernel
if check_cgroup_v2; then
  check_swap_accounting
fi

if (( failures > 0 )); then
  printf '\nPreflight failed with %d error(s) and %d warning(s).\n' "$failures" "$warnings" >&2
  exit 1
fi

printf '\nPreflight passed (%d warning(s)).\n' "$warnings"
