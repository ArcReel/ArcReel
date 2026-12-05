#!/usr/bin/env bash

# shellcheck disable=SC2034 # REPO_CONTEXT_SHIFT is returned to the sourcing script.

enter_repo_root() {
  local error_prefix="$1"
  shift

  local requested_root="."
  REPO_CONTEXT_SHIFT=0
  if [[ "${1:-}" == "--repo-root" ]]; then
    if [[ $# -lt 2 || -z "${2:-}" ]]; then
      echo "${error_prefix}: --repo-root needs a path" >&2
      return 2
    fi
    requested_root="$2"
    REPO_CONTEXT_SHIFT=2
  fi

  local resolved_root
  resolved_root=$(git -C "$requested_root" rev-parse --show-toplevel 2>/dev/null) || {
    echo "${error_prefix}: not a Git worktree: $requested_root" >&2
    return 2
  }
  cd "$resolved_root" || {
    echo "${error_prefix}: cannot enter Git worktree: $resolved_root" >&2
    return 2
  }
}

# Read enabled bots from <repo-root>/docs/agents/review-bots.json (already cd'd into repo root).
# Missing file defaults to all three enabled so uninitialized repos and standalone tests work.
# Malformed JSON or an invalid `bots` field fails loudly rather than silently misrouting.
load_enabled_bots() {
  local error_prefix="$1"
  local cfg="docs/agents/review-bots.json"
  BOT_CODERABBIT=true
  BOT_CODEX=true
  BOT_CODEQL=true
  [[ -f "$cfg" ]] || return 0

  local flags
  flags=$(jq -er '
    if (type == "object") and (.bots | type == "object") then
      [ ((.bots.coderabbit // false) != false),
        ((.bots.codex      // false) != false),
        ((.bots.codeql     // false) != false) ]
      | map(tostring) | join(" ")
    else
      error("expected JSON object with .bots object")
    end
  ' "$cfg" 2>&1) || {
    echo "${error_prefix}: invalid $cfg: $flags" >&2
    return 2
  }
  # shellcheck disable=SC2034 # Exported to the sourcing script.
  read -r BOT_CODERABBIT BOT_CODEX BOT_CODEQL <<<"$flags"
}

# A pre-planted symlink (mkdir -p would follow it) or a foreign-owned dir at the path
# aborts loudly before anything is written. Plain mkdir (no -p) never follows a symlink to
# create elsewhere; on EEXIST re-validate, including -L for a symlink raced in after the check.
# The dir is born 700 (umask 077 in a subshell) so a group-writable umask leaves no window
# before chmod in which another user could plant a symlink at a snapshot or ledger path.
enter_snapshot_dir() {
  local error_prefix="$1"
  local snap_base="${TMPDIR:-/tmp}"
  SNAP_DIR="${snap_base%/}/pr-ai-review-loop-$(id -u)"
  if [[ -L "$SNAP_DIR" ]]; then
    echo "${error_prefix}: snapshot dir is a symlink: $SNAP_DIR" >&2
    return 4
  fi
  if ! (umask 077; mkdir "$SNAP_DIR") 2>/dev/null; then
    if [[ -L "$SNAP_DIR" || ! -d "$SNAP_DIR" || ! -O "$SNAP_DIR" ]]; then
      echo "${error_prefix}: snapshot dir is a symlink, missing, or not owned by the current user: $SNAP_DIR" >&2
      return 4
    fi
  fi
  chmod 700 "$SNAP_DIR"
}

snapshot_file_for() {
  local owner_repo="$1" pr="$2"
  printf '%s\n' "$SNAP_DIR/poll-${owner_repo//\//-}-${pr}.json"
}

# Keep owner/name routes on every page: Link headers can point at blocked numeric IDs.
rest_pages() {
  local endpoint="$1" projection="${2:-.}" page=1 separator='?' response count
  [[ "$endpoint" != *'?'* ]] || separator='&'
  while true; do
    response=$(gh api "${endpoint}${separator}per_page=100&page=${page}") || return $?
    count=$(jq -er "${projection} | if type == \"array\" then length else error(\"expected array\") end" <<< "$response") || return $?
    jq "$projection" <<< "$response" || return $?
    (( count == 100 )) || break
    page=$((page + 1))
  done
}

remove_paths() {
  python3 -c '
import os, shutil, sys

for path in sys.argv[1:]:
    try:
        if os.path.islink(path) or not os.path.isdir(path):
            os.unlink(path)
        else:
            shutil.rmtree(path)
    except FileNotFoundError:
        pass
' "$@"
}
