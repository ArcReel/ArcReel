---
id: upgrade-1.0
title: 1.0.0 升级迁移指南
sidebar_label: 升级到 1.0.0
sidebar_position: 10
---

# 1.0.0 升级迁移指南 {#upgrade-1-0}

从 **`v0.40.0`** 升级时，ArcReel 会将项目结构从 `v22` 直接升级到 `v23`。**未确认的脚本规划草稿会被丢弃。** 如需保留草稿中的内容，请先在旧版中另存所需文字，并[备份数据根和数据库](../ops/deployment.md#backup-and-restore)。升级前请先了解[项目内容的变化](#project-upgrade)。

## 1. 兼容基线与升级前准备 {#before-upgrade}

### 1.1 最低兼容基线：`v0.40.0`（项目结构 `v22` 与数据库基线 `e9a1c3f4d812`） {#compatibility-baseline}

ArcReel 1.0.0 直接兼容从 **`v0.40.0`（项目结构 `v22`，数据库 Alembic 基线 `e9a1c3f4d812` 及之后已知版本）** 升级。更早版本（项目 `schema_version < 22` / 缺少 `schema_version`，或数据库停留在 `v0.40.0` 之前 / 未纳入 Alembic 管理的旧库）不再在 1.0.0 中原地自动迁移：

- **不兼容版本零破坏拒绝**：数据库停留在 `v0.40.0` 之前或未纳入 Alembic 管理时，启动预检会在任何写库操作前直接拒绝，保持原数据库文件完全不被改动；对于数据库已满足 `v0.40.0` 基线但包含 `< v22` 存量项目或导入 `< v22` ZIP 的场景，扫描与导入入口会在修改该项目的任何文件之前拒绝，保持原项目目录与 ZIP 归档完全不被改动（注：数据库满足基线时启动会照常先完成数据库升级，仅对不兼容项目单独阻断并提示先经 `v0.40.0` 升级）。
- **当前运行版本低于 `v0.40.0` 的在线实例**：请先升级并启动一次 ArcReel `v0.40.0`，确认数据库已升级至 `v0.40.0`（`e9a1c3f4d812`）且所有项目均已自动迁移至 `schema_version = 22`、工作台可正常打开后，再升级到 1.0.0。

### 1.2 离线旧项目 ZIP 归档（`< v22`）升级步骤 {#offline-zip-upgrade}

如果你手头有在 `v0.40.0` 之前导出的离线项目 `.zip` 归档，不要直接修改包内 `project.json` 的版本号；请使用**隔离的临时 `v0.40.0` 实例**完成一次中转导出，避免污染现有 1.0.0 数据目录与数据库：

1. **准备独立临时目录、数据库与端口**：为临时 `v0.40.0` 实例创建空数据目录（或独立 Docker 数据卷），绑定与当前 1.0.0 不同的本机回环端口（例如 `18000`），并显式指定临时登录密码（账号 `admin`）：
   - **Docker 方式**：
     ```bash
     mkdir -p /tmp/arcreel-v040-upgrade
     docker run --rm --name arcreel-v040-upgrade \
       -p 127.0.0.1:18000:1241 \
       -e AUTH_USERNAME=admin \
       -e AUTH_PASSWORD=upgrade-temp-pass \
       -v /tmp/arcreel-v040-upgrade:/app/projects \
       arcreel/arcreel:0.40.0
     ```
   - **源码方式**：将仓库 `v0.40.0` 标签检出至独立临时目录，先安装依赖并构建前端产物（`frontend/dist`），再用干净环境变量启动（隔离数据根与 SQLite 数据库，避免父 shell 中的 `DATABASE_URL`、`AUTH_USERNAME` 或供应商密钥环境变量影响临时实例）：
     ```bash
     mkdir -p /tmp/arcreel-v040-upgrade
     uv sync --frozen && pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend build
     env -i PATH="$PATH" HOME="$HOME" \
       PYTHON_DOTENV_DISABLED=1 \
       ARCREEL_DATA_DIR=/tmp/arcreel-v040-upgrade \
       DATABASE_URL=sqlite+aiosqlite:////tmp/arcreel-v040-upgrade/arcreel.db \
       AUTH_USERNAME=admin \
       AUTH_PASSWORD=upgrade-temp-pass \
       uv run uvicorn server.app:app --host 127.0.0.1 --port 18000
     ```
2. **在临时 `v0.40.0` 实例中导入旧 ZIP**：打开 `http://127.0.0.1:18000` 并使用 `admin` / `upgrade-temp-pass` 登录，通过「导入项目」上传旧版 `.zip` 归档，等待 `v0.40.0` 自动完成向 `schema_version = 22` 的迁移，并核对分集、素材与历史版本完整无误。
3. **重新导出 `v22` ZIP 归档**：在临时 `v0.40.0` 实例中点击项目导出，建议选择「完整归档」（`full`，保留历史版本；若只需当前生效文件可选 `current`），将新生成的 `.zip` 保存到本地。
4. **导入 1.0.0 并清理临时实例**：停止临时 `v0.40.0` 容器或进程，将新导出的 `v22` `.zip` 归档导入 ArcReel 1.0.0；确认项目在 1.0.0 中正常打开后，再删除 `/tmp/arcreel-v040-upgrade`。

### 1.3 升级前检查清单 {#pre-upgrade-checklist}

1. 完整备份数据根（`projects/`）与数据库（SQLite 的 `arcreel.db` 或 PostgreSQL 转储），详见[备份与恢复](../ops/deployment.md#backup-and-restore)。
2. 确认当前实例已运行过 `v0.40.0`，数据库处于 `v0.40.0`（`e9a1c3f4d812`）或更新的已知版本，且所有存量项目处于项目结构 `v22`（无待迁移失败记录）。
3. 若旧部署曾通过 `CLAUDE_CONFIG_DIR` 将 Claude 会话配置指向自定义目录，升级迁移前请继续保留该环境变量并挂载对应宿主机目录，确保迁移回填程序能定位本地 JSONL 会话文件。
4. 若使用 Docker 部署，对照最新版 `deploy/docker-compose.yml` 补充多引擎状态卷挂载（`claude_data`、`codex_data`、`gemini_data`、`pi_data`），并移除旧版 `seccomp:unconfined`、`apparmor:unconfined` 与 `NET_ADMIN` 配置。

### 1.4 项目内容与升级报告 {#project-upgrade}

启动服务、导入 ZIP 备份和恢复已删除的项目时，ArcReel 按同一套规则升级项目。

- 保留**正式脚本**，包括手动修改的内容。旧规划不会覆盖正式脚本。只有规划草稿的分集仍保留本集原文，不会自动生成脚本。
- 升级优先保留各集现有原文，缺失时只按能核实的旧切片补建。文件归属不明或内容有分歧时，请在升级报告中查看原件副本的位置。无法还原的集也会列在报告里。
- 若整本原文在切分后换过版本，系统会使用能核实切分位置的旧快照续切，另存换版后的文件。与集原文重名的整本文件会改名，切分顺序不变。若报告提示无法核实切分位置，请先[核对余段](#recover-split)。
- 广告项目的非空简报成为唯一一集的原文。若与已有集原文不同，升级报告会列出旧原文副本的位置。没有简报时，系统不会从口播反推简报。商品原图和正式脚本继续保留。
- 升级会移除项目的宫格开关，保留已有的联合图和分镜图。原来开启了宫格的项目会在升级报告的「已调整」中列出这项变化。以后在「分镜」批量出图时按需选择「宫格联合图」。
- 保留**镜号**和已经分配过的最大号码。参考生视频的镜头沿用原编号，例如 `E1U4`。剪辑时间线、媒体和版本历史一并保留。每条剪辑时间线的历史修订单独存储，修订号保持不变。迁入的修订永久保留，旧片段的剪辑理由仍可查看。换机时请选择包含历史版本的完整归档。
- 旧片段已记录入出点时，升级会保留这段区间。整段使用的素材只有在能确认原视频时才会补上入出点。若原占时无法确认，升级会保留原记录，在报告中列出时间线、修订号和片段。使用这些片段前，请核对原片并重新设置入出点。
- 升级会按旧版的排版将图片和视频提示词转换为**纯文本**。请在提示词中编辑画面和动作，在台词列表中编辑角色发言。预览和生成时，系统会自动加入台词。旁白解说直接朗读原文，广告口播使用口播文案。参考生视频仍从单元正文读取发声和引用。若旧提示词中的台词与已编辑的列表冲突，系统保留列表，并在升级报告中列出原件副本的位置。

升级报告的「已调整」会列出丢弃的未确认草稿。导入 ZIP 时，请先核对报告。确认导入后，可在导入的项目目录下按报告中的相对路径查找原件副本。取消导入不会改动原 ZIP。若升级中断，请保留项目目录，按[项目结构迁移](../ops/deployment.md#project-schema-migrations)排查并重启服务。只有全部转换完成后，项目版本才会变为 `v23`。

#### 无法核实整本原文的切分位置 {#recover-split}

假设先切 A，再切 B。先暂停续切，对照已切出的各集原文和报告列出的原件副本或升级前备份，确认 A 还有哪些内容未切分。**不要把余段作为新文件追加**，否则系统会先切 B。

- **A 仍在，且「整本续切」已显示 B 或已切到末尾。** A 只供参考。在「脚本 → 整本续切」选择「新建空白集」，从分集列表打开新集，在「本集原文」粘贴一集的余段，核对原文类型并保存。按顺序逐集保存完 A 的余段，再回到「整本续切」处理 B。
- **升级时 A 已缺失，且提示无法读取原文。** 请管理员查看项目目录下 `project.json` 的 `split_position`。仅当余段非空、`offset` 为 `0`、`source_file` 指向缺失的 `.txt` 文件（例如 `source/a.txt`），且 `source/raw/` 中没有同名文件时，才按以下步骤恢复。

  1. 只把核对过的 A 余段保存为同名 UTF-8 文件（本例为 `a.txt`）。从位置 0 开始切分，导入整份备份会重切已有内容。
  2. 在「整本续切 → 导入整本原文」选好原文类型，点击「选择文件」上传该文件。不要粘贴文本或改名。
  3. 刷新后确认显示的是 `source/a.txt · 0` 和预期余段。点选本集终点，选择「切到这里，新增一集」。切完 A 后，再核对并切分 B。

若缺失的文件已切完，请勿上传空文件。若不满足恢复条件、无法确认余段或刷新后内容不符，请停止续切。保留当前项目，请管理员用完整备份另行恢复项目，核对分集和原文后再继续。不要修改 `project.json`。

## 2. 数据库与配置自动迁移 {#database-migration}

启动 1.0.0 后，Alembic 会自动执行一次性升级迁移，不保留旧版 Claude Agent SDK 与独立 Agent API 密钥表双栈：

- **保留的配置与记忆**：内置与自定义供应商凭证、对象存储与素材库配置、模型目录、既有项目记忆（`.arcreel/memory/`）与用户记忆（`users/<user_id>/memory/`）。
- **统一供应商收敛与 `ArcReel API` 退场**：原 Agent 侧的 API 密钥配置（含旧版 `agent_anthropic_credentials` 与 `1.0.0-rc` 阶段的 `api_key` 智能体接入）会自动迁入对应的内置供应商通道或自定义供应商（与已有生效凭证存在密钥、地址或计费模式冲突时，自动物化为独立自定义供应商，不覆盖既有生效凭证）；已退场的 `ArcReel API` 预设会干净退化为普通自定义供应商，完整保留原显示名、地址、密钥、模型、倍率与计费模式。
- **全站双平面计费与历史账单可读**：方舟 Agent Plan 等套餐通道的已有内置凭证会自动归入 `subscription` 计费平面（新配置的套餐通道默认倍率为 `1.0`；不计入现金参考花费汇总，改为在套餐平面按目录原价以固定倍率 `1` 展示 API 等价参考估算；迁移不会改写旧版本已显式保存的供应商倍率，如旧实例曾将倍率设为 `0` 且后续在该通道改用按量付费凭证，请在「设置 → 供应商」检查并调回倍率；另若旧版 `ark-agent-plan` 的 Agent API 密钥接入曾保存为 `metered` 且倍率为 `0`，迁移会将其物化为自定义供应商并保留原计费模式与倍率，升级后请同样在「设置 → 供应商」按需改为「套餐 / 订阅」并核对倍率；如在供应商控制台开启超额后付费，超额部分仍由供应商另行出账，见[方舟 Agent Plan 计费说明](./providers.md#capability-matrix)）；迁移在移除旧 API 密钥连接行前会为历史 `agent-<id>` 账单回填非敏感显示名，并将历史裸 `anthropic` 会话调用重标为 `legacy-anthropic` 以区分新内置 `anthropic` 供应商。
- **直连保留与非默认用户隔离**：既有官方订阅 OAuth 登录与自定义本地 ACP 连接及其 `billing_mode` 均保留在「设置 → ArcReel Agent」；若多用户历史库中存在非默认用户的旧 `api_key` 连接，迁移会跳过跨用户合并并记录告警，随后随 `api_key` 模式退场删除对应旧行（历史账单显示名仍会回填保留，关联会话保持阻断防串用）。请在升级前先行备份数据库与相关密钥，升级后由受影响用户在「设置 → 供应商」重新配置。
- **LLM Wiki 记忆检索索引自动建立**：已有项目记忆与用户记忆文件保持原位置不变，首次访问或同步时自动刷新 `agent_memory_search_docs` 检索索引（兼容 SQLite 与 PostgreSQL）。
- **数据库类型统一与回退说明**：1.0.0 移除了数据库中的短 `VARCHAR(N)` 长度上限，并将 JSON 与时间戳列统一为原生 `JSON` 与 UTC `TIMESTAMP WITH TIME ZONE`。升级后若已写入超出旧版 `VARCHAR(N)` 长度的数据，需要回退至 `v0.40.0` 时应直接恢复升级前的数据库备份，不要执行 `alembic downgrade`。

## 3. 旧版会话的 `legacy_sdk` 只读归档 {#legacy-sdk-archive}

1.0.0 移除了原 Claude SDK JSONL transcript 数据库镜像，不再支持在旧版 SDK 会话上继续发送新消息：

- 在清理旧 transcript 镜像表前，迁移程序会逐会话完成并校验 `agent_session_event_log` 回填（涵盖数据库模式与本地文件模式历史、子时间线、标题与分支指针）。回填仅扫描当前 `CLAUDE_CONFIG_DIR` 与默认配置路径；若旧部署使用过自定义 `CLAUDE_CONFIG_DIR` 而未继续提供，找不到仅存于旧目录的 JSONL 时可能将会话标为空，导致工作台无法显示其历史。
- 若某个会话回填校验失败，迁移程序会保留其源记录并标记待检查，绝不静默清空历史对话。
- 回填校验通过的历史旧版会话在工作台以 `legacy_sdk` 只读归档形态完整展示，可随时回看历史对话与工具结果；如需继续创作，请新建会话并选择任意统一供应商文本模型或智能体直连。

## 4. 项目技能与自定义 `.claude/skills/` 迁移 {#custom-skills-migration}

1.0.0 将项目内置技能与创作指令的单一真相源迁至引擎无关的 `.agents/skills/` 与 `AGENTS.md`，并为 Claude Code 自动建立单技能相对软链（POSIX）/ NTFS 目录联接（Windows）及 `CLAUDE.md`（`@AGENTS.md`）桥接。

升级打开存量老项目时：

- **未修改的内置 `.claude/` 文件**会按旧基线自动清理并切换至 `.agents/skills/` + `AGENTS.md`。
- **你手工新增或定制在 `.claude/skills/<name>` 的自定义技能**会被完整保留，不会被自动删除或覆盖。

如果你希望自己编写或手工修改过的技能同时被 **Codex、Pi、Antigravity 与其他 ACP 引擎**读取，请手动将其迁移到 `.agents/skills/<name>`。**注意同名冲突**：如果你修改的是某个内置技能，升级后 `.agents/skills/<name>` 目录可能已经存在；此时直接执行 `cp -R .claude/skills/<name> .agents/skills/<name>` 会把旧目录嵌套到 `.agents/skills/<name>/<name>`，删除旧目录后生效的仍是未定制的内置 `SKILL.md`。请先检查目标目录是否存在，合并或替换顶层内容后再删除旧目录：

```bash
# 在目标项目目录下执行（将 <name> 替换为你的技能目录名）
mkdir -p .agents/skills
# 若 .agents/skills/<name> 尚不存在，直接复制整个目录：
cp -R .claude/skills/<name> .agents/skills/<name>
# 若 .agents/skills/<name> 已存在（例如手工修改过的内置技能），请先对比差异，
# 再将 .claude/skills/<name> 下的文件覆盖复制到 .agents/skills/<name>/（注意末尾斜杠）：
# cp -R .claude/skills/<name>/. .agents/skills/<name>/
```

删除旧目录前，先确认 `.agents/skills/<name>/SKILL.md` 已是你的目标版本（且没有产生 `.agents/skills/<name>/<name>` 嵌套目录）。确认无误后，再移除 `.claude/skills/<name>` 下的旧实体目录，然后**重启 ArcReel 服务**（触发启动时的 `sync_all_agent_profiles`），并检查 `.claude/skills/<name>` 已自动重建为指向 `.agents/skills/<name>` 的单技能投影链接，从而只维护一份技能源码。
