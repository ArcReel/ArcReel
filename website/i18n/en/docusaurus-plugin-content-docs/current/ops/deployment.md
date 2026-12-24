---
id: deployment
title: Deployment and Operations
sidebar_position: 1
---

# Deployment and Operations {#deployment}

This document covers the ArcReel desktop app, default deployment, PostgreSQL production deployment, environment variables, data persistence, upgrades, backups, restoration, reverse proxies, and troubleshooting. See the [Security Policy](https://github.com/ArcReel/ArcReel/blob/main/SECURITY.md) for the official support boundaries and the [Security Threat Model](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md) for the complete trust boundaries.

## Choosing a Deployment Mode {#choose-deployment-mode}

| Scenario | Recommended Method | Database | Notes |
|---|---|---|---|
| Use on your own computer | [Desktop app](#desktop-app) | SQLite | Supports macOS (Apple Silicon) and Windows (x64); Docker is not required |
| Self-hosted evaluation or light personal use | `deploy/` | SQLite | Minimal configuration with browser access |
| Long-running, concurrent, or production service | `deploy/production/` | PostgreSQL | Better suited to concurrency, backups, and operations, but provides no user isolation |
| Local development | Run from source | SQLite or PostgreSQL | See the [Contributing Guide](../dev/contributing.md) |

Regardless of the method you choose, project images, videos, and other generated assets must be stored persistently.

ArcReel is currently designed as a self-hosted single-user system for a single trusted operator and does not support sharing an instance among mutually untrusted users. A PostgreSQL production deployment does not add tenant isolation, role-based permissions, or per-user project authorization.

### Desktop App {#desktop-app}

For installation steps, see [Getting Started](../guide/getting-started.md#install-desktop). The desktop app runs the backend on your computer, listens only on the loopback address, and always uses the SQLite database in its data folder.

| Platform | Installer | Signing | Default Data Folder |
|---|---|---|---|
| macOS, Apple Silicon only (`arm64`) | `ArcReel-<version>-arm64.dmg` | App signed and notarized | `~/Library/Application Support/ArcReel/data` |
| Windows (x64) | `ArcReel-<version>-x64-setup.exe` | Unsigned; SmartScreen may show a warning on first run | `%LOCALAPPDATA%\ArcReel\data` |

- **Data folder**: the layout matches the data root in [Persistent Directories](#sqlite-volumes). Open or change the folder under **Settings → Storage & Trash → Local data folder**. Changing the folder does not move existing projects. Wait for running tasks to finish and cancel any queued tasks, then quit the desktop app, copy the entire folder, and switch to the new location. Do not use a synced folder such as OneDrive.
- **Startup recovery**: if the app can’t use the data folder, check the path and reason shown at startup. Click **Choose Another Folder** or, for a custom folder, **Reset to Default**. The app restarts automatically after switching folders. Existing projects stay in the original folder. If `ARCREEL_DATA_DIR` is set, fix the folder permissions or change or unset the variable and reopen the app.
- **Backup**: wait for running tasks to finish and cancel any queued tasks, quit the desktop app, then copy the entire data folder.
- **Updates**: the desktop app checks for and downloads updates automatically. When the download finishes, click **Restart and update** under **Settings → About**. Back up the data folder before updating.
- **Sign-in**: the local workspace does not require sign-in and does not read `.env`.
- **Remote instances**: connect to a deployed ArcReel instance under **Settings → General → Workspace connections**. Its data stays on the remote instance. Use the workspace button at the top left to switch to the local workspace or another saved connection. **Manage Connections Locally…** switches to the local workspace and opens connection settings. Even on a remote sign-in page, press `Ctrl+Shift+L` on Windows or `⌘+Shift+L` on macOS to return to the local workspace. If the page reports unsaved changes or stops responding, the app asks for confirmation before switching. If the server reports a version older than 1.0.0, the app warns that some features may be unavailable. You can still connect.

If the system cannot start local services, check permissions and your security software’s quarantine history, then click **Restart**. If files are missing, a module fails to load, or the bundled Python runtime repeatedly exits early, click **Download Installer** to open GitHub Releases. Download the installer for your platform, quit ArcReel, back up the data folder, and reinstall the app.

If you already run ArcReel with Docker or from source, see [Move to the Desktop App](../guide/upgrade-1.0.md#migrate-to-desktop). The rest of this document covers Docker and source deployments.

### Single-Process Runtime and Project Scale {#scale-and-runtime}

Official images run as a single application process. Generation queue scheduling, project write locks, and Agent sessions are coordinated in-process; running multiple worker processes (such as `uvicorn --workers`) is not supported.

Benchmarks and stress tests cover two project scale tiers: regular projects (up to 100 episodes, tested with a 90-episode project of 28 video units per episode) and large projects (300–700 episodes, around 400 project assets, and 28–30 MB of version history, tested with a 686-episode project). The large-project container stress test runs a single-process Docker container under an 8 GiB cgroup memory limit for 30 minutes of mixed load: on the 686-episode sample, cgroup peak memory reached 1.33 GiB (process VmHWM about 680 MiB) with zero OOM kills, the container stayed healthy, and all in-flight work drained in 76.5 s after load stopped; however, full-project workspace refreshes and episode-omitted auto-selection still hit client timeouts under sustained heavy write-back (14/14 and 3/14 requests each at a 120 s timeout), and several large-project read and synchronous write endpoints still exceeded 3 s at p95.

Reference-to-video batch previews and submissions check the entire batch synchronously. Allow enough time for large projects when configuring reverse proxy timeouts.

## 1. Default Deployment: SQLite {#sqlite-deployment}

### 1.1 Start {#sqlite-start}

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel/deploy

cp .env.example .env
```

Edit `.env`:

```dotenv
AUTH_USERNAME=admin
AUTH_PASSWORD=set a strong password
AUTH_TOKEN_SECRET=set a long-lived random secret
# LOG_LEVEL=INFO
```

Generate a random secret:

```bash
openssl rand -hex 32
```

Start the service:

```bash
docker compose up -d
```

Verify it:

```bash
docker compose ps
docker compose logs --tail=100 arcreel
curl http://localhost:1241/health
```

### 1.2 Persistent Directories {#sqlite-volumes}

The default Compose configuration mounts:

| Host Path | Container Path | Contents |
|---|---|---|
| `deploy/.env` | `/app/.env` | Authentication and runtime configuration |
| `deploy/projects/` | `/app/projects` | Data root: projects, generated assets, the default SQLite database, logs, Vertex AI credentials, and all other runtime data |
| `deploy/claude_data/` | `/home/arcreel/.claude` | Claude Code sign-in and runtime state (legacy `/root/.claude` mounts remain compatible) |
| `deploy/codex_data/` | `/home/arcreel/.codex` | Codex sign-in and runtime state (legacy `/root/.codex` mounts remain compatible) |
| `deploy/gemini_data/` | `/home/arcreel/.gemini` | Antigravity / Gemini sign-in and runtime state (legacy `/root/.gemini` mounts remain compatible) |
| `deploy/pi_data/` | `/home/arcreel/.pi` | Pi runtime state (legacy `/root/.pi` mounts remain compatible) |

`deploy/projects/` is ArcReel's data root (`ARCREEL_DATA_DIR`, `/app/projects` inside the container). Projects live in its `projects/` subdirectory, and all other runtime data sits alongside it:

```text
deploy/projects/               data root
├── projects/<project-name>/   projects and generated assets
├── deleted_projects/          deleted projects, kept for 30 days
├── global_assets/             global asset library
├── global_materials/          global material files and image working copies
├── users/<user_id>/memory/    Agent user memory
├── arcreel.db                 default SQLite database (with -wal / -shm)
├── logs/                      application logs
├── vertex_keys/               Vertex AI credential files
├── trial_runs/                output of endpoint "Trial Run" executions
└── runtime/                   migration markers, generation admission locks, image thumbnail cache, and other runtime state
```

Only directories under `projects/` whose names contain letters, digits, or hyphens and that contain a `project.json` file count as projects. No other entry in the data root appears in the project list. The diagnostic bundle downloaded from Settings → About → Diagnostics lists the actual locations of the data root and each kind of data above.

> Back up the entire data root, not just the database. The database stores tasks, configuration, and index information, while the project directories store source media and generated files. They must remain consistent.

The project trash is stored in `projects/<project-name>/.arcreel/trash/`. A full data-root backup keeps its deletion records; a project ZIP export does not include it. Deletion records are kept for 30 days from deletion and are cleared at application startup and periodically while it runs. Restoring a backup does not reset a record's retention period.

A deleted project moves as a whole, together with its project trash, to `deleted_projects/<project-name>#deleted-<deletion-time>/`. It is also kept for 30 days and cleared the same way. You can restore or permanently delete it from Deleted projects in Settings → Storage & Trash → Trash. If the original name is already taken, the project is restored under a new name with a suffix.

### 1.3 Alternatives When Image Pulls Fail {#image-pull-alternatives}

Compose pulls `arcreel/arcreel:latest` from Docker Hub by default. Pulls may time out on networks in mainland China. If Docker uses a third-party registry mirror, you may also see `this image is not in the allowlist`, which means that the mirror refuses to proxy the ArcReel image. Try these options in order.

#### Use GitHub Container Registry {#pull-from-ghcr}

Each stable release is published to both Docker Hub and `ghcr.io` with the same tags. Change the image of the `arcreel` service in your Compose file to:

```yaml
image: ghcr.io/arcreel/arcreel:latest
```

Then run these commands in the Compose directory:

```bash
docker compose pull arcreel
docker compose up -d
```

Docker uses `registry-mirrors` only for Docker Hub images, so pulls from `ghcr.io` bypass that mirror. Whether you can reach `ghcr.io` directly depends on your network. The `postgres:18-alpine` image in the production deployment still comes from Docker Hub and needs a working mirror or proxy.

#### Configure a Proxy for Docker {#docker-proxy}

The Docker daemon pulls images, so setting `HTTP_PROXY` only in your terminal has no effect.

- **Docker Desktop**: open **Settings → Resources → Proxies**, choose **Manual configuration**, and enter the proxy address. If **Containers proxy** is listed separately, that setting controls image pulls. Docker Desktop ignores `proxies` in `daemon.json`.
- **Docker Engine 23.0 or later on Linux**: merge the following fields into `/etc/docker/daemon.json`. Replace the example address with your proxy and keep the other settings in the file.

  ```json
  {
    "proxies": {
      "http-proxy": "http://127.0.0.1:7890",
      "https-proxy": "http://127.0.0.1:7890",
      "no-proxy": "localhost,127.0.0.0/8"
    }
  }
  ```

  Restart Docker to apply the change. The restart may interrupt running containers:

  ```bash
  sudo systemctl restart docker
  docker compose pull
  ```

For older Docker versions, use systemd environment variables as described in the [Docker daemon proxy documentation](https://docs.docker.com/engine/daemon/proxy/). The daemon proxy applies only to image pulls. It does not change how the ArcReel container connects to model providers.

#### Build from Source {#build-image-locally}

The build still needs access to Docker Hub (Node.js and Python base images), `ghcr.io` (uv), GitHub Releases (Pi CLI), and the Debian, npm, and PyPI package repositories. If you cannot reach them, configure the proxy above first.

1. Check out the version you want to build so that you do not build development code from `main`. Replace `vX.Y.Z` with a [release](https://github.com/ArcReel/ArcReel/releases) tag:

   ```bash
   git fetch --tags
   git checkout vX.Y.Z
   ```

2. Edit `deploy/docker-compose.yml`. Comment out the `image` line and enable the `build` line:

   ```yaml
   services:
     arcreel:
       # image: arcreel/arcreel:latest
       build: ../
   ```

   For the production deployment, add `build: ../../` to `deploy/production/docker-compose.yml` yourself.
3. Build and start the service in the Compose directory:

   ```bash
   docker compose up -d --build
   ```

The daemon proxy covers only base image pulls. If downloads inside the build steps also need a proxy, pass build arguments and then start the service:

```bash
docker compose build \
  --build-arg HTTP_PROXY=http://<proxy-host>:<port> \
  --build-arg HTTPS_PROXY=http://<proxy-host>:<port>
docker compose up -d
```

The build container must be able to reach `<proxy-host>`, so do not use `127.0.0.1`. For later upgrades, check out the new release tag and run the build command again. `docker compose pull` does not update a locally built image.

## 2. Production Deployment: PostgreSQL {#postgresql-deployment}

### 2.1 Start {#postgresql-start}

```bash
cd "$(git rev-parse --show-toplevel)/deploy/production"
cp .env.example .env
```

Edit `.env`:

```dotenv
AUTH_USERNAME=admin
AUTH_PASSWORD=set a strong password
AUTH_TOKEN_SECRET=set a long-lived random secret
POSTGRES_PASSWORD=set a database password
# LOG_LEVEL=INFO
```

Generate a password containing only hexadecimal characters where possible:

```bash
openssl rand -hex 16
```

The default Compose configuration passes the raw `POSTGRES_PASSWORD` to PostgreSQL and also interpolates it into the password segment of `DATABASE_URL`. If the password contains URL-reserved characters such as `@`, `:`, `/`, `?`, `#`, or `%`, the password in the connection URI must be percent-encoded. Do not put the encoded value directly in `POSTGRES_PASSWORD`: PostgreSQL needs the raw password, while only the URI needs the encoded form.

When special characters are required, keep the raw and encoded values separate in `.env`:

```dotenv
POSTGRES_PASSWORD='p@ss/word'
POSTGRES_PASSWORD_URLENCODED=p%40ss%2Fword
```

Then change only the password segment of `DATABASE_URL` in `deploy/production/docker-compose.yml` to `${POSTGRES_PASSWORD_URLENCODED}`; leave the PostgreSQL container's `POSTGRES_PASSWORD` unchanged. You can generate the encoded value with `urllib.parse.quote(raw_password, safe="")`. If you do not want to maintain this Compose customization, use the hexadecimal password described above.

Start the service:

```bash
docker compose up -d
```

Verify it:

```bash
docker compose ps
docker compose logs --tail=100 postgres
docker compose logs --tail=100 arcreel
curl http://localhost:1241/health
```

### 2.2 PostgreSQL Persistent Directories {#postgresql-volumes}

| Host Path | Contents |
|---|---|
| `deploy/production/pgdata/` | PostgreSQL data directory |
| `deploy/production/projects/` | Data root: projects, media assets, logs, Vertex AI credentials, and so on; same layout as the [default deployment](#sqlite-volumes), without the database |
| `deploy/production/claude_data/` | Claude Code runtime and sign-in state |
| `deploy/production/codex_data/` | Codex runtime and sign-in state |
| `deploy/production/gemini_data/` | Antigravity / Gemini runtime and sign-in state |
| `deploy/production/pi_data/` | Pi runtime state |
| `deploy/production/.env` | Authentication and database configuration |

`pgdata/` stores only the PostgreSQL cluster, while `projects/` is the data root and stores project metadata, media assets, and the remaining runtime data. Both directories must be persisted and backed up together. The production deployment uses PostgreSQL through `DATABASE_URL` and does not use `deploy/production/projects/arcreel.db`. Do not copy SQLite files into `pgdata/`, and do not treat these two directories as interchangeable database backups.

### 2.3 Database Migrations {#database-migrations}

ArcReel runs Alembic at startup to upgrade the database schema. You can also run `alembic upgrade head` before starting the app. The migration records the previous database version first so ArcReel can [preserve the models in use](#project-schema-migrations). If the write fails, repair database access and retry. If it fails on SQLite just after creating the global settings table for the first time, a retry can proceed with the previous version treated as unknown. Check and reselect models in Global Settings → Providers & Models → Default models. Run the migration against the live database. The offline `alembic upgrade --sql` mode is unsupported.

[Back up the database and data root](#backup-and-restore) before upgrading.

## 3. Environment Variables {#environment-variables}

The default deployment examples currently include these core variables:

| Variable | Default | Recommendation |
|---|---|---|
| `AUTH_USERNAME` | `admin` | Change the administrator username if needed |
| `AUTH_PASSWORD` | Empty | Explicitly set a strong password for production deployments |
| `AUTH_TOKEN_SECRET` | Empty | Set a fixed, long-lived random value; if left empty, ArcReel generates one, saves it to `runtime/auth-token-secret` under the data root, and reuses it after restarts |
| `AUTH_ENABLED` | `true` | Never disable for remote deployments; `false` leaves every management endpoint unauthenticated |
| `LOG_LEVEL` | `INFO` | Temporarily change to `DEBUG` while troubleshooting, then restore it |
| `POSTGRES_PASSWORD` | None | Required and must be set only for production deployments |
| `TZ` | `Asia/Shanghai` | Can be overridden in the Compose environment |
| `DATABASE_URL` | Default SQLite path | Production Compose sets the PostgreSQL URL automatically |
| `ARCREEL_DATA_DIR` | `projects` | Data root; projects, the default SQLite database, logs, and Vertex credentials all live under it |
| `CORS_ORIGINS` | Wildcard | When narrowed to an allowlist, browser MCP client origins must be listed too |
| `ARCREEL_OFFICIAL_SERVICE_URL` | Built-in official service address | The official service behind market install counts, ratings, and submissions; set it to empty to turn it off entirely, leaving the market to read market sources only |
| `DO_NOT_TRACK` | Unset | Set to `1` to disable usage and diagnostics reporting. Takes precedence over `ARCREEL_TELEMETRY_ENABLED` |
| `ARCREEL_TELEMETRY_ENABLED` | `true` | Send usage statistics and diagnostics to the official service. Generation tasks, endpoint trials and usage reports may include the provider category or domain, endpoint and media types, model ID and a hash of the model namespace. Failures may also include the stage, error code, HTTP status and ComfyUI node and exception types. Exception messages and stack traces are excluded |

Notes:

- Changing `AUTH_TOKEN_SECRET` invalidates existing login tokens. A value you set takes precedence, and the secret file generated under the data root is no longer used. When no value is explicitly set, deleting the secret file and restarting generates a new secret and invalidates existing logins.
- After editing `.env`, run `docker compose up -d` in the Compose directory to recreate the container. `docker compose restart` and automatic container restarts keep the environment variables captured when the container was created and do not reload `.env`. If startup finds that a process environment variable differs from the mounted `.env`, the log shows one WARNING that lists only the variable names.
- `AUTH_ENABLED=false` is only for a local machine protected by its own network boundary. Compose publishes port `1241` on all host interfaces by default, so never disable authentication for remote deployments. While authentication is off, startup logs a WARNING.
- `.env` may contain secrets. Do not commit it to version control.
- Vertex credential files should be readable only by the user who runs ArcReel.
- File logs are always written to `logs/` under the data root. The old `ARCREEL_LOG_DIR` variable no longer takes effect; if it is still set, startup logs a one-time notice. Set `ARCREEL_LOG_FILE_DISABLED=true` if you only want logs on stdout.
- Third-party model API keys are normally managed on the ArcReel Settings page. Do not include them in public documentation.

The remote MCP endpoint is `/mcp` and always requires an API Key with an `arc-` prefix; it never permits anonymous access, even when `AUTH_ENABLED=false`. Remote access needs no extra `MCP_*` configuration: paste the endpoint URL shown under "Agent → External Access" in Settings, together with an API Key created under "Access tokens", into your client, and connect through an HTTPS reverse proxy, VPN, or secure tunnel that preserves long-lived SSE connections.

The server does not validate the request `Host` header; the endpoint boundary rests on the API Key enforced on every request. Host ownership belongs to the deployment: restrict `server_name` (Nginx) or the equivalent rule on your reverse proxy so only requests for the expected domain reach ArcReel.

Browser MCP clients need no configuration either while `CORS_ORIGINS` stays at its permissive default; once you narrow it to an allowlist, add the client Origin to it as well. That single allowlist governs both the application API and the MCP endpoint; there is no second MCP-specific list.

Remote MCP offers no OAuth authorization and publishes no OAuth protected-resource metadata (RFC 9728). Clients that only support OAuth discovery and cannot be given a Bearer credential cannot connect.

Manage provider secrets in the Web UI. Do not put them in the service process environment or `.env`. If any of the following credential environment variables has a non-empty value, the service refuses to start and prompts you to move the credential to the Web UI Settings page:

- `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`
- `OPENAI_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY` / `XAI_API_KEY` / `DEEPSEEK_API_KEY`
- `ARK_API_KEY` / `VOLCENGINE_API_KEY` / `DASHSCOPE_API_KEY` / `MINIMAX_API_KEY` / `XIAOMI_API_KEY`
- `ZHIPU_API_KEY` / `ZHIPUAI_API_KEY` / `MOONSHOT_API_KEY` / `KIMI_API_KEY` / `AGNES_API_KEY`
- `VIDU_API_KEY` / `PIXVERSE_API_KEY` / `KLING_API_KEY` / `KLING_ACCESS_KEY` / `KLING_SECRET_KEY`
- `GOOGLE_APPLICATION_CREDENTIALS` (upload Vertex credentials on the Settings page; they are stored in `vertex_keys/` under the data root)

Non-secret configuration such as `ANTHROPIC_BASE_URL` and model names does not independently cause startup to be rejected, but it is still best managed in the Web UI together with the corresponding credentials.

## 4. Health Checks and Logs {#health-and-logs}

### 4.1 Health Check {#health-check}

Compose uses:

```text
GET /health
```

To check manually:

```bash
curl -f http://localhost:1241/health
```

This endpoint requires no authentication. In official images, the response includes a `commit` field holding the commit sha the image was built from, which tells you which version the instance is running; when run directly from source, it is `null`.

### 4.2 View Logs {#view-logs}

```bash
# Last 200 lines
docker compose logs --tail=200 arcreel

# Follow continuously
docker compose logs -f arcreel

# Production database logs
docker compose logs -f postgres
```

File logs are stored in `logs/` under the data root, which is `deploy/projects/logs/` in the default deployment.

Do not paste complete logs directly into a public issue. Remove the following before submitting them:

- API keys;
- Tokens;
- Credentials embedded in Base URLs;
- User input;
- Private information in local file paths.

## 5. Upgrades {#upgrade}

### 5.1 Before Upgrading {#before-upgrade}

1. Read the [CHANGELOG](https://github.com/ArcReel/ArcReel/blob/main/CHANGELOG.md) and the target release notes (when upgrading from a pre-1.0 release to 1.0.0, also read the [1.0.0 Upgrade and Migration Guide](../guide/upgrade-1.0.md));
2. Check for breaking changes;
3. Back up the data root and the database; see [Backup and Restore](#backup-and-restore);
4. Record the current image version;
5. Perform the upgrade during an acceptable maintenance window.

> ArcReel does not support downgrades. An upgrade may rewrite the data root layout, the database schema, and project structures, and older versions cannot read the upgraded data. To go back to an older version, stop the service and restore the backup taken before the upgrade.

The bundled Compose files set a default 60-second total container stop grace period (`stop_grace_period: 60s`), covering HTTP connection draining, parallel shutdown of in-flight tasks and resident Agent sessions, and database teardown. On receiving a stop signal, the service immediately stops claiming new queued tasks, proactively closes active browser project-event and Agent-session SSE streams (clients reconnect automatically once the new container is up), and waits within the grace period for short in-flight tasks and Agent sessions to finish cleanly. Video tasks still `running` past the grace period automatically attempt to resume and download their results after restart when their provider job ID and valid checkpoint are recorded on a resumable backend, without submitting duplicate paid requests. Increase `stop_grace_period` in Compose if you want a longer drain window for local renders or slower image tasks.

### 5.2 Upgrade the Default Deployment {#upgrade-sqlite-deployment}

These steps apply to instances that already run `v0.40.0` or later. Upgrade older instances to `v0.40.0` first. If the data root still uses the old layout, follow [Data Root Layout Migration](#data-root-layout-migration).

When upgrading from `v0.40.0` to `1.0.0`, update your `docker-compose.yml` to match the new `deploy/docker-compose.yml`. Add the Harness state mounts and remove `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN`. The 1.0 image no longer includes the `bwrap` sandbox, so skip the old `docker compose run --rm arcreel bwrap --ro-bind / / true` check.

From `deploy/` (if you pinned the image to `0.40.0` in Section 5.4, first change `image` in the Compose file back to your target 1.0 tag such as `arcreel/arcreel:1.0.0` or `arcreel/arcreel:latest`):

```bash
# Back up first; see below
docker compose pull
docker compose up -d

docker compose ps
docker compose logs --tail=100 arcreel
curl -f http://localhost:1241/health
```

### 5.3 Upgrade the Production Deployment {#upgrade-postgresql-deployment}

The instance must likewise already run `v0.40.0` or later. Upgrade older instances to `v0.40.0` first; see [Data Root Layout Migration](#data-root-layout-migration).

When upgrading from `v0.40.0` to `1.0.0`, update your `docker-compose.yml` to match the new `deploy/production/docker-compose.yml`. Add the Harness state mounts and remove `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN`. The 1.0 image no longer includes the `bwrap` sandbox, so skip the old `docker compose run --rm arcreel bwrap --ro-bind / / true` check.

From `deploy/production/` (if you pinned the image to `0.40.0` in Section 5.4, first change `image` in the Compose file back to your target 1.0 tag such as `arcreel/arcreel:1.0.0` or `arcreel/arcreel:latest`):

```bash
# Back up the database and the data root projects/ first
docker compose pull
docker compose up -d

docker compose ps
docker compose logs --tail=100 postgres
docker compose logs --tail=200 arcreel
curl -f http://localhost:1241/health
```

The application runs database migrations when it starts. Do not skip multiple versions and upgrade directly without a backup.

### 5.4 Data Root Layout Migration {#data-root-layout-migration}

:::info Only when upgrading to v0.40.0

ArcReel 1.0 supports upgrades only from `v0.40.0`. If the instance has already started successfully on `v0.40.0`, its layout migration is complete and you can skip this section when upgrading to 1.0. For older instances, follow this section to upgrade to `v0.40.0`, then use the [1.0.0 Upgrade and Migration Guide](../guide/upgrade-1.0.md#compatibility-baseline) to upgrade to 1.0.

:::

When you upgrade from an older version in which projects, the database, and other data sat side by side at the top of the data root, the first startup automatically reorganizes the data root into the layout shown in [Persistent Directories](#sqlite-volumes). The data root stays the same directory you already configured and mounted, so no environment variables need to change:

- Project directories move into `projects/` under the data root. Directories with valid names but no `project.json` move there unchanged as well, but are not shown as projects; directories named after system directories such as `logs`, `users`, and `runtime` are the exception and stay where they are. A project named `projects` keeps its name after the move.
- `_global_assets/` is renamed to `global_assets/`, `.arcreel/users/` moves to `users/`, and runtime state such as migration markers moves into `runtime/`.
- Credentials in `vertex_keys/` one level above the data root (the `./vertex_keys` volume in Docker) are merged into `vertex_keys/` under the data root: files referenced by credential records are saved by credential ID as `vertex_cred_<credential-id>.json`, and other `.json` files keep their names.
- Existing Agent sessions, global assets, Vertex credentials, usage records, and queued tasks are rewritten accordingly and keep working after the upgrade.

These steps run one by one, and every step is safe to rerun: if the container is killed or the process crashes, the next startup finishes the job. When all steps are done, a completion marker is written to `runtime/`, and later startups only check that marker. If a step fails, startup logs an ERROR and the service stops starting instead of running on a half-migrated layout; fix the cause shown in the log and restart to resume. For example, if `projects/` under the data root already contains a directory with the same name as a project being moved, the migration stops and you need to decide manually which copy to keep. When a file with the same name already exists at the new location of global assets or user memory, the migration does not stop: the old file stays in its old location and the startup log records a warning.

Two more items are not governed by the completion marker and are checked on every startup:

- The default SQLite database `.arcreel.db` (with `-wal` / `-shm`) is renamed to `arcreel.db`. This happens when the database address is resolved, so the original database is used whether the application or Alembic runs first. If both the old and new files exist, nothing is renamed, `arcreel.db` stays in use, and the startup log records a warning. When `DATABASE_URL` is set (including PostgreSQL), the database is left untouched.
- Files in the old log directory under the code directory (the `./logs` volume in Docker) are merged into `logs/` under the data root; files whose names already exist at the new location stay where they are. Errors in this step are only logged and do not block startup. A custom log directory set through `ARCREEL_LOG_DIR` is not moved.

**Back up the entire data root before upgrading**, together with the old log and credential directories outside it (the `./logs` and `./vertex_keys` volumes in Docker; otherwise `logs/` under the code directory and `vertex_keys/` one level above the data root). Back up an external database separately. The migration moves files from those two directories into the data root. Older versions treat `projects/` as a project and do not recognize the new database file name; downgrading requires restoring that backup.

The `v0.40.0` Compose files mount a single data volume, `./projects`, plus `.env` and `claude_data/`; they no longer mount `./logs` or `./vertex_keys`. The 1.0 Compose files also mount `codex_data/`, `gemini_data/`, and `pi_data/` to store the state of each Harness. Files in the old volumes are merged into the data root only while those volumes are still mounted at startup, and Vertex credentials are moved only once, during the layout migration; after the completion marker is written they are no longer processed. A Docker deployment therefore upgrades from an older version to `v0.40.0` in two phases (the examples use `deploy/`; for the production deployment use `deploy/production/`):

1. **Start `v0.40.0` with the old volume mounts in place.** Pin the ArcReel image to `arcreel/arcreel:0.40.0`. Do not use `latest`, which may pull 1.0 and be rejected by the startup pre-flight check. Keep the existing volume mounts and run `docker compose pull` and `docker compose up -d`. Both old volumes are still mounted, so the first startup merges their files into the data root. Confirm that the startup log contains the data root layout migration completion message (「数据根布局迁移完成」), and that the original log and credential files now appear under `deploy/projects/logs/` and `deploy/projects/vertex_keys/` (credential files may have been renamed to `vertex_cred_<credential-id>.json`).
2. **Then switch to the single-volume Compose file.** Remove the `./logs` and `./vertex_keys` volume lines from the Compose file (or switch to the `v0.40.0` Compose file and keep the image tag at `0.40.0`), then run `docker compose up -d` again. You can then delete `deploy/logs/` and `deploy/vertex_keys/`; if files remain in them (for example because a file with the same name already existed in the data root, or because the old volume was mounted read-only), first confirm that you no longer need them.

If you already switched to the single-volume Compose file but have not started `v0.40.0` yet, temporarily add the two volume lines back before the first startup, then follow the two phases above.

If you already switched to the single-volume Compose file and started `v0.40.0`, files in the old volumes are no longer merged automatically and must be copied by hand. The container wrote the old files as root, so prefix the commands with `sudo` if needed:

```bash
# Run in deploy/
docker compose stop arcreel

# Vertex credentials uploaded in Settings are saved as vertex_cred_<credential-id>.json, and ArcReel reads them by that file name, so keep the names unchanged
cp -p vertex_keys/vertex_cred_*.json projects/vertex_keys/
chmod 600 projects/vertex_keys/vertex_cred_*.json

# Put the old logs in a subdirectory of logs/ so they do not overwrite the arcreel.log already written by the new version
mkdir -p projects/logs/pre-upgrade
cp -Rp logs/. projects/logs/pre-upgrade/

docker compose start arcreel
```

After confirming that the Vertex credentials work in Settings, delete `deploy/logs/` and `deploy/vertex_keys/`. Credential files in the old directory whose names do not follow the `vertex_cred_<credential-id>.json` pattern are not read; upload those credentials again in Settings.

### 5.5 Project Schema Migrations {#project-schema-migrations}

ArcReel 1.0.0 uses project schema **`v23`**. Startup, ZIP import, and restoration of deleted projects upgrade `v0.40.0` projects directly from `v22` to `v23`. The upgrade converts structured prompts to plain text, moves ad briefs into episode sources, removes the project-wide grid setting and chapter breaks, and discards unconfirmed script plan drafts. Existing composites and storyboard images are preserved. At startup or ZIP import, ArcReel also checks previously upgraded v23 projects once for missing storyboard working copies and snapshots. It keeps the original files and stops the upgrade if the copies conflict. All timeline revisions are stored separately under `revisions/timeline/` in the project. The upgrade reads video and narration snapshots and records track durations. The report lists the revision count for each timeline and any clips whose original durations could not be verified. Read [Project Content and Upgrade Report](../guide/upgrade-1.0.md#project-upgrade) first.

- **Incompatible project directories and offline ZIP archives (below `v22`, newer than the current schema version, or invalid `schema_version`)**: startup scanning (including encoding normalization, Agent profile sync, and backup cleanup), regular project writes, and archive import reject them **before mutating any file on disk**, leaving original directories, backup files, and ZIP archives untouched. For live deployments below `v22`, upgrade through `v0.40.0` first; for offline legacy ZIP archives, convert and re-export them in an isolated `v0.40.0` instance. See the [1.0.0 Upgrade and Migration Guide](../guide/upgrade-1.0.md#compatibility-baseline).
- **Per-project version history and archive exchange**: each project stores its version history in a per-project SQLite database at `versions/history.sqlite3` (WAL mode), independent of the instance-level SQLite or PostgreSQL database. Project ZIP archives continue to exchange version records as logical `versions/versions.json` payloads: exports generate JSON from a consistent snapshot of the project version database without packaging live `history.sqlite3`, `-wal`, or `-shm` files, and imports validate and rebuild `versions/history.sqlite3` in a staging directory.
- **Automatic upgrades and backups**: at startup, ArcReel only runs schema upgrades or pending checkpoint finalization on projects within the supported range (`v22` through the current project schema version). [Back up the data root and database](#backup-and-restore) before upgrading and leave enough free disk space for migrations.

**Review migration results**

- Open **Upgrade report** in the project’s top bar to review changes and saved copies. Administrators can still read `.migration_report.json` in the project folder after acknowledgement. ZIP import shows a preview and skips the notice once confirmed. See [Review the report and retrieve originals](../guide/upgrade-1.0.md#review-report).
- If the report flags an unverified split position, [check the remaining text and restore splitting](../guide/upgrade-1.0.md#recover-split). If the file exists, save its remainder as episodes before splitting later files. If it was missing at upgrade, first verify the registered path and position and follow the guide to restore the file under the same name.
- After upgrading from an older release, check the global and project default models. ArcReel preserves the previously used models when it can reconstruct the choices; select a model in Settings if the old choice could not be recovered.
- Project-level migration backups sit beside modified files and end in `.bak.v<starting-version>-<timestamp>`. Copies kept to resolve conflicts end in `.kept.v<starting-version>-<number>`. ZIP imports start numbering at 1 and skip names already in use. Other upgrades start with the migration timestamp. Project-level backups cover only files touched by the migration; use your full pre-upgrade backup to restore the entire instance.

**Recover from a project migration failure**

1. Keep the project directory, backups, and saved copies. Check the startup log for disk space, permissions, project schema version, or damaged files. Do not hand-edit `schema_version` in `project.json`.
2. If the log reports a project schema older than `v22`, open and upgrade the project in ArcReel `v0.40.0` first before switching back to 1.0.0. For disk space or permission issues, fix the problem and restart the service so ArcReel retries the migration.

See the [project data migration reference](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/project-migrations.md) for implementation conventions.

### 5.6 Pin a Version {#pin-version}

`latest` is suitable for a quick evaluation, but pinning a release tag is a better choice for production.

Change the image in Compose to:

```yaml
image: arcreel/arcreel:X.Y.Z
```

Explicitly changing the version when upgrading reduces the risk of unintentionally pulling a new version.

## 6. Backup and Restore {#backup-and-restore}

ArcReel stores UI session history in `agent_session_event_log` inside the database, while each Harness's OAuth sign-in and native cold-resume state lives in its own state directory (`claude_data/`, `codex_data/`, `gemini_data/`, and `pi_data/` by default for Docker, or each Harness's default directory / configured `state_dir` for native or customized deployments). If any OAuth connection sets `state_dir` outside those four defaults or Compose mounts Harness state directories to custom host paths, inspect the effective `docker compose config` and each connection's actual `state_dir`, include those mounted directories in your backup, and restore them to their configured paths when migrating or restoring to another host.

After object storage is enabled under **Save new images to**, the content of remote images lives only in your S3-compatible object storage bucket; backups of the data root and the database contain only their records and a local cache that can be cleaned up. When restoring a backup, the connection must still point to the original bucket, and the objects in the bucket must be kept as well. ArcReel deletes image objects that are no longer used, so objects of projects or versions deleted after the backup may already be gone from the bucket, and those images cannot be read after restoring an older backup. If you need to restore to an earlier point in time, back up the objects under `arcreel-materials/` while writes are stopped (or enable versioning on the bucket), and put them back into the original bucket under the same keys when restoring; see [Save New Images to Object Storage](../guide/asset-storage.md#remote-image-storage).

Before backing up, use `docker compose config` to confirm which database and data root ArcReel actually uses. The `tar` examples use the default `docker-compose.yml`. Include every Compose file in use in the configuration archive, including automatically loaded override files and files selected by `COMPOSE_FILE` or `-f`. Preserve relative paths. After extracting the archive into the restore directory, update any `COMPOSE_FILE` or `-f` paths that point to the original directory. Load the restored files in their original order. See [Merge Compose files](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/).

### 6.1 Back Up a SQLite Deployment {#backup-sqlite}

Back up the entire data root, including projects, the default SQLite database, logs, managed CLIs, and Vertex credentials. Also archive the active Compose files, `.env`, and the per-Harness state directories (`claude_data/`, `codex_data/`, `gemini_data/`, and `pi_data/`).

Run the commands from the active Compose directory. The initial deployment uses `deploy/` and its `projects/` subdirectory by default. Find the actual data root on the host, then stop writes. For a custom mount with `ARCREEL_DATA_DIR`, set `data_dir` to the corresponding absolute host path:

```bash
data_dir="$(cd projects && pwd)"
# Custom data directory example: data_dir="/srv/arcreel/projects"

docker compose stop arcreel
```

Create the backup (the script runs in a subshell and archives whichever default Harness state directories currently exist so pre-1.0 deployments that only have `claude_data` succeed cleanly; if `docker compose config` shows any Harness state volume or custom `state_dir` mounted outside the current directory, or if you also back up object-storage images, complete those archives while ArcReel is still stopped and verify every command succeeds before restarting the service):

```bash
(
  set -euo pipefail
  backup_stamp="$(date +%Y%m%d-%H%M%S)"
  umask 077
  mkdir -p backups
  chmod 700 backups

  config_items=(docker-compose.yml .env)
  for state_dir in claude_data codex_data gemini_data pi_data; do
    if [ -d "${state_dir}" ]; then
      config_items+=("${state_dir}")
    fi
  done

  tar -czf "backups/arcreel-config-${backup_stamp}.tar.gz" "${config_items[@]}"

  tar -czf "backups/arcreel-projects-${backup_stamp}.tar.gz" \
    -C "${data_dir}" .
)
```

Archiving the entire `data_dir` after the service has stopped keeps the instance database `arcreel.db`, every project's version database `projects/<project-name>/versions/history.sqlite3`, and project media files at the same point in time. The configuration and data archives must use the same timestamp and be stored together. `umask 077` and backup directory mode `0700` restrict access to the credentials and project assets they contain. Both `arcreel.db` and each project's `versions/history.sqlite3` run in WAL mode; do not copy an individual `.db` or `.sqlite3` main file while ArcReel is writing to it. Committed transactions may still reside in the corresponding `-wal` file, and losing or mismatching `-wal` or `-shm` files can cause data loss or corruption. If downtime is not possible, use the SQLite Online Backup API (such as the `sqlite3` `.backup` command) or `VACUUM INTO` to create a consistent snapshot, or export a project ZIP archive for a single project instead of copying live database files directly with `cp`.

Restart the service once all backups have succeeded (or if you abort the backup):

```bash
docker compose start arcreel
```

To restore:

1. Stop ArcReel and keep the original deployment directory for rollback.
2. Extract the configuration archive into a new deployment directory. If any custom mounts still point to the original deployment's directories, update them to the new paths. Confirm that the data root mount points to a new, empty directory, then extract the full data archive into that empty directory.
3. Run `docker compose up -d --wait arcreel` from the restore directory. Check `/health` and open several projects to verify their images, videos, and version history.

### 6.2 Back Up a PostgreSQL Deployment {#backup-postgresql}

These database commands apply only when ArcReel connects to the `postgres` service in the same Compose project. For any other PostgreSQL deployment, see [Back Up and Restore External PostgreSQL](#external-postgresql-backup-restore). The examples use `arcreel` as both the database name and user, and read the password from `POSTGRES_PASSWORD` in the PostgreSQL container. If you changed the database name or user, adjust `-d`, `-U`, and authentication in the backup and restore commands to match.

Run these commands from the active production Compose directory. The initial deployment uses `deploy/production/` by default. Even when the instance uses PostgreSQL, each project's version history still lives in the data root at `projects/<project-name>/versions/history.sqlite3` (SQLite WAL mode) and is not included in `pg_dump`. Stop ArcReel while leaving PostgreSQL running, and keep ArcReel stopped until every backup completes (the SQL dump, configuration and Harness state archives, data root archive, plus any extra custom `state_dir`/host-mount or object-storage backups) so PostgreSQL, every project's SQLite version database, Harness state, and media files represent the same point in time and live `history.sqlite3` files are never archived with mismatched `-wal` state.

1. Stop ArcReel while leaving PostgreSQL running:

```bash
docker compose stop arcreel
```

2. Run the database and file archives in a subshell (skips new-engine directories absent on pre-1.0 deployments; if `docker compose config` shows any state directory or custom `state_dir` outside the current directory, or if object storage is enabled, complete those extra backups while ArcReel is still stopped before step 3):

```bash
(
  set -euo pipefail
  data_dir="$(pwd -P)/projects"
  # Custom data directory example: data_dir="/srv/arcreel/projects"
  umask 077
  mkdir -p backups
  chmod 700 backups

  backup_stamp="$(date +%Y%m%d-%H%M%S)"

  docker compose exec -T postgres sh -c \
    'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_dump -h 127.0.0.1 -U arcreel -d arcreel' \
    > "backups/arcreel-db-${backup_stamp}.sql"

  config_items=(.env docker-compose.yml)
  for state_dir in claude_data codex_data gemini_data pi_data; do
    if [ -d "${state_dir}" ]; then
      config_items+=("${state_dir}")
    fi
  done
  tar -czf "backups/arcreel-files-${backup_stamp}.tar.gz" "${config_items[@]}"
  tar -czf "backups/arcreel-projects-${backup_stamp}.tar.gz" \
    -C "${data_dir}" .
)
```

3. Restart ArcReel only after all backups (including any custom host mounts and object-storage backups) succeed—or if you decide to abort the backup:

```bash
docker compose start arcreel
```

Keep and restore the SQL dump, configuration archive, and data root archive with the same timestamp. The data root includes logs and Vertex credentials. The archived `docker-compose.yml` and `.env` preserve any custom `DATABASE_URL`. `umask 077` and backup directory mode `0700` ensure that the host-created SQL file and file archive are readable and writable only by the current user.

`pg_dump` reads `PGPASSWORD` through libpq. The command above sets it only for that `pg_dump` process inside the PostgreSQL container, allowing `docker compose exec -T` to run non-interactively without expanding the password into the host command line. For long-running host-side backup automation, use a PostgreSQL password file with `0600` permissions instead. Never put the password in a script or backup filename.

If `tar` reports `Permission denied`, the mounted directory contains files created by the container's root user that the current host user cannot read. Keep ArcReel stopped (or stop it again first), resolve the permission issue (or run with `sudo`), and rerun the entire step 2 backup block with a fresh timestamp before restricting read access to the backup files—never rerun a single `tar` command after restarting ArcReel. Start ArcReel in step 3 only after all backups succeed.

### 6.3 Restore PostgreSQL {#restore-postgresql}

This section restores the `postgres` service managed by the same Compose project. For an external database, see [Back Up and Restore External PostgreSQL](#external-postgresql-backup-restore).

Use the [archives and SQL dump with the same timestamp](#backup-postgresql). Start in the active production Compose directory and restore into a new sibling directory. Keep the original database and files for rollback. The steps use the default relative mount paths. For custom mounts, adjust the restored configuration to mount the extracted `projects/`, `claude_data/`, `codex_data/`, `gemini_data/`, and `pi_data/` directories in the new deployment directory, and point PostgreSQL to a new `pgdata/` path that does not yet exist in that directory. If you use image object storage, prepare [the objects from the same backup point](#backup-and-restore). The restored connection needs access to the matching images in the original bucket.

Extract the archives into an empty directory and check the restored configuration and credentials. If the file archive already contains `projects/`, use that data root. Replace the timestamp below and run all steps in the same shell.

```bash
set -euo pipefail

active_dir="$(pwd -P)"
backup_stamp=YYYYMMDD-HHMMSS
archive="${active_dir}/backups/arcreel-files-${backup_stamp}.tar.gz"
projects_archive="${active_dir}/backups/arcreel-projects-${backup_stamp}.tar.gz"
db_dump="${active_dir}/backups/arcreel-db-${backup_stamp}.sql"
test -s "${archive}" && test -s "${db_dump}" || exit 1

restore_dir="$(mktemp -d "$(dirname "${active_dir}")/arcreel-restored-XXXXXX")"
tar -xzf "${archive}" -C "${restore_dir}"
test -f "${restore_dir}/.env"
test -f "${restore_dir}/docker-compose.yml"
if [ ! -d "${restore_dir}/projects" ]; then
  mkdir "${restore_dir}/projects"
  tar -xzf "${projects_archive}" -C "${restore_dir}/projects"
fi
# Keep restored Harness state directories intact and create empty directories for any new Harnesses absent from legacy archives
for state_dir in claude_data codex_data gemini_data pi_data; do
  mkdir -p "${restore_dir}/${state_dir}"
done
test ! -e "${restore_dir}/pgdata" && test ! -L "${restore_dir}/pgdata" || exit 1
```

Run `docker compose config` in the restore directory. Confirm that the mounts use the new paths and that ArcReel’s `DATABASE_URL` points to the new deployment’s `postgres` service. Return to the original deployment directory and stop its stack. Then switch back to the restore directory and start only PostgreSQL.

```bash
cd "${active_dir}"
docker compose down
cd "${restore_dir}"
docker compose up -d postgres
docker compose ps postgres
```

Once PostgreSQL is healthy, import the SQL into the new, empty database. If you use a custom database name or user, create the empty database and the required roles in the restore instance first. The import runs in one transaction and rolls back automatically if it fails. Resolve the error before retrying, and start ArcReel only after the import succeeds.

```bash
docker compose exec -T postgres psql -X --single-transaction -v ON_ERROR_STOP=1 -U arcreel -d arcreel -f - < "${db_dump}"
```

Once the database and object storage are ready, create the ArcReel container from the restored configuration. Sign in and check projects, images, videos, version history, and important sessions.

```bash
docker compose up -d --wait arcreel
curl -f http://localhost:1241/health
```

After verification, run future Compose and backup commands from the restore directory. To roll back, run `docker compose down` there, then run `docker compose up -d` in the original directory.

### 6.4 Back Up and Restore External PostgreSQL {#external-postgresql-backup-restore}

1. Stop ArcReel writes. Identify the source database from the effective `DATABASE_URL` and back it up with your hosting provider’s tools or [`pg_dump`](https://www.postgresql.org/docs/18/app-pgdump.html). Archive the configuration and data root at the same point in time using the steps above. Skip the `pg_dump` command that runs inside Compose. Resume the original service after all backups finish.
2. Extract the configuration and data root into the new location, then update the host mounts in the restored configuration to use the new paths. Use your hosting provider’s restore tools, or [restore the SQL dump](https://www.postgresql.org/docs/18/backup-dump.html#BACKUP-DUMP-RESTORE) into a separate, empty database. Keep the original database for rollback.
3. Update the restored deployment’s `DATABASE_URL` and verify with `docker compose config` that it points to the restored database. Check the mounts and object storage. If both deployments use the same host port, run `docker compose stop arcreel` in the original deployment directory first. Then start ArcReel from the restore directory, check `/health`, and verify your project contents.

To roll back, run `docker compose stop arcreel` in the restore directory. Then run `docker compose up -d arcreel` in the original deployment directory.

## 7. Reverse Proxy and HTTPS {#reverse-proxy-and-https}

ArcReel does not currently support direct exposure to the public Internet. Private remote deployments must enable authentication and protect traffic with TLS, a VPN, or a secure tunnel. Do not publish port `1241` directly to an untrusted network. Recommended practices:

- Use Nginx, Caddy, Traefik, or a cloud load balancer;
- Configure HTTPS;
- Allow only the proxy server to access the ArcReel container port;
- Preserve long-lived SSE connections;
- Set sufficiently large upload limits and read timeouts.

The official Compose files use `1241:1241` by default, which publishes the backend port on every host network interface. Adding a reverse proxy alone does not close this direct access path. When the reverse proxy runs on the same host, change the `arcreel` service's port mapping before startup so it listens only on loopback:

```yaml
ports:
  - "127.0.0.1:1241:1241"
```

If the reverse proxy runs on a container network or another host, remove any unnecessary host port publishing and use the container network, host firewall, or an equivalent network policy to ensure only the proxy can access the ArcReel backend.

ArcReel handles cache headers and compression itself, so the reverse proxy needs no extra configuration for them:

- Media URLs with a version key (`?v=`, `?fp=`) or pointing to a `versions/` snapshot, and the content-hashed frontend build output under `/assets/`, return `Cache-Control: public, max-age=31536000, immutable`, so browsers reuse their local copy directly;
- Media URLs without a version key return `Cache-Control: no-cache`, so browsers revalidate with the server before each use and receive `304` when the file has not changed;
- The page entry HTML returns `no-store`, so browsers load the new frontend after an upgrade;
- Text responses such as JSON, JS, CSS, and HTML are gzip-compressed; SSE event streams, images, audio, and video are not compressed.

The reverse proxy should pass these response headers through unchanged. Do not override them with `expires`, `add_header Cache-Control`, or `proxy_hide_header`.

Nginx example. The example splits out the media file paths: SSE and regular API traffic run with proxy buffering off so events reach the browser in real time, while `/api/v1/files/`, `/api/v1/global-assets/`, and `/api/v1/global-materials/` run with proxy buffering on so Nginx receives images and videos first and releases the backend connection early.

```nginx
server {
    listen 443 ssl http2;
    server_name arcreel.example.com;

    ssl_certificate /etc/letsencrypt/live/arcreel.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/arcreel.example.com/privkey.pem;

    client_max_body_size 2g;

    # Compress text types only. Nginx does not recompress responses ArcReel has already compressed.
    # Do not add text/event-stream: compression buffering delays SSE events. Images, audio, and video are already compressed; do not add them either
    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_types text/plain text/css text/markdown application/json application/javascript image/svg+xml;

    # Project media and global assets: read-only GET, buffering on
    location ~ ^/api/v1/(files|global-assets|global-materials)/ {
        proxy_pass http://127.0.0.1:1241;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_buffering on;
        proxy_read_timeout 3600s;
    }

    location / {
        proxy_pass http://127.0.0.1:1241;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # ArcReel uses SSE to push Agent replies and project events
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

Certificate configuration depends on your infrastructure. You can use ACME/Let's Encrypt or certificates managed by your cloud platform.

## 8. Container Permissions and Runtime Boundaries {#container-permissions-and-sandbox}

ArcReel 1.0.0 targets single-operator and small-team self-hosted deployments and has retired the legacy `bwrap` / `socat` / `sandbox-exec` kernel file sandbox and relaxed container privileges (`seccomp:unconfined`, `apparmor:unconfined`, `NET_ADMIN`). The official Docker Compose setup runs under Docker's default security profiles across Linux, macOS, and Windows.

Runtime safety relies on the following explicit controls:

- **Embedded session permissions**. New sessions default to Auto (`auto`). Claude Code and Codex use native review when available. Without native review, Auto asks only before deleting or overwriting. Approval required allows only reads without asking. Auto-accept edits also allows edits. Full access allows all actions. The highest risk in a batch determines approval for the whole batch. Allow for session is available only for project edits (`edit`) and Harness file writes (`file_write`). Each grant covers one category across tools in the current session. Tightening permissions clears conflicting grants. When generation, deletion, overwrites, commands or other actions trigger a prompt, decide each request separately.
- **Harness limits and delegation**. If a mode is unavailable, the composer shows the closest supported stricter mode. If none is available, the session cannot start. The official container fixes mounted volume permissions on startup and drops privileges to the non-root `arcreel` user (UID 1000), allowing all four Claude Code modes including Full access. If you explicitly run ArcReel as root, Claude Code disables only Full access with a root-specific notice while keeping Auto (`auto`) available. Child agents cannot exceed the parent session’s permissions. The parent session handles their approval requests.
- **Process-environment secret isolation**: media provider secrets are banned from server and child process environment variables, and denylist filtering prevents agent and third-party MCP subprocesses from inheriting `ARCREEL_*` internal tokens or media provider secrets. Environment-variable filtering does not provide file-level isolation: `stdio` third-party MCP subprocesses run as the same OS user as ArcReel and can read files accessible to that user (such as Vertex credential files under the data root); enable only trusted MCP servers and see the [threat model](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md);
- **Explicit CLI path validation**: configured explicit CLI paths must be existing absolute paths, and local ACP commands are passed as literal argv arrays without shell expansion;
- **Multi-engine state volumes**: separate mounts for `.claude`, `.codex`, `.gemini`, and `.pi` preserve headless remote OAuth sign-in state across container rebuilds.

Production recommendations:

- Use a dedicated host or a well-isolated runtime environment;
- Do not mount the Docker socket into the container;
- Do not mount unnecessary host directories;
- Restrict access to administrative pages and enable authentication plus HTTPS on remote hosts;
- For team-shared instances, prefer metered unified provider API keys rather than sharing a single personal OAuth subscription;
- Keep ArcReel, local agent CLIs, and base images up to date;
- Treat project input from unknown sources with caution.

## 9. Monitoring Recommendations {#monitoring}

At minimum, monitor:

- Whether `/health` is available;
- Whether containers restart frequently;
- Available disk space;
- The growth rate of `projects/`;
- The size of the PostgreSQL data directory;
- Task failure rates;
- Provider rate limits and insufficient quotas;
- The most recent successful backup time.

Media assets usually grow faster than the database. Prioritize capacity alerts for the project directory.

## 10. Common Problems {#troubleshooting}

### Service Fails to Start {#service-wont-start}

```bash
docker compose ps
docker compose logs --tail=300 arcreel
```

Check:

- Whether `.env` exists;
- Whether port `1241` is already in use;
- Whether the image was pulled successfully; if not, see [Alternatives When Image Pulls Fail](#image-pull-alternatives);
- Whether the mounted directories are writable;
- Whether `POSTGRES_PASSWORD` is set for production deployments.

### Health Check Fails {#health-check-fails}

```bash
curl -v http://localhost:1241/health
docker compose logs --tail=300 arcreel
```

If the container has just started, check whether database migrations are still running.

### Cannot Log In {#cannot-log-in}

- Check `AUTH_USERNAME`;
- Check `AUTH_PASSWORD` in `.env`;
- If the password was left empty on first startup, check whether it was written back to the file;
- Check whether you ran `docker compose up -d` after editing `.env`, and whether the startup log has a WARNING that process environment variables differ from `.env`;
- Log in again after changing `AUTH_TOKEN_SECRET`.

### Agent Requests Fail {#agent-request-fails}

- Verify unified provider credentials and direct Agent connections (OAuth sign-in state or local ACP);
- Check the Base URL and model name;
- Check the network and proxy;
- Check whether the provider is rate-limiting requests;
- Use a small amount of content for verification. Do not run a complete novel through the whole pipeline on the first attempt.

### Tasks Remain Queued {#tasks-stuck-in-queue}

- Review the image, video, and audio concurrency settings;
- Check for abnormal tasks that have remained running for an extended period;
- Check the provider's RPM quota;
- Check whether a preceding task is still incomplete.

### Rapid Disk Growth {#disk-growth}

From the Compose directory, check how much space each part of the data root uses:

```bash
du -sh projects/*
find projects/projects -type f -size +500M
```

Do not directly delete files referenced by current projects. To reduce disk usage, archive projects, remove unused projects, and keep only the versions you need.

## 11. Go-Live Checklist {#go-live-checklist}

- [ ] Use PostgreSQL;
- [ ] Pin the release image version;
- [ ] Set a strong `AUTH_PASSWORD`;
- [ ] Set a fixed `AUTH_TOKEN_SECRET`;
- [ ] Configure HTTPS;
- [ ] Do not expose `1241` directly;
- [ ] Verify that SSE works correctly;
- [ ] Back up the database and the data root;
- [ ] Complete a restoration drill;
- [ ] Configure disk space and health-check alerts;
- [ ] Confirm that model API keys do not appear in logs or the repository;
- [ ] Read the license and `NOTICE`.
