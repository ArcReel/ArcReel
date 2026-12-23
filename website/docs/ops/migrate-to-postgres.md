---
id: migrate-to-postgres
title: 从 SQLite 迁移到 PostgreSQL
sidebar_position: 2
---

# 从 SQLite 迁移到 PostgreSQL {#migrate-to-postgres}

本文档适用于已使用默认 Docker + SQLite 部署 ArcReel、希望切换到 `deploy/production/` PostgreSQL 部署的场景。以下命令均在 ArcReel 仓库根目录执行。

迁移前先区分以下数据：

| 路径 | 用途 | 迁移处理 |
|---|---|---|
| `deploy/projects/arcreel.db` | 默认部署的 SQLite 数据库 | 由 pgloader 导入 PostgreSQL |
| `deploy/projects/` 中的其他文件 | 项目元数据、媒体资产、日志、Vertex 凭据等 | 复制到 `deploy/production/projects/` |
| `deploy/claude_data/`、`deploy/codex_data/`、`deploy/gemini_data/`、`deploy/pi_data/`（如有） | 各 Harness 的登录态与运行态数据 | 复制到 `deploy/production/` 下的同名目录 |
| `deploy/production/pgdata/` | PostgreSQL 集群数据 | 由 PostgreSQL 初始化，不放项目文件或 SQLite 文件 |

以下命令统一使用 shell 变量 `source_projects` 指向宿主机上的源数据根目录。默认部署会将其设为 `deploy/projects/` 的绝对路径；如果通过 `ARCREEL_DATA_DIR` 和自定义挂载修改了容器内的数据目录，请在第 1 步将 `source_projects` 改为对应的宿主机绝对路径。由于容器内路径与宿主机路径可能不同，本文不会直接从 `.env` 推导该值。整个迁移过程中请保持在同一个 shell 中操作，以便复用此变量。

## 前置条件 {#prerequisites}

