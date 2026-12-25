#!/bin/sh
set -eu

ARCREEL_USER="arcreel"
ARCREEL_HOME="/home/arcreel"

trim_path() {
    value=${1#"${1%%[![:space:]]*}"}
    printf '%s' "${value%"${value##*[![:space:]]}"}"
}

DATA_ROOT="$(trim_path "${ARCREEL_DATA_DIR:-}")"
if [ -z "$DATA_ROOT" ]; then
    DATA_ROOT="$(trim_path "${AI_ANIME_PROJECTS:-}")"
fi
DATA_ROOT="${DATA_ROOT:-/app/projects}"
case "$DATA_ROOT" in
    /*) ;;
    *) DATA_ROOT="/app/$DATA_ROOT" ;;
esac

# Isolate root-phase command lookup (including `id` and `gosu`) from arcreel-writable PATH entries.
ORIG_PATH="${PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

if [ "$(id -u)" -eq 0 ]; then
    mkdir -p "$DATA_ROOT" "$ARCREEL_HOME/.local/bin"
    DATA_ROOT="$(readlink -f "$DATA_ROOT")"
    if [ "$DATA_ROOT" -ef / ]; then
        echo "Refusing to change ownership of the filesystem root" >&2
        exit 1
    fi

    # Match the non-root host owner of "$DATA_ROOT" (or explicit PUID/PGID) so bind-mounted
    # host directories (including 0700 temp dirs) keep their host ownership and remain readable
    # from both inside and outside the container.
    current_uid="$(id -u "$ARCREEL_USER")"
    current_gid="$(id -g "$ARCREEL_USER")"
    projects_uid="$(stat -c '%u' "$DATA_ROOT" 2>/dev/null || echo 0)"
    projects_gid="$(stat -c '%g' "$DATA_ROOT" 2>/dev/null || echo 0)"

    target_uid="${PUID:-}"
    target_gid="${PGID:-}"
    if [ -z "$target_uid" ]; then
        if [ "$projects_uid" -gt 0 ] 2>/dev/null; then
            target_uid="$projects_uid"
        else
            target_uid="$current_uid"
        fi
    fi
    if [ -z "$target_gid" ]; then
        if [ "$projects_gid" -gt 0 ] 2>/dev/null; then
            target_gid="$projects_gid"
        else
            target_gid="$current_gid"
        fi
    fi

    if [ "$target_gid" != "$current_gid" ] && [ "$target_gid" -gt 0 ] 2>/dev/null; then
        groupmod -o -g "$target_gid" "$ARCREEL_USER" 2>/dev/null || true
    fi
    if [ "$target_uid" != "$current_uid" ] && [ "$target_uid" -gt 0 ] 2>/dev/null; then
        usermod -o -u "$target_uid" "$ARCREEL_USER" 2>/dev/null || true
    fi
    active_uid="$(id -u "$ARCREEL_USER")"
    active_gid="$(id -g "$ARCREEL_USER")"

    # Preserve backward compatibility for deployments that still mount /root/.{claude,codex,gemini,pi}.
    for dotdir in .claude .codex .gemini .pi; do
        legacy_dir="/root/$dotdir"
        target_dir="$ARCREEL_HOME/$dotdir"
        if [ -d "$legacy_dir" ] && [ ! -L "$target_dir" ]; then
            legacy_has_files="$(ls -A "$legacy_dir" 2>/dev/null || true)"
            target_has_files="$(ls -A "$target_dir" 2>/dev/null || true)"
            if [ -n "$legacy_has_files" ] || grep -qs " $legacy_dir " /proc/mounts 2>/dev/null; then
                if [ -z "$target_has_files" ]; then
                    rmdir "$target_dir" 2>/dev/null || true
                    ln -s "$legacy_dir" "$target_dir"
                    chmod 0755 /root 2>/dev/null || true
                    chown -R "$active_uid:$active_gid" "$legacy_dir" 2>/dev/null || true
                fi
            fi
        fi
        if [ ! -e "$target_dir" ]; then
            mkdir -p "$target_dir"
        fi
    done

    if [ "$projects_uid" != "$active_uid" ] || [ "$projects_gid" != "$active_gid" ]; then
        chown -R "$active_uid:$active_gid" "$DATA_ROOT" 2>/dev/null || true
    else
        # Upgrade path: host user may own "$DATA_ROOT" while previous root containers left root-owned files inside.
        find "$DATA_ROOT" -uid 0 -exec chown -h "$active_uid:$active_gid" {} + 2>/dev/null || true
    fi
    chown -R "$active_uid:$active_gid" "$ARCREEL_HOME" 2>/dev/null || true

    # Keep /app/.env writable by the non-root runtime so first-launch AUTH_PASSWORD writeback succeeds.
    if [ -f /app/.env ]; then
        env_uid="$(stat -c '%u' /app/.env 2>/dev/null || echo 0)"
        if [ "$env_uid" != "$active_uid" ]; then
            chown "$active_uid:$active_gid" /app/.env 2>/dev/null || true
        fi
    elif [ -z "${AUTH_PASSWORD:-}" ] && [ "${AUTH_ENABLED:-true}" != "false" ]; then
        touch /app/.env 2>/dev/null || true
        chmod 0600 /app/.env 2>/dev/null || true
        chown "$active_uid:$active_gid" /app/.env 2>/dev/null || true
    fi

    GOSU_BIN="$(command -v gosu)"
    export HOME="$ARCREEL_HOME"
    export PATH="$ORIG_PATH:$DATA_ROOT/runtime/cli-bin"
    exec "$GOSU_BIN" "$ARCREEL_USER" "$@"
fi

export PATH="$ORIG_PATH:$DATA_ROOT/runtime/cli-bin"
exec "$@"
