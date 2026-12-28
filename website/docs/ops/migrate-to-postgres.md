---
id: migrate-to-postgres
title: 从 SQLite 迁移到 PostgreSQL
description: 将现有 Docker SQLite 部署的数据库与项目数据迁移至 PostgreSQL 生产部署，并完成校验与回滚准备。
sidebar_position: 6
---

# 从 SQLite 迁移到 PostgreSQL {#migrate-to-postgres}

本文档适用于已有默认 Docker SQLite 部署（`deploy/`），希望将历史数据迁移至 `deploy/production/` PostgreSQL 部署的管理员。以下命令均在**仓库根目录**执行，并请保持在同一个 shell 会话中以复用变量。

:::warning 实验性迁移与校验提示

全新部署建议直接从 `deploy/production/` 启动 PostgreSQL，无需经过 SQLite 转换。`pgloader` 会根据 SQLite 推断 PostgreSQL 表结构与类型，迁移完成后务必逐表核对记录数、执行接口与项目读写冒烟测试，并在验证通过前完整保留 SQLite 快照与原 `deploy/` 目录以便回滚。

:::

## 数据去向 {#data-mapping}

| 源路径 | 用途 | 迁移处理 |
| --- | --- | --- |
| `deploy/projects/arcreel.db` | SQLite 运行数据库 | 先生成校验快照，再经 `pgloader` 导入 PostgreSQL |
| `deploy/projects/` 其余文件 | 项目目录、媒体、每项目 `versions/history.sqlite3`、日志与凭据 | 复制到 `deploy/production/projects/`，移除顶层 `arcreel.db*` |
| `deploy/{claude,codex,gemini,pi}_data/` | Harness 登录态与运行态 | 复制到 `deploy/production/` 同名目录 |
| `deploy/production/pgdata/` | PostgreSQL 集群数据 | 由 PostgreSQL 初始化，切勿放入 SQLite 或项目文件 |

## 前置条件 {#prerequisites}

- 已安装 Docker、Docker Compose 与 `sqlite3` 命令行工具（先运行 `sqlite3 --version` 确认）。
- 当前 SQLite 实例已运行 1.x（数据库位于 `deploy/projects/arcreel.db`）。若仍为旧版 `.arcreel.db`，请先完成[从 0.x 升级](./upgrade-from-0.x.md)。
- `deploy/production/` 下的 `pgdata/`、`projects/` 与四个 Harness 状态目录均不存在或为空。

## 迁移步骤 {#migration-steps}

### 1. 停止默认 SQLite 部署 {#stop-services}

在仓库根目录执行。如果原部署用 `ARCREEL_DATA_DIR` 挂载了自定义目录，把 `source_projects` 改为该宿主机绝对路径：

```bash
cd "$(git rev-parse --show-toplevel)"
source_projects="$(cd deploy/projects && pwd)"

test -f "${source_projects}/arcreel.db" || { echo "找不到 ${source_projects}/arcreel.db" >&2; exit 1; }
docker compose -f deploy/docker-compose.yml down
```

在迁移验证完成前，不要重新启动 `deploy/` 中的旧服务。

### 2. 生成并校验一致快照 {#backup-sqlite}

```bash
set -euo pipefail
backup_stamp="$(date +%Y%m%d-%H%M%S)"
umask 077
mkdir -p deploy/backups
chmod 700 deploy/backups
sqlite_snapshot="$(cd deploy/backups && pwd)/arcreel-sqlite-${backup_stamp}.db"

sqlite3 "${source_projects}/arcreel.db" ".backup '${sqlite_snapshot}'"
check_result="$(sqlite3 "${sqlite_snapshot}" "PRAGMA quick_check;")"
test "${check_result}" = "ok" || { echo "SQLite 快照校验失败：${check_result}" >&2; exit 1; }

tar -czf "deploy/backups/arcreel-source-${backup_stamp}.tar.gz" -C "${source_projects}" .
cp deploy/.env "deploy/backups/arcreel-source-${backup_stamp}.env"
```

**预期结果**：命令无报错退出，`deploy/backups/` 下生成通过 `PRAGMA quick_check` 的快照、配套数据根归档与 `.env` 副本。

### 3. 准备生产配置并复制文件 {#configure-env}

创建 `deploy/production/.env`（若已存在请先人工核对，切勿覆盖）：

```bash
test ! -e deploy/production/.env || { echo "deploy/production/.env 已存在，请人工核对" >&2; exit 1; }
cp deploy/production/.env.example deploy/production/.env
```