- 已安装 Docker 和 Docker Compose
- 已安装 `sqlite3` 命令行工具（先运行 `sqlite3 --version` 确认）
- ArcReel 当前使用默认 SQLite 部署，数据库位于 `deploy/projects/arcreel.db`。如果该目录下仍是旧文件名 `.arcreel.db`，说明尚未用新版本启动过，请先按[数据根布局迁移](./deployment.md#data-root-layout-migration)完成升级
- `deploy/production/` 下的 `pgdata/`、`projects/`、`claude_data/`、`codex_data/`、`gemini_data/` 与 `pi_data/` 均不存在或为空。

## 迁移步骤 {#migration-steps}

### 1. 停止 ArcReel 服务 {#stop-services}

```bash
cd "$(git rev-parse --show-toplevel)"

source_projects="$(cd deploy/projects && pwd)"
# 自定义数据目录示例：source_projects="/srv/arcreel/projects"

if [ ! -f "${source_projects}/arcreel.db" ]; then
  echo "错误：${source_projects}/arcreel.db 不存在" >&2
  exit 1
fi

docker compose -f deploy/docker-compose.yml down
```

在迁移验证完成之前，请勿重新启动默认部署，以免 SQLite 数据库和项目资产继续产生新的写入。

### 2. 生成一致备份 {#backup-sqlite}

```bash
set -euo pipefail

backup_stamp="$(date +%Y%m%d-%H%M%S)"
umask 077
mkdir -p deploy/backups
chmod 700 deploy/backups
sqlite_snapshot="$(cd deploy/backups && pwd)/arcreel-sqlite-${backup_stamp}.db"

sqlite3 "${source_projects}/arcreel.db" \
  ".backup '${sqlite_snapshot}'"

check_result="$(sqlite3 "${sqlite_snapshot}" \
  "PRAGMA quick_check;")"

if [ "${check_result}" != "ok" ]; then
  echo "错误：SQLite 备份 quick_check 未通过" >&2
  exit 1
fi

tar -czf "deploy/backups/arcreel-source-${backup_stamp}.tar.gz" \
  -C "${source_projects}" .

cp deploy/.env "deploy/backups/arcreel-source-${backup_stamp}.env"
```

上述检查仅接受 `PRAGMA quick_check;` 精确返回 `ok`；任一备份、校验、归档或配置复制命令失败都会立即停止迁移。`sqlite3 .backup` 通过 SQLite 备份 API 生成包含已提交 WAL 内容的一致快照；不要在服务运行时只用 `cp` 复制 `arcreel.db`。SQLite 的 `arcreel.db-wal` 可能存有已提交但尚未 checkpoint 的事务，与主文件分离可能导致数据丢失或备份损坏。配套的 tar 归档保存 `source_projects` 的完整内容，旁边的 `.env` 副本保存默认部署配置；回滚时两者必须使用相同时间标签。`umask 077` 与目录模式 `0700` 会限制其中凭据和项目资产的读取权限。

### 3. 准备 PostgreSQL 部署 {#configure-env}

创建生产配置：

```bash
if [ -e deploy/production/.env ]; then
  echo "错误：deploy/production/.env 已存在；请保留并人工核对，禁止覆盖" >&2
  exit 1
fi

cp deploy/production/.env.example deploy/production/.env
```

如果生产配置已存在，上述检查会报错并退出当前 shell；请先人工核对并保留其中的有效设置，切勿直接覆盖。

编辑 `deploy/production/.env`，设置认证参数与 PostgreSQL 密码：

```env
AUTH_USERNAME=admin
AUTH_PASSWORD=请设置强密码
AUTH_TOKEN_SECRET=请设置长期固定的随机密钥
POSTGRES_PASSWORD=请设置只含字母和数字的数据库密码
```

`DATABASE_URL` 已在生产 Compose 中自动拼接。由于后续迁移命令也会将该密码拼入 pgloader 的 PostgreSQL URI，建议使用 `openssl rand -hex 16` 生成 URL 安全的密码。如果必须包含特殊字符，请按[部署指南的说明](./deployment.md#postgresql-start)分别保存原始密码与百分号编码后的 URI 密码，切勿将编码值直接填作 `POSTGRES_PASSWORD`。下面的 pgloader 命令在检测到 `POSTGRES_PASSWORD_URLENCODED` 时会优先使用该变量。

运行目标目录检查。若目标目录不存在或为空，不会有任何输出；一旦发现任何文件（包括隐藏文件），则会报错并退出当前 shell：

```bash
for target_name in projects pgdata claude_data codex_data gemini_data pi_data; do
  target_dir="deploy/production/${target_name}"
  if [ -L "${target_dir}" ]; then
    echo "错误：${target_dir} 是符号链接；停止迁移" >&2
    exit 1
  fi
  if [ -e "${target_dir}" ] && [ ! -d "${target_dir}" ]; then
    echo "错误：${target_dir} 已存在且不是目录；停止迁移" >&2
    exit 1
  fi

  if [ -d "${target_dir}" ]; then
    first_entry="$(find "${target_dir}" -mindepth 1 -maxdepth 1 -print -quit)" || exit 1
    if [ -n "${first_entry}" ]; then
      echo "错误：${target_dir} 非空；停止迁移且禁止覆盖" >&2
      exit 1
    fi
  fi
done
```

将数据根目录中的内容（项目、媒体资产及其他运行数据）和已有的 Harness 状态目录复制到生产目录，并删掉一并复制过去的 SQLite 数据库文件（仅删除数据根顶层的 `arcreel.db` 及其 `-wal` / `-shm`，不会影响项目子目录中的同名前缀文件）：

```bash
set -euo pipefail

mkdir -p deploy/production/projects
tar -C "${source_projects}" -cf - . | \
  tar -C deploy/production/projects -xf -
rm -f deploy/production/projects/arcreel.db \
  deploy/production/projects/arcreel.db-wal \
  deploy/production/projects/arcreel.db-shm

for state_dir in claude_data codex_data gemini_data pi_data; do
  if [ -d "deploy/${state_dir}" ]; then
    mkdir -p "deploy/production/${state_dir}"
    tar -C "deploy/${state_dir}" -cf - . | \
      tar -C "deploy/production/${state_dir}" -xf -
  fi
done
```

严格模式会在目录创建或管道任一端失败时立即停止，禁止继续使用不完整的资产副本。

### 4. 启动 PostgreSQL {#start-postgresql}

先只启动数据库服务：

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml up -d postgres
```

等待健康检查通过：

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml ps
```

### 5. 迁移数据 {#migrate-data}

在 ArcReel 容器内使用 pgloader 将第 2 步校验过的 SQLite 快照迁入 PostgreSQL。

:::danger

**不要对已有数据的目标重复执行。** pgloader 的 SQLite 默认选项包含 `include drop`：它会用 `CASCADE` 删除目标中与源数据库同名的表，再重建结构和导入数据。它并非“跳过已有表”，因此只能对本流程刚初始化的空 `arcreel` 数据库执行一次。如果迁移失败，先确认目标没有需要保留的数据，重建空目标后再重试；不要在 ArcReel 已经向 PostgreSQL 写入数据后重跑。

:::

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml run --rm \
  -v "${sqlite_snapshot}:/migration-source.db:ro" \
  arcreel bash -c '
    apt-get update &&
    apt-get install -y --no-install-recommends pgloader &&
    pgloader sqlite:///migration-source.db \
             "postgresql://arcreel:${POSTGRES_PASSWORD_URLENCODED:-$POSTGRES_PASSWORD}@postgres:5432/arcreel"
  '
```

pgloader 会自动处理 SQLite 与 PostgreSQL 之间的常见类型和语法差异，并重置导入表的序列。

### 6. 验证数据 {#verify-data}

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml \
  exec postgres psql -U arcreel -d arcreel -c "
  SELECT 'tasks' AS tbl, COUNT(*) FROM tasks
  UNION ALL
  SELECT 'api_calls', COUNT(*) FROM api_calls
  UNION ALL
  SELECT 'agent_sessions', COUNT(*) FROM agent_sessions
  UNION ALL
  SELECT 'api_keys', COUNT(*) FROM api_keys;
"
```

请与迁移所用的快照逐表核对记录数。如果数量不一致或 pgloader 报错，请先排查原因，暂勿启动 ArcReel。

```bash
sqlite3 "${sqlite_snapshot}" "
  SELECT 'tasks', COUNT(*) FROM tasks
  UNION ALL
  SELECT 'api_calls', COUNT(*) FROM api_calls
  UNION ALL
  SELECT 'agent_sessions', COUNT(*) FROM agent_sessions
  UNION ALL
  SELECT 'api_keys', COUNT(*) FROM api_keys;
"
```

### 7. 启动完整服务 {#start-all-services}

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml up -d
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml ps
curl -f http://localhost:1241/health
```

访问 `http://<你的IP>:1241` 验证服务正常。

---

## 回滚到 SQLite {#rollback-to-sqlite}

以上迁移流程不会改写 `source_projects` 指向的源数据目录和 `deploy/.env`，因此正常回滚应重新启动原 SQLite 部署，而不是修改生产 `.env`。如果在新的 shell 中回滚，先按第 1 步重新设置 `source_projects`：

1. 停止 PostgreSQL 生产部署：

   ```bash
   cd "$(git rev-parse --show-toplevel)"
   docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml down
   ```

2. 确认 `${source_projects}/arcreel.db` 和 `deploy/.env` 仍在。如果源目录被修改或损坏，先选定第 2 步中同一时间标签的两个备份文件，再执行：

   ```bash
   set -euo pipefail

   archive="deploy/backups/arcreel-source-YYYYMMDD-HHMMSS.tar.gz"
   env_backup="deploy/backups/arcreel-source-YYYYMMDD-HHMMSS.env"
   preserved="${source_projects}.before-rollback-$(date +%Y%m%d-%H%M%S)"

   mv -- "${source_projects}" "${preserved}"
   mkdir -p "${source_projects}"
   tar -xzf "${archive}" -C "${source_projects}"
   cp "${env_backup}" deploy/.env
   ```

   上述命令会先完整移走旧的源目录，再新建空目录并解压归档，避免残留归档中不存在的旧文件。仅在解压成功后才会恢复 `.env`；切勿只覆盖主 SQLite 文件而留下不匹配的 `-wal` 或 `-shm` 文件。在回滚验证完成前，请保留 `${preserved}` 目录。

3. 重新启动 SQLite 默认部署：

   ```bash
   docker compose -f deploy/docker-compose.yml up -d
   docker compose -f deploy/docker-compose.yml ps
   curl -f http://localhost:1241/health
   ```

4. 登录后抽查项目、图片、视频和任务记录，并在已恢复的 `${source_projects}/arcreel.db` 上运行第 6 步的统计查询。

5. 在回滚验证完成前，保留 `deploy/production/pgdata/`、`deploy/production/projects/` 和迁移备份以便排查，不要删除。`POSTGRES_PASSWORD` 位于独立的 `deploy/production/.env`，无需从 `deploy/.env` 移除。

如果原先使用了自定义 Compose 配置或数据挂载，启动前还需将环境变量中的 `DATABASE_URL` 恢复为 SQLite URL 或取消设置，确认 `ARCREEL_DATA_DIR` 仍指向容器内的原数据目录，并核实该挂载映射到宿主机上的 `${source_projects}`。
