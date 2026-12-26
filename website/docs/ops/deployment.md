---
id: deployment
title: 部署与运维
description: 部署桌面版或 Docker 自托管 ArcReel，配置数据库、环境变量与持久化目录。
sidebar_position: 1
---

# 部署与运维 {#deployment}

本文档说明 ArcReel 的部署方式、桌面版运维、Docker 容器部署、项目结构迁移与环境变量。正式支持边界见 [SECURITY.md](https://github.com/ArcReel/ArcReel/blob/main/SECURITY.md)，完整威胁模型见 [threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md)。

日常升级与备份见[备份与升级](./backup-and-upgrade.md)，公网隔离与 HTTPS 见[远程访问与 HTTPS](./remote-access.md)，远端图片存储见[对象存储配置](./object-storage.md)。

## 部署方式选择 {#choose-deployment-mode}

| 场景 | 推荐方式 | 数据库 | 说明 |
| --- | --- | --- | --- |
| 个人电脑单机使用 | [桌面版](#desktop-app) | SQLite | 支持 macOS（Apple Silicon）与 Windows（x64），无需 Docker |
| 轻量自托管 | `deploy/` | SQLite | 配置最少，适合个人本机或私网容器 |
| 长期运行、正式自托管 | `deploy/production/` | PostgreSQL | 更适合并发读写、在线备份与长期运维 |
| 本地源码开发 | 源码启动 | SQLite 或 PostgreSQL | 见[贡献指南](../dev/contributing.md) |

ArcReel 当前仅支持单一可信操作员的本机部署或受保护的私有远程部署，不提供租户隔离、角色权限或按用户划分的项目授权。改用 PostgreSQL 不会增加多用户隔离能力，请勿向互不信任的用户共享同一实例。

官方镜像以单个应用进程运行。生成队列调度、项目写锁与 Agent 会话都在进程内协调，不支持开启 `uvicorn --workers` 多工作进程。批量提交与大项目刷新可能持续较长时间，配置反向代理时请预留充足的读写超时。

## 桌面版 {#desktop-app}

首次安装步骤见[入门教程](../guide/getting-started.md#install-desktop)。桌面版在本机回环地址启动后端服务，固定使用数据目录下的 `arcreel.db`，无需登录且不读取 `.env`。

| 平台 | 安装包 | 签名状态 | 默认数据目录 |
| --- | --- | --- | --- |
| macOS（Apple Silicon `arm64`） | `ArcReel-<版本>-arm64.dmg` | 已签名并公证 | `~/Library/Application Support/ArcReel/data` |
| Windows（x64） | `ArcReel-<版本>-x64-setup.exe` | 未签名，首次运行可能触发 SmartScreen 警告 | `%LOCALAPPDATA%\ArcReel\data` |

- **数据目录**：布局与[持久化目录](#data-directory-layout)相同。打开「设置 → 存储与回收站 → 本地数据目录」可查看或更换目录。更换目录不会自动搬迁旧项目，请先等运行中任务结束并取消排队任务，退出桌面版后手动复制目录，再切换到新位置。请勿使用 OneDrive 等网盘同步目录。
- **启动恢复**：若应用无法读写数据目录，可按启动页提示选择其他目录或恢复默认目录，原目录中的文件不会移动。设置了 `ARCREEL_DATA_DIR` 时，请修复该目录权限，或修改、移除该变量后再启动。若核心文件缺失或内置 Python 反复退出，请先退出应用并备份数据目录，再从 GitHub Release 重新安装对应平台安装包。
- **备份与更新**：退出桌面版后复制整个数据目录即可备份。应用会自动下载新版本，就绪后在「设置 → 关于」点击「重启并更新」。更新前建议先备份数据目录。
- **连接远程实例**：在「设置 → 通用 → 工作区连接」填写「远程实例地址」，点击「测试连接」后点「连接并切换」。数据仍留在远程实例上，点击窗口左上角工作区按钮或按 `Ctrl+Shift+L`（macOS 为 `⌘+Shift+L`）可「切回本机」。远程实例必须先配置 [HTTPS、VPN 或安全隧道](./remote-access.md)。

### 从 Docker 或源码部署迁移到桌面版 {#migrate-to-desktop}

| 现有部署 | 推荐做法 |
| --- | --- |
| 默认 SQLite 部署，迁移整台实例 | 复制数据根（按下方步骤操作） |
| PostgreSQL 部署，或只迁移部分项目 | 在原实例的「项目设置 → 文件与备份」点「导出备份」（需保留历史版本时选「全部数据」），再在桌面版新建项目时选「从备份导入」 |
| 实例继续留在服务器 | 在桌面版「工作区连接」直接连接远程实例，无需搬迁数据 |

复制数据根仅适用于 `arcreel.db` 直接位于数据根顶层的部署。若原部署通过 `DATABASE_URL` 指向其他路径或自定义文件名，请改用项目备份导入。

1. 先在原部署升级到与目标桌面版相同或更低的 1.x 版本并启动一次，确认项目升级报告与旧会话历史无误。
2. 等待运行中任务结束并取消排队任务，然后停止原服务（Docker 在 Compose 目录执行 `docker compose stop arcreel`）。
3. 打包原数据根（默认 Docker 部署为 `deploy/projects`，源码部署为 `projects` 或 `ARCREEL_DATA_DIR`）。排除系统相关的托管 CLI 目录，目标是 Windows 时一并排除旧符号链接目录：

   ```bash
   data_dir="/path/to/your/data-root"
   (umask 077 && tar -C "$data_dir" \
     --exclude "./runtime/cli-bin" \
     --exclude "./runtime/managed-cli" \
     -czf arcreel-data.tar.gz .)
   ```

   目标是 Windows 时追加 `--exclude "*/.claude/skills"`。Linux 遇到 `Permission denied` 时用 `sudo` 重跑。
4. 若本机已用过桌面版，先在「本地数据目录」确认原路径，退出桌面版并将其改名留存。将归档解压到空的目标数据目录（若原先使用自定义路径请解压回该路径，或在下一步通过「更改目录」指向解压目录；默认路径为 macOS `~/Library/Application Support/ArcReel/data`、Windows `%LOCALAPPDATA%\ArcReel\data`），确认 `arcreel.db` 直接位于该目录顶层。
5. 启动桌面版，在「本地数据目录」核对或切换到解压路径，打开项目检查素材与版本历史。确认无误后删除各处临时归档，因为其中包含供应商密钥。

如果源码部署与桌面版在同一台电脑上，也可停止源码服务后直接在桌面版「本地数据目录」点「更改目录」指向原数据根，但不要同时运行两个进程。

迁移后的注意事项：

- **订阅登录与旧会话**：在「设置 → Agent → 我的 Agent」重新登录 OAuth 账号，不要把容器的 `claude_data/`、`codex_data/`、`gemini_data/` 或 `pi_data/` 覆盖到本机主目录。旧会话对话记录可回看，继续创作时新建会话。
- **Agent CLI 与路径**：Pi 随桌面版提供，并可在 macOS、Linux 与 Windows 的「设置 → Agent → Harness」中自动更新。其他 CLI 在 Windows 上需自行安装，并清除原部署留下的容器内路径或自定义 `state_dir`。
- **环境变量与对象存储**：桌面版不读取 `.env`，若原部署设置了 `ARCREEL_SECRET_ENCRYPTION_KEY`，需重新填写第三方 MCP 密钥。若启用了[对象存储](./object-storage.md)，桌面版会沿用同一个桶，核对期间不要彻底删除项目或回收素材。

## Docker 部署 {#docker-deployment}

以下命令默认在仓库的对应 Compose 目录执行。首次部署请先克隆仓库：`git clone https://github.com/ArcReel/ArcReel.git`。

### 默认部署（SQLite） {#sqlite-deployment}

```bash
cd ArcReel/deploy
cp .env.example .env
```

用 `openssl rand -hex 32` 生成固定密钥，编辑 `.env` 填入强密码和 `AUTH_TOKEN_SECRET`，然后启动并验证：

```bash
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

### 生产部署（PostgreSQL） {#postgresql-deployment}

```bash
cd ArcReel/deploy/production
cp .env.example .env
```

除认证参数外，用 `openssl rand -hex 16` 生成仅含十六进制字符的 `POSTGRES_PASSWORD` 填入 `.env`。不要在密码中直接使用 `@`、`:`、`/`、`?`、`#`、`%` 等 URL 保留字符，以免 `DATABASE_URL` 解析失败；如必须包含特殊字符，请在 `.env` 中另设已百分号编码的 `POSTGRES_PASSWORD_URLENCODED`，并将 `deploy/production/docker-compose.yml` 中 `DATABASE_URL` 的密码段改为 `${POSTGRES_PASSWORD_URLENCODED}`。

启动并验证：

```bash
docker compose up -d
docker compose ps
curl -f http://127.0.0.1:1241/health
```

ArcReel 启动时会自动运行 Alembic 升级数据库结构。如需在启动服务前手动执行迁移，必须在带生产 Compose 环境的容器内运行，切勿在宿主机直接执行裸 `alembic upgrade head`，否则可能误连默认 SQLite 数据库：

```bash
docker compose run --rm arcreel alembic upgrade head
```

离线 SQL 导出模式（`alembic upgrade --sql`）不受支持。

### 持久化目录与文件权限 {#data-directory-layout}

Compose 默认挂载 `.env`、数据根 `./projects`（容器内 `/app/projects`）以及四个 Harness 状态目录（`claude_data/`、`codex_data/`、`gemini_data/`、`pi_data/`，兼容旧版 `/root/.<name>` 挂载）。生产部署额外挂载 `./pgdata` 保存 PostgreSQL 集群数据，切勿向 `pgdata/` 放入 SQLite 文件或项目文件。

数据根（`ARCREEL_DATA_DIR`）布局如下：

```text
projects/                         数据根（容器内 /app/projects）
├── projects/<项目名>/            项目目录（含 project.json 与 versions/history.sqlite3）
├── deleted_projects/             已删除项目（默认保留 30 天）
├── global_assets/                全局资产库
├── global_materials/             全局素材本地文件与图片工作副本
├── global_skills/                全局技能
├── users/<user_id>/memory-facts.json  Agent 全局记忆
├── arcreel.db                    默认 SQLite 数据库（仅 SQLite 模式，含 -wal / -shm）
├── logs/                         应用文件日志
├── vertex_keys/                  Vertex AI 凭据文件
├── trial_runs/                   端点「试生成」产物
├── external_image_relay/         实例公网单文件回源冻结图片
└── runtime/                      运行时状态（锁文件、迁移标记、托管 CLI 与缩略图缓存）
```

官方镜像启动入口 `scripts/docker-entrypoint.sh` 在降权前会检查容器内数据根的宿主机属主：若你设置了 `PUID` 和 `PGID`，容器会按指定 UID/GID 运行 `arcreel` 用户；未设置时，若挂载目录属主为非 root 用户，入口会自动对齐到该目录的 UID/GID，否则回退到内置 `arcreel`（UID/GID `1000`）。

### 镜像拉取失败时的替代方案 {#image-pull-alternatives}

默认 Compose 从 Docker Hub 拉取 `arcreel/arcreel:latest`。若拉取超时或镜像加速站提示不在白名单，可按下列方式处理：

- **改用 GitHub 容器镜像仓库**：将 `docker-compose.yml` 中的镜像改为 `ghcr.io/arcreel/arcreel:latest`（或具体版本标签），执行 `docker compose pull arcreel && docker compose up -d`。注意生产部署的 `postgres:18-alpine` 仍来自 Docker Hub。
- **为 Docker 守护进程配置代理**：终端的 `HTTP_PROXY` 不会影响守护进程拉取镜像。Docker Desktop 在 Settings → Resources → Proxies 中配置；Linux Docker Engine 23.0+ 在 `/etc/docker/daemon.json` 添加 `proxies` 字段后执行 `sudo systemctl restart docker`。
- **从发布标签本地构建**：切换到目标版本标签（如 `git fetch --tags && git checkout vX.Y.Z`），在 `deploy/docker-compose.yml` 中注释 `image` 并启用 `build: ../`（生产目录为 `build: ../../`），运行 `docker compose up -d --build`。构建步骤需要代理时，用 `docker compose build --build-arg HTTP_PROXY=... --build-arg HTTPS_PROXY=...` 传入可从构建容器访问的代理地址。

## 反向代理与 HTTPS {#reverse-proxy-and-https}

ArcReel 不支持直接通过明文 HTTP 暴露 `1241` 端口到公网。默认 Compose 会把 `1241` 发布到宿主机所有网卡，远程访问前必须启用登录认证，将端口绑定收紧为 `127.0.0.1:1241:1241`（或取消宿主机端口发布），并在前端通过关闭 SSE 缓冲的 HTTPS 反向代理、VPN 或安全隧道转发流量。

完整的 Nginx、Caddy、Tailscale 与认证校验步骤见[远程访问与 HTTPS](./remote-access.md)。

## 项目结构迁移 {#project-schema-migrations}

ArcReel 1.x 使用项目结构 `v23`，直接兼容从 `v0.40.0`（项目结构 `v22`）自动升级。服务启动、导入项目 ZIP 或从「设置 → 存储与回收站 → 回收站」恢复「已删除项目」时，都会执行同一套升级检查：

- **零破坏拒绝不兼容版本**：低于 `v22`、高于当前版本或版本号无效的项目目录和 ZIP，会在写入磁盘任何文件之前直接拒绝，原目录与压缩包保持不变。旧实例升级路径见[从 0.x 升级](./upgrade-from-0.x.md#compatibility-baseline)。
- **版本历史隔离**：每个项目在自身目录内维护独立的 SQLite 版本库 `versions/history.sqlite3`（WAL 模式），与实例级 SQLite 或 PostgreSQL 互不共享。项目 ZIP 导出时转换为逻辑 `versions/versions.json`，不打包活动数据库文件。
- **自动备份与升级报告**：改写项目文件前，系统会在原文件旁留下 `.bak.v<起点版本>-<时间戳>`，冲突保留副本以 `.kept.v<起点版本>-<编号>` 命名。迁移完成后在项目顶栏点击「升级报告」查看详情，确认后仍可在项目目录查看 `.migration_report.json`。
- **失败重试**：迁移失败时保留原项目目录与备份，切勿手改 `project.json` 中的 `schema_version`。按日志修复磁盘空间或权限问题后重启服务即可自动重试；整站回退请恢复[升级前完整备份](./backup-and-upgrade.md)。

## 环境变量 {#env-vars}

修改 `.env` 后必须执行 `docker compose up -d` 重建容器才会生效，`docker compose restart` 不会重新载入 `.env`。

### 默认 Compose `.env`（`deploy/.env.example`） {#env-default-compose}

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTH_USERNAME` | `admin` | 登录用户名 |
| `AUTH_PASSWORD` | 空 | 登录密码。留空时首次启动自动生成并回写 `.env`，正式部署建议显式设置强密码 |
| `AUTH_TOKEN_SECRET` | 空 | JWT 签名密钥。留空时自动生成并保存到 `runtime/auth-token-secret`，修改该值会使现有登录失效 |
| `LOG_LEVEL` | `INFO` | 日志级别，可选 `DEBUG`、`INFO`、`WARNING`、`ERROR` |

### 生产 Compose `.env` 额外项（`deploy/production/.env.example`） {#env-production-compose}

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | 无（必填） | PostgreSQL 数据库密码，建议仅用十六进制字符 |

### 运行时覆盖项（不包含在 `.env.example` 中） {#env-runtime-overrides}

以下变量可按需添加到 `.env` 或 Compose 的 `environment` 中：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTH_ENABLED` | `true` | 设为 `false` 会关闭登录与令牌检查，仅限受独立网络边界隔离的本机环境 |
| `DATABASE_URL` | 数据根下 `arcreel.db` | 数据库连接串，生产 Compose 会自动拼接为 PostgreSQL 地址 |
| `ARCREEL_DATA_DIR` | `/app/projects`（源码为 `projects`） | 数据根路径 |
| `PUID` / `PGID` | 自动对齐挂载目录或 `1000` | 指定容器内 `arcreel` 进程运行所用的 UID 和 GID |
| `TZ` | `Asia/Shanghai` | 容器时区 |
| `CORS_ORIGINS` | `*` | 收紧为白名单时，须同时包含浏览器型 MCP 客户端的 Origin |
| `ARCREEL_LOG_FILE_DISABLED` | `false` | 设为 `true` 后仅输出到 stdout，不再写入 `logs/`。旧变量 `ARCREEL_LOG_DIR` 已失效 |
| `ARCREEL_OFFICIAL_SERVICE_URL` | 内置官方地址 | 市场统计与分享所用官方服务地址，设为空则关闭官方服务请求 |
| `DO_NOT_TRACK` | 未设置 | 设为 `1` 关闭遥测上报，优先级高于 `ARCREEL_TELEMETRY_ENABLED` |
| `ARCREEL_TELEMETRY_ENABLED` | `true` | 是否发送匿名使用统计与脱敏失败诊断 |
| `ARCREEL_SECRET_ENCRYPTION_KEY` | 数据根下 `runtime/secret-store.key` | 覆盖服务端密钥库主密钥，用于加密第三方 MCP 凭据 |

**密钥与 MCP 约束**：

- 模型供应商密钥必须在 WebUI「设置 → 供应商与模型」管理，不得写入 `.env` 或进程环境变量。若进程环境中存在 `ANTHROPIC_API_KEY`、`OPENAI_API_KEY`、`GEMINI_API_KEY`、`ARK_API_KEY`、`GOOGLE_APPLICATION_CREDENTIALS` 等任一供应商密钥变量，服务会拒绝启动。
- 远程 MCP 端点 `/mcp` 始终要求使用以 `arc-` 开头的「访问令牌」，即使设置 `AUTH_ENABLED=false` 也不允许匿名访问。配置方法见[远程 MCP 接入](../guide/agent-engines.md#mcp)。

## 健康检查与故障排查 {#health-and-troubleshooting}

`/health` 无需认证，官方镜像响应中包含 `commit` 字段，可用于核对当前运行的构建提交：

```bash
curl -f http://127.0.0.1:1241/health
docker compose logs --tail=200 arcreel
```

排查常见问题：

- **容器无法启动**：查看 `docker compose logs arcreel`，确认 `.env` 存在、端口 `1241` 未被占用、数据目录可写，以及生产模式已设置 `POSTGRES_PASSWORD`。
- **无法登录或密码未生效**：确认修改 `.env` 后执行的是 `docker compose up -d`，默认登录排查见[常见问题](../guide/faq.md#default-login)。
- **磁盘增长较快**：在 Compose 目录运行 `du -sh projects/*` 检查占用，优先通过归档项目、清理回收站或启用[对象存储](./object-storage.md)控制本地媒体体积，切勿直接删除项目仍在引用的文件。
- **需要诊断信息**：在「设置 → 关于 → 诊断包」下载诊断包。向公开 Issue 粘贴日志前，务必先清除 API Key、Token、内网地址与个人路径。