编辑 `deploy/production/.env`，填入认证配置和通过 `openssl rand -hex 16` 生成的纯十六进制 `POSTGRES_PASSWORD`。若密码包含 URL 特殊字符，请同时设置百分号编码后的 `POSTGRES_PASSWORD_URLENCODED`（详见[生产部署](./deployment.md#postgresql-deployment)）。

确认生产目标目录为空后，复制数据根（排除顶层 SQLite 文件）与已有 Harness 状态目录：

```bash
set -euo pipefail
for name in projects pgdata claude_data codex_data gemini_data pi_data; do
  dir="deploy/production/${name}"
  if [ -d "${dir}" ] && [ -n "$(find "${dir}" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "错误：${dir} 非空，停止迁移" >&2
    exit 1
  fi
done

mkdir -p deploy/production/projects
tar -C "${source_projects}" -cf - . | tar -C deploy/production/projects -xf -
rm -f deploy/production/projects/arcreel.db \
  deploy/production/projects/arcreel.db-wal \
  deploy/production/projects/arcreel.db-shm

for state_dir in claude_data codex_data gemini_data pi_data; do
  if [ -d "deploy/${state_dir}" ]; then
    mkdir -p "deploy/production/${state_dir}"
    tar -C "deploy/${state_dir}" -cf - . | tar -C "deploy/production/${state_dir}" -xf -
  fi
done
```

### 4. 仅启动 PostgreSQL {#start-postgresql}

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml up -d --wait postgres
```

### 5. 使用独立 pgloader 导入数据 {#migrate-data}

:::danger 切勿对非空目标库重复执行

`pgloader` 导入 SQLite 时默认启用 `include drop`，会用 `CASCADE` 删除目标库中的同名表再重建结构与数据。只能对本流程刚初始化的空 `arcreel` 数据库执行一次。若迁移失败，请重建空库后再重试，切勿在 ArcReel 已写入数据后重跑。

:::

官方 `arcreel` 镜像以非 root 用户运行且不含 `pgloader`，不要在 `arcreel` 容器内运行 `apt-get install`。任选下面一种方式导入：

**方式 A（独立 `dimitri/pgloader` 容器，适用于 `x86_64` 主机）**：将只读快照挂入独立 `pgloader` 容器，接入同一 Compose 网络：

```bash
set -euo pipefail
pg_container="$(docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml ps -q postgres)"
pg_network="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "${pg_container}")"

(
  set -a
  source deploy/production/.env
  set +a
  docker run --rm --network "${pg_network}" \
    --entrypoint sh \
    -v "${sqlite_snapshot}:/migration-source.db:ro" \
    -e "PG_URI=postgresql://arcreel:${POSTGRES_PASSWORD_URLENCODED:-$POSTGRES_PASSWORD}@postgres:5432/arcreel" \
    dimitri/pgloader:latest \
    -c 'exec pgloader sqlite:///migration-source.db "$PG_URI"'
)
```

**方式 B（宿主机本地 `pgloader`，适用于 ARM64 主机或需直连宿主机工具的场景）**：在宿主机安装 `pgloader`（如 `apt install pgloader` 或 `brew install pgloader`），临时在 `deploy/production/docker-compose.yml` 的 `postgres` 服务添加 `ports: ["127.0.0.1:5432:5432"]` 并执行 `up -d postgres`，然后导入并在完成后立即撤掉该端口映射：

```bash
(
  set -a
  source deploy/production/.env
  set +a
  pgloader "sqlite://${sqlite_snapshot}" \
    "postgresql://arcreel:${POSTGRES_PASSWORD_URLENCODED:-$POSTGRES_PASSWORD}@127.0.0.1:5432/arcreel"
)
```

### 6. 核对记录数 {#verify-data}

分别统计 PostgreSQL 与 SQLite 快照中的核心表行数，确认完全一致后再启动 ArcReel：

```bash
query="SELECT 'tasks' AS tbl, COUNT(*) FROM tasks
UNION ALL SELECT 'api_calls', COUNT(*) FROM api_calls
UNION ALL SELECT 'agent_sessions', COUNT(*) FROM agent_sessions
UNION ALL SELECT 'api_keys', COUNT(*) FROM api_keys;"

docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml \
  exec -T postgres psql -U arcreel -d arcreel -c "${query}"
sqlite3 "${sqlite_snapshot}" "${query}"
```

### 7. 启动服务并执行冒烟测试 {#start-all-services}

```bash
docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml up -d --wait
curl -f http://127.0.0.1:1241/health
```

本机打开 `http://127.0.0.1:1241` 登录验证；需要远程访问时，先按[远程访问与 HTTPS](./remote-access.md)配置回环绑定与 HTTPS 反向代理，切勿直接经明文公网 IP 访问 `1241`。

上线前完成以下核验：

1. 打开已有项目，确认分集脚本、图片、视频与版本历史完整可读。
2. 新建一个测试项目或提交一条轻量编辑与任务查询，确认写入和任务记录正常落入 PostgreSQL。

## 回滚到 SQLite {#rollback-to-sqlite}

上述流程未改动 `${source_projects}` 和 `deploy/.env`。若验证未通过，按以下步骤切回原 SQLite 部署：

1. 停止 PostgreSQL 部署：

   ```bash
   cd "$(git rev-parse --show-toplevel)"
   docker compose --env-file deploy/production/.env -f deploy/production/docker-compose.yml down
   ```

2. 若 `${source_projects}` 完好，直接重启原部署；若原目录已损坏，先将损坏目录移走留存，再从第 2 步的同一时间标签备份完整还原（切勿只覆盖单个 `arcreel.db` 而遗留旧 `-wal` / `-shm`）：

   ```bash
   docker compose -f deploy/docker-compose.yml up -d --wait
   curl -f http://127.0.0.1:1241/health
   ```

3. 登录后抽查项目和任务记录。在确认回滚稳定前，保留 `deploy/production/pgdata/`、`deploy/production/projects/` 与 `deploy/backups/` 供排查。
