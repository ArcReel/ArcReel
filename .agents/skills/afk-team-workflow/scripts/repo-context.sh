#!/usr/bin/env bash

# shellcheck disable=SC2034 # REPO_CONTEXT_SHIFT and PARSED_ISSUE_NUMBERS are returned to callers.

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

parse_issue_csv() {
  local error_prefix="$1" flag_name="$2" csv="$3"
  local nums="" seen=" " tok
  while IFS= read -r tok; do
    [[ -n "$tok" ]] || continue
    if [[ ! "$tok" =~ ^[0-9]+$ ]]; then
      echo "${error_prefix}: ${flag_name} has a non-numeric token: $tok" >&2
      return 2
    fi
    case "$seen" in *" $tok "*) continue ;; esac
    seen="$seen$tok "
    nums="$nums$tok "
  done < <(printf '%s\n' "$csv" | tr ',' '\n' | tr -d ' \t')
  nums="${nums% }"
  if [[ -z "$nums" ]]; then
    echo "${error_prefix}: ${flag_name} had no numbers: $csv" >&2
    return 2
  fi
  PARSED_ISSUE_NUMBERS="$nums"
}
