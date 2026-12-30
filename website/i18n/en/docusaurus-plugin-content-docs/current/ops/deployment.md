---
id: deployment
title: Deployment and operations
description: Deploy ArcReel on desktop or self-hosted Docker, and configure databases, environment variables, and persistent storage.
sidebar_position: 1
---

# Deployment and operations {#deployment}

This guide covers ArcReel deployment modes, desktop operations, Docker setup, project schema migrations, and environment variables. For supported security boundaries, see [SECURITY.md](https://github.com/ArcReel/ArcReel/blob/main/SECURITY.md) and [threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md).

For routine updates and backups, see [Backup and upgrade](./backup-and-upgrade.md). For TLS and network isolation, see [Remote access and HTTPS](./remote-access.md). For S3-compatible image storage, see [Object storage](./object-storage.md).

## Choose a deployment mode {#choose-deployment-mode}

| Use case | Recommended mode | Database | Notes |
| --- | --- | --- | --- |
| Single computer, personal use | [Desktop app](#desktop-app) | SQLite | Supports macOS (Apple Silicon) and Windows (x64), no Docker required |
| Lightweight self-hosting | `deploy/` | SQLite | Minimal setup for local or private-network Docker hosts |
| Long-running self-hosted service | `deploy/production/` | PostgreSQL | Better suited for concurrent writes, online dumps, and ongoing operations |
| Local development | Run from source | SQLite or PostgreSQL | See the [Contributing guide](../dev/contributing.md) |

ArcReel supports local use or private remote deployment by one trusted operator. It does not provide tenant isolation, role-based access control, or per-user project authorization. Running PostgreSQL does not add user isolation, so do not share one instance across mutually untrusted users.

The official image runs a single application process. Generation queue scheduling, project write locks, and Agent sessions coordinate in process, so do not enable multiple workers with `uvicorn --workers`. Batch submissions and large project refreshes can take longer to finish, so configure generous read and send timeouts on any reverse proxy.

## Desktop app {#desktop-app}

For first-time installation, see [Install the desktop app](../guide/getting-started.md#install-desktop). The desktop app runs the backend locally on loopback, stores data in `arcreel.db` inside its data directory, skips login, and does not read `.env`.

| Platform | Installer | Signing status | Default data directory |
| --- | --- | --- | --- |
| macOS (Apple Silicon `arm64`) | `ArcReel-<version>-arm64.dmg` | Signed and notarized | `~/Library/Application Support/ArcReel/data` |
| Windows (x64) | `ArcReel-<version>-x64-setup.exe` | Unsigned; SmartScreen may prompt on first run | `%LOCALAPPDATA%\ArcReel\data` |

- **Data directory.** The layout matches the [persistent data root](#data-directory-layout). Open **Settings → Storage & Trash → Local data folder** to inspect or change the folder. Changing the folder does not move existing projects. Wait for running jobs to finish, cancel queued jobs, quit the app, copy the folder manually, and then select the new path. Do not store the data folder inside OneDrive or another cloud-sync folder.
- **Startup recovery.** If the app cannot read or write the data folder, use the startup screen to pick another folder or restore the default folder. Existing files stay untouched. If `ARCREEL_DATA_DIR` is set, fix permissions on that directory or unset the variable before relaunching. If core files are missing or the bundled Python runtime exits repeatedly, quit ArcReel, back up the data folder, and reinstall from GitHub Releases.
- **Backups and updates.** Quit the app and copy the entire data directory to back it up. The app downloads updates automatically; select **Restart and update** under **Settings → About** when ready. Back up the data folder before updating.
- **Remote workspaces.** Open **Settings → General → Workspace connections**, enter the **Remote instance URL**, run **Test connection**, and select **Connect and switch**. Project data stays on the remote server. Use the top-left workspace button or press `Ctrl+Shift+L` (`⌘+Shift+L` on macOS) to return to the local workspace. Protect remote instances with [HTTPS, a VPN, or a secure tunnel](./remote-access.md) first.

### Move from Docker or source to the desktop app {#migrate-to-desktop}

| Existing deployment | Recommended path |
| --- | --- |
| Default SQLite deployment, moving the full instance | Copy the data root (steps below) |
| PostgreSQL deployment, or moving selected projects | Export each project from **Project Settings → Files & Backup → Export backup** (select **All data** to keep history), then import it in the desktop app |
| Keeping the server online | Connect from **Workspace connections** without moving data |

Copying the data root only works when `arcreel.db` lives at the top level of the data root. If `DATABASE_URL` points elsewhere or uses a custom SQLite filename, migrate with project ZIP exports instead.

1. Upgrade your existing deployment to a 1.x version that is equal to or older than the desktop app version, start it once, and review any migration reports and session history.
2. Wait for running jobs to finish, cancel queued jobs, and stop the existing service (run `docker compose stop arcreel` in your Compose directory for Docker).
3. Archive the data root (`deploy/projects` for default Docker, or `projects` / `ARCREEL_DATA_DIR` for source). Exclude platform-specific managed CLI binaries:

   ```bash
   data_dir="/path/to/your/data-root"
   (umask 077 && tar -C "$data_dir" \
     --exclude "./runtime/cli-bin" \
     --exclude "./runtime/managed-cli" \
     -czf arcreel-data.tar.gz .)
   ```

   When moving to Windows, also add `--exclude "*/.claude/skills"`. If Linux reports `Permission denied`, rerun with `sudo`.
4. If you already used the desktop app on the target computer, check its path under **Local data folder**, quit the app, and rename that folder to keep a backup. Extract the archive into an empty target folder (extract to that same custom path if you configured one, or select the extracted folder via **Change folder** in the next step; defaults are `~/Library/Application Support/ArcReel/data` on macOS and `%LOCALAPPDATA%\ArcReel\data` on Windows) so `arcreel.db` sits directly inside it.
5. Launch the desktop app, verify or switch to the extracted folder under **Local data folder**, and check your projects, media, and version history. Delete every temporary archive after verification because it contains provider secrets.

If your source deployment and desktop app are on the same machine, stop the source backend and point **Local data folder** at the existing data root instead of copying it. Never run both processes against the same folder.

After moving to the desktop app:

- **OAuth logins and old sessions.** Sign in again under **Settings → Agent → My Agents**. Do not copy `claude_data/`, `codex_data/`, `gemini_data/`, or `pi_data/` over your local home directories. Old transcripts remain readable, and new work starts in a new session.
- **Agent CLIs and paths.** Pi ships with the desktop app and updates automatically from **Settings → Agent → Harness** on macOS, Linux, and Windows. Install other CLIs separately on Windows, and clear any container paths or custom `state_dir` values carried over from Docker.
- **Environment variables and object storage.** The desktop app does not read `.env`. If you set `ARCREEL_SECRET_ENCRYPTION_KEY`, re-enter third-party MCP secrets. If you use [object storage](./object-storage.md), both instances point at the same bucket, so do not permanently delete projects or assets while verifying the move.

## Docker deployment {#docker-deployment}

Run the commands below from the matching Compose directory after cloning the repository with `git clone https://github.com/ArcReel/ArcReel.git`.

### Default deployment (SQLite) {#sqlite-deployment}

```bash
cd ArcReel/deploy
cp .env.example .env
```

Generate a secret with `openssl rand -hex 32`, set a strong `AUTH_PASSWORD` and `AUTH_TOKEN_SECRET` in `.env`, then start and verify the container:

```bash
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

### Production deployment (PostgreSQL) {#postgresql-deployment}

```bash
cd ArcReel/deploy/production
cp .env.example .env
```

Set the authentication variables and generate a hexadecimal `POSTGRES_PASSWORD` with `openssl rand -hex 16`. Avoid URL-reserved characters such as `@`, `:`, `/`, `?`, `#`, and `%` in `POSTGRES_PASSWORD` so `DATABASE_URL` parses cleanly. If you must use special characters, store the percent-encoded copy in `POSTGRES_PASSWORD_URLENCODED` and update the password segment of `DATABASE_URL` in `deploy/production/docker-compose.yml` to `${POSTGRES_PASSWORD_URLENCODED}`.

Start and verify the stack:

```bash
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

ArcReel runs Alembic migrations automatically on startup. To run migrations manually before starting the app container, execute Alembic inside the Compose service so it inherits the PostgreSQL `DATABASE_URL` instead of targeting SQLite on the host:

```bash
docker compose run --rm arcreel alembic upgrade head
```

Offline SQL generation (`alembic upgrade --sql`) is not supported.

### Persistent directories and permissions {#data-directory-layout}

Both Compose setups mount `.env`, the data root `./projects` (`/app/projects` in the container), and the four Harness state folders (`claude_data/`, `codex_data/`, `gemini_data/`, and `pi_data/`, with backward compatibility for legacy `/root/.<name>` mounts). Production Compose also mounts `./pgdata` for PostgreSQL cluster data. Never copy SQLite or project files into `pgdata/`.

The data root (`ARCREEL_DATA_DIR`) uses this layout:

```text
projects/                              Data root (/app/projects in Docker)
├── projects/<project-name>/           Project folders (project.json and versions/history.sqlite3)
├── deleted_projects/                  Deleted projects (retained for 30 days)
├── global_assets/                     Global asset library
├── global_materials/                  Global materials and local image working copies
├── global_skills/                     Global skills
├── users/<user_id>/memory-facts.json  Global Agent memory
├── arcreel.db                         Default SQLite database (SQLite mode only, with -wal / -shm)
├── logs/                              Application file logs
├── vertex_keys/                       Uploaded Vertex AI credentials
├── trial_runs/                        Endpoint trial run outputs
├── external_image_relay/              Frozen images served by the public single-file relay
└── runtime/                           Locks, migration markers, managed CLIs, and thumbnail cache
```

Before dropping privileges, `scripts/docker-entrypoint.sh` sets the `arcreel` user UID and GID inside the container. If you set `PUID` and `PGID`, the entrypoint uses those values. Otherwise it matches the non-root host owner of the mounted data root, falling back to UID/GID `1000` when the directory is owned by root.

### Alternatives when image pulls fail {#image-pull-alternatives}

Default Compose pulls `arcreel/arcreel:latest` from Docker Hub. If pulls time out or a registry mirror blocks the image:

- **Pull from GitHub Container Registry.** Change the image in `docker-compose.yml` to `ghcr.io/arcreel/arcreel:latest` (or a pinned release tag), then run `docker compose pull arcreel && docker compose up -d`. Production Compose still pulls `postgres:18-alpine` from Docker Hub.
- **Configure a Docker daemon proxy.** Shell `HTTP_PROXY` variables do not apply to the daemon. In Docker Desktop, set the proxy under **Settings → Resources → Proxies**. On Linux Docker Engine 23.0 or newer, add a `proxies` block to `/etc/docker/daemon.json` and run `sudo systemctl restart docker`.
- **Build locally from a release tag.** Check out a release tag (`git fetch --tags && git checkout vX.Y.Z`), comment out `image` and uncomment `build: ../` in `deploy/docker-compose.yml` (`build: ../../` in production), and run `docker compose up -d --build`. If build steps also need a proxy, run `docker compose build --build-arg HTTP_PROXY=... --build-arg HTTPS_PROXY=...` with a proxy address reachable from the build container.

## Reverse proxy and HTTPS {#reverse-proxy-and-https}

Do not expose port `1241` directly over plain HTTP to the Internet. Default Compose publishes `1241` on all host interfaces. Before allowing remote access, enable authentication, bind the port to `127.0.0.1:1241:1241` (or remove the host port mapping), and route traffic through an HTTPS reverse proxy with SSE buffering disabled, a VPN, or a secure tunnel.

See [Remote access and HTTPS](./remote-access.md) for Nginx, Caddy, and tunnel configurations.

## Project schema migrations {#project-schema-migrations}

ArcReel 1.x uses project schema `v23` and upgrades `v22` projects from `v0.40.0` automatically. The same rules run on startup, during project ZIP imports, and when restoring deleted projects from **Settings → Storage & Trash → Trash**:

- **Zero-mutation rejection.** Project folders or ZIP archives older than `v22`, newer than the current schema, or carrying an invalid schema version are rejected before any file on disk changes. For older installations, follow [Upgrading from 0.x](./upgrade-from-0.x.md#compatibility-baseline).
- **Isolated version history.** Each project stores its version history in `versions/history.sqlite3` (SQLite WAL mode) inside its own folder, separate from the instance database. Project ZIP exports convert this database into `versions/versions.json` and never bundle active SQLite files.
- **Automatic backups and reports.** Before rewriting files, ArcReel creates `.bak.v<from>-<timestamp>` backups next to modified files and `.kept.v<from>-<seq>` copies on conflicts. Review changes from the **Upgrade report** button in the project top bar or in `.migration_report.json`.
- **Retries after failure.** Keep the project folder and backups intact, and never edit `schema_version` in `project.json` by hand. Fix disk space or permission issues and restart the service to retry. To revert an entire instance, restore the pre-upgrade snapshot from [Backup and upgrade](./backup-and-upgrade.md).

## Environment variables {#env-vars}

After editing `.env`, recreate the containers with `docker compose up -d`. Running `docker compose restart` keeps the old container environment.

### Default Compose `.env` (`deploy/.env.example`) {#env-default-compose}

| Variable | Default | Purpose |
| --- | --- | --- |
| `AUTH_USERNAME` | `admin` | Login username |
| `AUTH_PASSWORD` | Empty | Login password. Generated and written back to `.env` on first start if blank; set a strong value explicitly for real deployments |
| `AUTH_TOKEN_SECRET` | Empty | JWT signing secret. Auto-generated into `runtime/auth-token-secret` if blank; changing it signs out active sessions |
| `LOG_LEVEL` | `INFO` | Log verbosity (`DEBUG`, `INFO`, `WARNING`, or `ERROR`) |

### Production Compose `.env` addition (`deploy/production/.env.example`) {#env-production-compose}

| Variable | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | Required | PostgreSQL password. Use hexadecimal characters to avoid URL-encoding issues |

### Runtime overrides (not in `.env.example`) {#env-runtime-overrides}

Add these variables to `.env` or Compose `environment` only when you need to override defaults:

| Variable | Default | Purpose |
| --- | --- | --- |
| `AUTH_ENABLED` | `true` | Setting `false` disables login and token checks; use only inside a trusted local network boundary |
| `DATABASE_URL` | `arcreel.db` in data root | Database connection URL; set automatically to PostgreSQL by production Compose |
| `ARCREEL_DATA_DIR` | `/app/projects` (`projects` from source) | Data root directory |
| `PUID` / `PGID` | Mounted folder owner or `1000` | UID and GID used by the `arcreel` container user |
| `TZ` | `Asia/Shanghai` | Container time zone |
| `CORS_ORIGINS` | `*` | Allowed browser origins. When restricted, include browser-based MCP client origins |
| `ARCREEL_LOG_FILE_DISABLED` | `false` | Set `true` to log only to stdout and disable `logs/`. The legacy `ARCREEL_LOG_DIR` variable is ignored |
| `ARCREEL_OFFICIAL_SERVICE_URL` | Built-in official URL | Official service endpoint for market stats and sharing; set empty to disable |
| `DO_NOT_TRACK` | Unset | Set `1` to disable anonymized usage statistics and sanitized failure diagnostics. Statistics distinguish sample projects and cover provider setup, timeline creation, blocked exports, and delivery results. For external links in settings and onboarding, only the surface, category, and normalized domain are reported. Paths and query parameters are excluded. |
| `ARCREEL_SECRET_ENCRYPTION_KEY` | `runtime/secret-store.key` | Overrides the master key for encrypted third-party MCP credentials |

**Secret and MCP rules.**

- Manage model provider keys in **Settings → Providers & Models**, not in `.env` or container environment variables. ArcReel refuses to start if provider secret variables such as `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ARK_API_KEY`, or `GOOGLE_APPLICATION_CREDENTIALS` are set.
- The remote `/mcp` endpoint always requires an `arc-` access token, even when `AUTH_ENABLED=false`. See [Remote MCP setup](../guide/agent-engines.md#mcp).

## Health checks and troubleshooting {#health-and-troubleshooting}

`GET /health` requires no authentication. Official images include a `commit` field showing the build commit SHA:

```bash
curl -f http://127.0.0.1:1241/health
docker compose logs --tail=200 arcreel
```

Common checks:

- **Container fails to start.** Inspect `docker compose logs arcreel`. Verify `.env` exists, port `1241` is free, mounted directories are writable, and `POSTGRES_PASSWORD` is set in production Compose.
- **Cannot sign in.** Verify you ran `docker compose up -d` after changing `.env`. For default credentials and login recovery, see the [FAQ](../guide/faq.md#default-login).
- **Rapid disk growth.** Run `du -sh projects/*` from your Compose directory. Free space by archiving projects, emptying trash, or configuring [Object storage](./object-storage.md). Never delete files that active projects still reference.
- **Diagnostics bundle.** Download a bundle from **Settings → About → Diagnostics**. Remove API keys, tokens, private URLs, and personal paths before sharing logs in public issues.
