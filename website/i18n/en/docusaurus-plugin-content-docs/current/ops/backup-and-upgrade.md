---
id: backup-and-upgrade
title: Backup and upgrade
description: Run routine upgrades, full-site backups, restores, and rollbacks for Docker SQLite and PostgreSQL deployments.
sidebar_position: 3
---

# Backup and upgrade {#backup-and-upgrade}

This runbook covers routine upgrades, full-site backups, restores, and rollbacks for ArcReel 1.x Docker deployments. If your instance still runs `0.x`, follow [Upgrading from 0.x](./upgrade-from-0.x.md) first.

ArcReel does not support in-place downgrades. Upgrades can change database and project schemas in ways older builds cannot read. To revert to an older version, stop the service and restore a full backup taken before the upgrade.

## Routine upgrade {#routine-upgrade}

### Prerequisites {#upgrade-prerequisites}

- Start in your active Compose directory (`deploy/` for default SQLite or `deploy/production/` for PostgreSQL).
- Review the [CHANGELOG](https://github.com/ArcReel/ArcReel/blob/main/CHANGELOG.md) and release notes for the target version.
- Complete a [full-site backup](#full-site-backup) and note your current image tag.

### Pin a release tag {#pin-release-tag}

In production, pin an explicit release tag instead of tracking `latest`:

```yaml
services:
  arcreel:
    image: arcreel/arcreel:X.Y.Z
```

### Run the upgrade {#run-upgrade}

From your Compose directory (`deploy/` or `deploy/production/`):

```bash
docker compose pull
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

**Expected outcome.** The container reports `healthy`, `/health` returns HTTP 200, and the `commit` field reflects the new release. For PostgreSQL deployments, check `docker compose logs --tail=100 arcreel` to confirm Alembic migrations succeeded.

**Graceful shutdown and in-flight jobs.** Compose sets `stop_grace_period: 60s`. On shutdown, ArcReel stops claiming queued jobs, closes SSE streams so browsers reconnect to the new container, and waits for short tasks and Agent sessions to exit. Running video jobs resume polling after restart only when they have a valid checkpoint on a resume-capable provider (providers such as Grok and Vidu do not support resume and mark interrupted jobs failed). Increase `stop_grace_period` in Compose if you need a longer window for local renders.

## Full-site backup {#full-site-backup}

A consistent site backup captures four aligned pieces at the same point in time:

1. **Data root (default `./projects`, mounted at `/app/projects`).** All projects, media files, per-project `versions/history.sqlite3` databases, `arcreel.db` in SQLite mode, logs, managed CLIs, and Vertex credentials.
2. **Compose and configuration.** Active `docker-compose.yml` (and any override files), `.env`, and Harness state folders (`claude_data/`, `codex_data/`, `gemini_data/`, `pi_data/`, plus any custom `state_dir`).
3. **PostgreSQL dump (PostgreSQL deployments only).** Even with PostgreSQL as the instance database, each project keeps version history in `versions/history.sqlite3` inside the data root, which `pg_dump` does not include.
4. **Object storage bucket objects (when [Object storage](./object-storage.md) is enabled).** Remote images under `arcreel-materials/` are not inside the local data root. Back up those objects while writes are stopped or enable bucket versioning.

Run `docker compose config` in your Compose directory before backing up to confirm effective host bind mounts and database settings.

### Backup procedure {#backup-steps}

Run these commands from your Compose directory (`deploy/` or `deploy/production/`). If you mounted the data root at a custom host path, replace `data_dir` with that absolute path.

1. Stop ArcReel writes while leaving `postgres` running (if present):

   ```bash
   docker compose stop arcreel
   ```

   Both `arcreel.db` and per-project `versions/history.sqlite3` run in SQLite WAL mode. Never copy a live `.db` or `.sqlite3` file with `cp` while ArcReel is writing, or missing or mismatched `-wal` and `-shm` files can corrupt data. If downtime is impossible, use the SQLite Online Backup API (`sqlite3 .backup` or `VACUUM INTO`).

2. Archive configuration, the data root, and (for PostgreSQL) the database dump under one timestamp:

   ```bash
   (
     set -euo pipefail
     data_dir="$(cd projects && pwd)"
     backup_stamp="$(date +%Y%m%d-%H%M%S)"
     umask 077
     mkdir -p backups
     chmod 700 backups

     # PostgreSQL deployments: fail loudly if the defined postgres service is not running
     if docker compose config --services | grep -qx postgres; then
       docker compose ps --services --status running | grep -qx postgres || {
         echo "Error: postgres service is not running; aborting backup" >&2
         exit 1
       }
       docker compose exec -T postgres sh -c \
         'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_dump -h 127.0.0.1 -U arcreel -d arcreel' \
         > "backups/arcreel-db-${backup_stamp}.sql"
     fi

     config_items=(docker-compose.yml .env)
     for override in docker-compose.override.yml compose.override.yml; do
       if [ -f "${override}" ]; then
         config_items+=("${override}")
       fi
     done
     for state_dir in claude_data codex_data gemini_data pi_data; do
       if [ -d "${state_dir}" ]; then
         config_items+=("${state_dir}")
       fi
     done

     tar -czf "backups/arcreel-config-${backup_stamp}.tar.gz" "${config_items[@]}"
     tar -czf "backups/arcreel-projects-${backup_stamp}.tar.gz" -C "${data_dir}" .
   )
   ```

   `umask 077` and `chmod 700 backups` restrict archives containing secrets to your local user. If `tar` fails with `Permission denied`, keep `arcreel` stopped, resolve permissions or use `sudo`, and rerun the entire block with a fresh timestamp instead of archiving only the failed piece after restart.

3. Finish any custom `state_dir` or object-storage bucket backup while writes are paused, then start ArcReel again:

   ```bash
   docker compose start arcreel
   curl -f http://127.0.0.1:1241/health
   ```

**Expected outcome.** `backups/` contains timestamp-matched `arcreel-config-*.tar.gz` and `arcreel-projects-*.tar.gz`, plus `arcreel-db-*.sql` for PostgreSQL. Copy the matched set to off-host storage.

## Full-site restore and rollback {#restore-and-rollback}

Always restore into a new sibling directory so the original deployment stays intact for rollback. Run the commands below from the original Compose directory, replacing `YYYYMMDD-HHMMSS` with your backup timestamp.

### 1. Unpack into a clean directory {#unpack-backup}

```bash
set -euo pipefail
active_dir="$(pwd -P)"
backup_stamp=YYYYMMDD-HHMMSS

restore_dir="$(mktemp -d "$(dirname "${active_dir}")/arcreel-restored-XXXXXX")"
tar -xzf "${active_dir}/backups/arcreel-config-${backup_stamp}.tar.gz" -C "${restore_dir}"
mkdir -p "${restore_dir}/projects"
tar -xzf "${active_dir}/backups/arcreel-projects-${backup_stamp}.tar.gz" -C "${restore_dir}/projects"

for state_dir in claude_data codex_data gemini_data pi_data; do
  mkdir -p "${restore_dir}/${state_dir}"
done
```

If your Compose file uses custom absolute bind mounts, update `${restore_dir}/docker-compose.yml` to point at the new paths. When rolling back a deployment that used `:latest`, pin `image:` in `${restore_dir}/docker-compose.yml` to the exact pre-upgrade version tag or digest you recorded so you do not start the newer image against old data. Run `docker compose config` inside `${restore_dir}` to verify mounts, image tag, and database settings. If object storage is enabled, verify that bucket objects from the same point in time are present.

### 2. Switch over and start the restored stack {#start-restored-instance}

Stop the original deployment to free port `1241`:

```bash
cd "${active_dir}"
docker compose down
```

- **SQLite deployment.** Start and verify from `${restore_dir}`:

  ```bash
  cd "${restore_dir}"
  docker compose up -d --wait arcreel
  curl -f http://127.0.0.1:1241/health
  ```

- **PostgreSQL deployment.** Start an empty database container, load the SQL dump inside a single transaction, then start ArcReel:

  ```bash
  cd "${restore_dir}"
  docker compose up -d --wait postgres
  docker compose exec -T postgres psql -X --single-transaction -v ON_ERROR_STOP=1 \
    -U arcreel -d arcreel -f - < "${active_dir}/backups/arcreel-db-${backup_stamp}.sql"
  docker compose up -d --wait arcreel
  curl -f http://127.0.0.1:1241/health
  ```

Sign in and check projects, media playback, version history, and recent tasks.

### 3. Rollback path {#rollback-path}

If verification fails, switch back to the preserved original deployment:

```bash
cd "${restore_dir}"
docker compose down
cd "${active_dir}"
docker compose up -d
curl -f http://127.0.0.1:1241/health
```

## External PostgreSQL backup and restore {#external-postgresql}

When `DATABASE_URL` points to a managed or external PostgreSQL server:

1. Stop the `arcreel` container, take a managed snapshot or `pg_dump` of the external database, archive configuration and the data root from the same window, and restart `arcreel`.
2. To restore, unpack configuration and the data root into a new directory, load the SQL dump into a fresh empty external database (keeping the original database for rollback), point `DATABASE_URL` in the restored directory to the new database, stop the old container, and start the restored container.
