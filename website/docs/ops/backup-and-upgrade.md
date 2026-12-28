---
id: backup-and-upgrade
title: 备份与升级
description: 在 Docker SQLite 或 PostgreSQL 部署上执行常规版本升级、全站备份、恢复与回滚。
sidebar_position: 3
---

# 备份与升级 {#backup-and-upgrade}

本文档面向已运行 1.x 的 Docker 部署，涵盖常规版本升级、全站备份、恢复与回滚。如果你的实例仍停留在 `0.x`，请先阅读[从 0.x 升级](./upgrade-from-0.x.md)。

ArcReel 不支持降级。升级会改写数据库结构或项目结构，旧版本无法读取升级后的数据。要回到旧版本，必须停止服务并恢复升级前的完整备份。

## 常规升级 {#routine-upgrade}

### 前置条件 {#upgrade-prerequisites}

- 当前工作目录为你实际使用的 Compose 目录：默认 SQLite 部署为 `deploy/`，生产 PostgreSQL 部署为 `deploy/production/`。
- 已阅读目标版本的 [CHANGELOG](https://github.com/ArcReel/ArcReel/blob/main/CHANGELOG.md) 与 Release 说明。
- 已完成下文的[全站备份](#full-site-backup)并记录当前镜像标签。

### 固定版本标签 {#pin-release-tag}

生产环境建议固定明确的 Release 标签，避免 `latest` 意外跨版本拉取：

```yaml
services:
  arcreel:
    image: arcreel/arcreel:X.Y.Z
```

### 执行升级 {#run-upgrade}

在对应 Compose 目录（`deploy/` 或 `deploy/production/`）中执行：

```bash
docker compose pull
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

**预期结果**：容器状态为 `healthy`，`/health` 返回 HTTP 200 且响应中的 `commit` 字段更新为新版本提交号。PostgreSQL 部署可同时检查 `docker compose logs --tail=100 arcreel` 确认 Alembic 迁移完成。

**停机宽限与在途任务**：Compose 默认配置 `stop_grace_period: 60s`。容器收到停机信号后，服务停止领取新任务、断开浏览器 SSE 连接（新实例就绪后自动重连），并等待短时任务和 Agent 会话退出。超出宽限期仍在运行的视频任务，仅当具备有效检查点且供应商支持续查时（Grok、Vidu 等不支持续查的供应商会直接标记失败），重启后才会自动续查并取回结果。如需更长的本地渲染收尾时间，可在 Compose 文件中调高 `stop_grace_period`。

## 全站备份 {#full-site-backup}

完整站点快照必须包含同一时间点的四个部分：

1. **数据根**（默认 `./projects`，容器内 `/app/projects`）：包含全部项目、媒体资产、每项目独立的 `versions/history.sqlite3`、SQLite 模式下的 `arcreel.db`、日志、托管 CLI 与 Vertex 凭据。
2. **Compose 与配置**：当前使用的 `docker-compose.yml`（及任何 override 文件）、`.env` 以及 Harness 状态目录（`claude_data/`、`codex_data/`、`gemini_data/`、`pi_data/`，以及任何自定义 `state_dir`）。
3. **PostgreSQL 数据库转储**（仅 PostgreSQL 部署）：即使实例库使用 PostgreSQL，每个项目的版本历史仍保存在数据根内的 `versions/history.sqlite3`，`pg_dump` 不包含它们。
4. **远端对象存储对象**（仅启用[对象存储](./object-storage.md)时）：存储在桶内 `arcreel-materials/` 下的图片不在本地数据根备份中，需在停写期间同步备份桶对象或为桶开启版本控制。

备份前先在 Compose 目录运行 `docker compose config`，核对生效的宿主机挂载路径和数据库连接。

### 备份步骤 {#backup-steps}

在 Compose 目录（`deploy/` 或 `deploy/production/`）执行。若通过 `ARCREEL_DATA_DIR` 或自定义卷将数据根挂载在别处，请把 `data_dir` 替换为实际宿主机绝对路径。

1. 停止 ArcReel 写入（PostgreSQL 部署保持 `postgres` 容器运行）：

   ```bash
   docker compose stop arcreel
   ```

   `arcreel.db` 与各项目的 `versions/history.sqlite3` 都使用 SQLite WAL 模式。切勿在服务运行期间直接 `cp` 活动 `.db` 或 `.sqlite3` 文件，否则缺失或错配 `-wal` / `-shm` 文件会导致数据损坏。确实无法停服时，应使用 `sqlite3` 的 `.backup` 或 `VACUUM INTO` 生成单库一致快照。

2. 在子 shell 中用同一时间标签归档配置、数据根，以及（PostgreSQL 部署时）数据库转储：

   ```bash
   (
     set -euo pipefail
     data_dir="$(cd projects && pwd)"
     backup_stamp="$(date +%Y%m%d-%H%M%S)"
     umask 077
     mkdir -p backups
     chmod 700 backups

     # 仅 PostgreSQL 部署执行此段：若 Compose 定义了 postgres 服务则强制要求运行并转储
     if docker compose config --services | grep -qx postgres; then
       docker compose ps --services --status running | grep -qx postgres || {
         echo "错误：postgres 服务未运行，已中止备份" >&2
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

   `umask 077` 与 `chmod 700 backups` 确保包含密钥的备份文件仅对当前用户可读。若 `tar` 报 `Permission denied`，请保持 `arcreel` 处于停止状态，修复权限或改用 `sudo` 后使用新时间标签重跑整段备份脚本，不要重启服务后单独补跑。

3. 如启用了对象存储或自定义 `state_dir`，在停写期间完成对应备份，然后恢复服务：

   ```bash
   docker compose start arcreel
   curl -f http://127.0.0.1:1241/health
   ```

**预期结果**：`backups/` 下生成同一时间戳的 `arcreel-config-*.tar.gz`、`arcreel-projects-*.tar.gz`，PostgreSQL 部署还包含 `arcreel-db-*.sql`。请将配套归档一并保存到异机或离线存储。

## 全站恢复与回滚 {#restore-and-rollback}

始终恢复到一个全新的相邻目录，保留原部署目录用于回滚。以下在原 Compose 目录执行，将 `YYYYMMDD-HHMMSS` 替换为目标备份时间标签。

### 1. 解包到全新目录 {#unpack-backup}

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

如果原 Compose 文件包含指向绝对路径的自定义挂载，先编辑 `${restore_dir}/docker-compose.yml` 指向新位置；如回滚前使用的是 `latest` 标签，请先将 `${restore_dir}/docker-compose.yml` 中的镜像固定为升级前记录的精确版本标签或摘要（否则会用新镜像启动旧数据）。随后在 `${restore_dir}` 运行 `docker compose config` 核对挂载、镜像与数据库配置。如启用了对象存储，确认同一时间点的桶对象已就位。

### 2. 切换并启动恢复实例 {#start-restored-instance}

先停止原部署释放端口 `1241`：

```bash
cd "${active_dir}"
docker compose down
```

- **SQLite 部署**：在 `${restore_dir}` 启动服务并验证：

  ```bash
  cd "${restore_dir}"
  docker compose up -d --wait arcreel
  curl -f http://127.0.0.1:1241/health
  ```

- **PostgreSQL 部署**：先只启动空数据库，再在单事务中导入 SQL，成功后启动 ArcReel：

  ```bash
  cd "${restore_dir}"
  docker compose up -d --wait postgres
  docker compose exec -T postgres psql -X --single-transaction -v ON_ERROR_STOP=1 \
    -U arcreel -d arcreel -f - < "${active_dir}/backups/arcreel-db-${backup_stamp}.sql"
  docker compose up -d --wait arcreel
  curl -f http://127.0.0.1:1241/health
  ```

登录后打开项目，核对图片、视频、版本历史与任务记录。

### 3. 回滚路径 {#rollback-path}

如果升级或恢复验证未通过，立即切回保留的原部署目录：

```bash
cd "${restore_dir}"
docker compose down
cd "${active_dir}"
docker compose up -d
curl -f http://127.0.0.1:1241/health
```

## 外部 PostgreSQL 备份与恢复 {#external-postgresql}

若 ArcReel 通过 `DATABASE_URL` 连接托管或外部 PostgreSQL：

1. 停止 `arcreel` 容器后，使用托管平台快照或 `pg_dump` 备份外部库，并按上文归档同一时间点的配置与数据根，完成后重启 `arcreel`。
2. 恢复时将配置与数据根解包到新目录，把 SQL 恢复到一个新的空外部库（保留原库用于回滚），将新目录的 `DATABASE_URL` 指向该新库，停掉原实例后启动新实例并核对 `/health` 与项目数据。
