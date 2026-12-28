---
id: upgrade-from-0.x
title: 从 0.x 升级
description: 将 ArcReel 0.x 实例或旧版项目 ZIP 归档升级到 1.x，核对兼容基线、升级报告与自定义技能迁移。
sidebar_position: 5
---

# 从 0.x 升级 {#upgrade-from-0-x}

本文档适用于仍运行 ArcReel `0.x` 或持有 `v0.40.0` 之前项目归档的管理员。已运行 1.x 的常规版本更新见[备份与升级](./backup-and-upgrade.md)；想从 Docker 或源码迁移到桌面版，请先完成本页升级再按[迁移到桌面版](./deployment.md#migrate-to-desktop)操作。

升级前请注意：**升级会丢弃未确认的脚本规划草稿，并将结构化提示词转为纯文本**。如需保留未确认的规划或手改稿，请先在旧版生成正式脚本或另存副本。开发版（`:edge`）的中间格式不在兼容范围内。

## 兼容基线 {#compatibility-baseline}

ArcReel 1.x 直接兼容从 **`v0.40.0`**（项目结构 `v22`，Alembic 数据库基线 `e9a1c3f4d812`）原地升级。

- **不兼容版本的拒绝范围**：数据库早于 `v0.40.0` 或未纳入 Alembic 管理时，启动预检会在写入前直接拒绝；ZIP 导入遇到 `< v22`（含缺失 `schema_version`）归档也会在落盘前拒绝。若数据库已在 `v0.40.0` 基线但数据根中混有 `< v22` 项目，启动会先将数据库升至 head（不可 `alembic downgrade`，故务必先备份），再单独拒绝该旧项目并写入迁移失败记录，其余项目与服务继续启动。
- **当前版本低于 `v0.40.0` 的在线实例**：必须分两步升级，先升级并启动一次 `v0.40.0` 完成数据根布局和 `v22` 迁移，再升级到 1.x。
- **离线旧项目 ZIP（`< v22`）**：切勿手改包内 `project.json` 的 `schema_version`，请通过下文的隔离临时 `v0.40.0` 实例中转导出。

## 升级前检查清单 {#pre-upgrade-checklist}

1. 按[备份与升级](./backup-and-upgrade.md)完成全站备份（含数据根、数据库、`.env` 与对象存储对象）；若旧部署独立挂载了 `./logs` 或 `./vertex_keys`，在停写期间一并打包保留以备回退。
2. 若旧部署曾用 `CLAUDE_CONFIG_DIR` 指定自定义 Claude 目录，升级期间继续保留该变量与挂载，以便历史会话正常回填。
3. Docker 部署请对照最新版 `deploy/docker-compose.yml`（或 `deploy/production/docker-compose.yml`）：补充 `claude_data`、`codex_data`、`gemini_data`、`pi_data` 四个 Harness 状态卷，并移除旧版 `seccomp:unconfined`、`apparmor:unconfined` 与 `NET_ADMIN` 配置（1.x 已移除 `bwrap`）。

## 低于 v0.40.0 的两步升级路径 {#two-step-upgrade}

### 在线旧实例经 v0.40.0 过渡 {#online-via-0-40}

旧版将项目、`.arcreel.db`、日志与 Vertex 凭据平铺在多个卷中。`v0.40.0` 会自动把它们整理到统一数据根（项目移入 `projects/`、`.arcreel.db` 更名为 `arcreel.db`、`_global_assets/` 更名为 `global_assets/`、旧日志与凭据并入数据根）。

1. **保留旧卷，先固定启动 `v0.40.0`**：在原 Compose 目录保留原有 `./logs` 与 `./vertex_keys` 挂载，将镜像固定为 `arcreel/arcreel:0.40.0`（不要用 `latest`），执行 `docker compose pull && docker compose up -d`。
2. **确认过渡完成**：检查启动日志确认布局迁移完成，原日志与凭据已出现在 `projects/logs/` 与 `projects/vertex_keys/`，且工作台能正常打开所有项目（项目结构已升至 `v22`）。
3. **切换至新版 Compose 并升至 1.x**：对照新版 Compose 文件移除 `./logs` 与 `./vertex_keys` 挂载、补齐四个 Harness 状态卷，将镜像改为目标 1.x Release 标签，执行 `docker compose pull && docker compose up -d`。确认正常后再删除旧的 `logs/` 与 `vertex_keys/` 目录。

### 离线旧项目 ZIP（`< v22`）中转 {#offline-zip-via-0-40}

使用独立的临时目录和本机回环端口（如 `18000`）拉起隔离的 `v0.40.0` 实例，避免影响现有 1.x 实例：

```bash
mkdir -p /tmp/arcreel-v040-upgrade
docker run --rm --name arcreel-v040-upgrade \
  -p 127.0.0.1:18000:1241 \
  -e AUTH_USERNAME=admin \
  -e AUTH_PASSWORD=upgrade-temp-pass \
  -v /tmp/arcreel-v040-upgrade:/app/projects \
  arcreel/arcreel:0.40.0
```

1. 打开 `http://127.0.0.1:18000` 登录，点击「导入项目」上传旧 ZIP，等待自动迁移到 `v22` 并核对分集与版本历史。
2. 在该项目中打开「项目设置 → 文件与备份」，点击「导出备份」并选择「全部数据」重新导出 `v22` ZIP。
3. 停止临时容器，将新导出的 ZIP 导入 1.x 实例，确认打开无误后删除 `/tmp/arcreel-v040-upgrade`。

## 升级到 1.x 后的核心变更 {#key-changes-in-1-x}

- **项目结构升至 `v23`**：保留正式脚本手改稿、分镜图、已生成镜头与版本历史，但丢弃未确认的脚本规划草稿，将结构化提示词转为纯文本，广告简报转为本集原文，移除项目级宫格开关与章节切分点，并将剪辑历史修订拆分到 `revisions/timeline/`。排队中的旧版文本写稿与规划任务会标记失败，已提交供应商的视频任务仅续查取回结果。
- **供应商配置与计费**：旧版独立 Agent API 密钥配置自动并入「供应商与模型」（冲突时物化为独立自定义供应商，不覆盖现有凭证），退场的 `ArcReel API` 转为普通自定义供应商。方舟 Agent Plan 等套餐通道自动标为「套餐 / 订阅」，详情见[供应商与计费](../guide/providers.md#billing)。
- **旧版会话与记忆**：旧版会话记录在启动时转为工作台中的只读历史归档；继续创作时请新建会话。旧 Markdown 记忆文件会在首次使用时按段落与列表导入一次到 `memory-facts.json`，原文件不再同步。
- **外部 Agent 入口与预装 Pi**：1.x 将外部 Agent 接入统一收归至「设置 → Agent → 外部接入」，用于创建 `arc-` 访问令牌并复制 `/mcp` 客户端配置（见[外部 Agent 连接 `/mcp`](../guide/agent-engines.md#external-mcp)）。若仅使用统一供应商 API 密钥且不依赖 Claude Code 订阅账号，桌面版与官方 Docker 镜像均已预装 Pi，在「设置 → Agent → 我的 Agent」选用 **Pi** 即可，无需另行安装 Claude Code CLI（受限网络与代理说明见[受限网络与代理安装](../guide/agent-engines.md#cli-install-network)）。
- **数据库回退约束**：1.x 移除了部分列的长度限制并统一了原生 JSON 与 UTC 时间戳类型，不支持 `alembic downgrade`。如需回退至 `v0.40.0`，请停服并恢复升级前的完整数据库与数据根备份。
- **Windows 上的 CLI 变更**：自 1.1.0 起，ArcReel 在 Windows 上也支持自动安装和更新 Pi CLI；仅 Claude Code、Codex 与 Antigravity 需按指引另行安装。

## 查看升级报告与恢复切分 {#review-upgrade-report}

- **核对「升级报告」**：启动或恢复项目后，点击项目顶栏的「升级报告」查看调整项、保留副本路径（如 `source/episode_1.txt.kept.v22-1`）和未能带入的文件。点击「知道了，不再提示」关闭提示后，管理员仍可在项目目录查看 `.migration_report.json`。
- **无法核实整本原文切分位置时**：先暂停续切并对照已切分集确认余段，不要把余段直接追加为新文件。若原文件仍在且「原文与分集」已进入下一份文件，请在侧栏「分集」旁新建一集，在「原文」粘贴该集余段保存，逐集补完后再继续切后续文件。若升级时原文件已缺失，请管理员核对 `project.json` 中的 `split_position`，仅当 `offset` 为 `0` 且指向缺失的 `.txt` 文件时，将余段保存为同名 UTF-8 文件，通过「原文与分集 → 导入原文 → 选择文件」上传后再手动切集；否则用完整备份另行恢复项目，切勿手改 `project.json`。

## 迁移自定义技能 {#migrate-custom-skills}

1.x 统一使用项目根目录的 `AGENTS.md` 并将启用技能同步到 `.agents/skills/`（同时为 Claude Code 维护链接与 `CLAUDE.md` 桥接）。如果旧项目的 `.claude/skills/<name>/` 中存有自定义技能：

1. 先把该技能目录复制到项目外备份，核对 `SKILL.md` 后打包为 ZIP。
2. 打开「项目设置 → 技能 → 导入技能」上传 ZIP（需要跨项目复用时导入为全局技能）。
3. 在会话中输入 `/` 确认技能可用，最后将旧实体目录移出 `.claude/skills/` 并重启服务。
