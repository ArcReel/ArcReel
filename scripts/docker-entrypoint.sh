#!/bin/sh
set -eu

ARCREEL_USER="arcreel"
ARCREEL_HOME="/home/arcreel"

if [ "$(id -u)" -eq 0 ]; then
    mkdir -p /app/projects "$ARCREEL_HOME/.local/bin"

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
                    chown -R "$ARCREEL_USER:$ARCREEL_USER" "$legacy_dir" 2>/dev/null || true
                fi
            fi
        fi
        if [ ! -e "$target_dir" ]; then
            mkdir -p "$target_dir"
        fi
    done

    chown "$ARCREEL_USER:$ARCREEL_USER" /app/projects "$ARCREEL_HOME" 2>/dev/null || true
    chown -R "$ARCREEL_USER:$ARCREEL_USER" /app/projects "$ARCREEL_HOME" 2>/dev/null || true

    # Keep /app/.env writable by the non-root runtime so first-launch AUTH_PASSWORD writeback succeeds.
    if [ -f /app/.env ]; then
        chown "$ARCREEL_USER:$ARCREEL_USER" /app/.env 2>/dev/null || true
    elif [ -z "${AUTH_PASSWORD:-}" ] && [ "${AUTH_ENABLED:-true}" != "false" ]; then
        touch /app/.env 2>/dev/null || true
        chmod 0600 /app/.env 2>/dev/null || true
        chown "$ARCREEL_USER:$ARCREEL_USER" /app/.env 2>/dev/null || true
    fi

    export HOME="$ARCREEL_HOME"
    exec gosu "$ARCREEL_USER" "$@"
fi

exec "$@"
