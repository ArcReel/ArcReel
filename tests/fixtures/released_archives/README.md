# 旧发行版黄金样本与导出包

本目录固化来自真实历史发行标签的脱敏升级样本，全部测试离线运行、直接读取已提交样本，禁止手工伪造数据库或项目 JSON。

## `v0.40.0/`（1.0.0 兼容基线黄金样本）

`v0.40.0/` 目录下的 4 个样本均在独立临时目录中由 ArcReel `v0.40.0` 标签（提交 `199a2831a976dd4f3d98f0ecb459f532adbfb6ae`，Alembic head `e9a1c3f4d812`，项目 schema `22`）的真实运行时代码与依赖环境生成，不含任何真实密钥、邮箱或本机路径；媒体文件采用极小合法占位字节（1×1 PNG、最小 PCM WAV、最小 ISO BMFF MP4）。

### 样本清单与摘要

| 文件 | 大小 | SHA-256 | 覆盖入口与用途 |
| --- | --- | --- | --- |
| `v0.40.0/arcreel.db` | 164,864 B | `15f5b51a5601f915b9219124e323b825d1df3e50bb6989b8bd9d71d9d676cb43` | 真实 `v0.40.0` SQLite 数据库（Alembic `e9a1c3f4d812`），验证 CLI 与 `init_db()` 双入口升级通过 1.0.0 后 6 步数据迁移 |
| `v0.40.0/project-dir-v22.zip` | 15,867 B | `9450b3eb0570fdff6a05b8db5faa292f59c5bf6b9d7e197560851486e5372238` | 完整 `v0.40.0`（schema 22）项目目录树快照（无归档信封），验证启动加载与原地迁移幂等 |
| `v0.40.0/export-full-v22.zip` | 13,994 B | `10c5d04eb8d32a60af7ed8f4237c85d089d54637238750c21c3a98feb12bd564` | `v0.40.0` `ProjectArchiveService.export_project("golden-v040", scope="full")` 标准导出包（`format_version=2`，`schema_version=22`），验证 ZIP 导入入口 |
| `v0.40.0/project-trash-v22.zip` | 24,030 B | `fa28f4bd9f116069fff41c22cdb7fa0cef2b17025bf1436377314d1762e7a161` | 经 `v0.40.0` `ProjectManager.delete_asset` 与 `delete_episode` 删除角色 `Chen` 及第 2 集后的项目目录快照（含 `.arcreel/trash/` 结构快照），验证回收站恢复入口 |

### 构造内容与校验要点

1. **数据库样本 (`v0.40.0/arcreel.db`)**：
   - 在 `v0.40.0` 源码下通过 `init_db()` 建库至 `e9a1c3f4d812`，写入脱敏业务行并经 `PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE; PRAGMA page_size=1024; VACUUM;` 压实：
     - `provider_credential`：`ark-agent-plan`（id=1，升级后 `billing_mode='subscription'`）、`gemini`（id=2）与 `volcengine`（id=3，升级后 `billing_mode='metered'`）；并写入 `asset_library_account` + `asset_library_binding(credential_type='builtin', credential_id=7)` 验证 `e5f3b9a8c412` 保留 SQLite 自增高水位（新插入 `id >= 8`）。
     - `custom_provider` / `custom_provider_model`：1 条自定义供应商记录，验证 `e5f3b9a8c412` 补齐 `billing_mode='metered'`。
     - `agent_anthropic_credentials` + `system_setting`：保留 id=1（active）、id=2（inactive），创建并删除 id=3，且写入 `agent_default_credential_id='1'`；配合 `api_calls` 中的 `provider='agent-5'` 验证 `a8d3f2c9e104` 与 `d4f2a8c7e301` 完整迁入 `agent_connections`、保留主键、改名默认设置、延续序列高水位（新插入 `id >= 6`）并删除旧表。
     - `agent_sessions` + `DbSessionStore`（`agent_session_entries` / `agent_session_summaries`）+ `agent_session_event_log`：`sdk-v040-backfill`（含主线与 `subagents/agent-sub-1` 子代理转录、事件日志为空，验证标题与事件日志回填）及 `sdk-v040-logged`（已有事件日志，验证既有日志保留），升级后均标为 `engine_kind='legacy_sdk'`、`archived_readonly=True`、`migration_status='migrated_readonly'` 并删除旧镜像表。
     - `batches` / `tasks` / `batch_tasks`：1 条已完成分镜批次与任务，验证 `f9c4e2a1b803` 补齐 `submission_state='submitted'` 及新建 `agent_wakeup_deliveries` 表；同时验证 `c3e5f8a2b194`（`mcp_servers`）与 `c3e8f1a4b902`（`agent_memory_search_docs`）建表与索引。
   - 核验用例：[test_v040_golden_db_upgrade.py](../../integration/lib/db/migrations/test_v040_golden_db_upgrade.py)。单独运行：`uv run python -m pytest tests/integration/lib/db/migrations/test_v040_golden_db_upgrade.py`。
2. **项目样本 (`project-dir-v22.zip`、`export-full-v22.zip`、`project-trash-v22.zip`)**：
   - 在 `v0.40.0` 源码下以 `ProjectManager` 创建旁白项目 `golden-v040`（2 位角色 `Lin`/`Chen`、1 个场景 `Harbor`、2 集已校验脚本及源文），经 `VersionManager` 写入历史版本（含 `audio/E1S1` 的 v1/v2 双版本和 `videos/E1S1` 上传版本），经 `register_current_artifact` 注册 8 条正式产物清单，压实 `versions/history.sqlite3` 后打包目录快照（排除 `.claude/` 与 `*.lock`）；随后调用 `ProjectArchiveService.export_project("golden-v040", scope="full")` 生成 `export-full-v22.zip`；最后调用 `ProjectManager.delete_asset` 删除角色 `Chen`、`delete_episode` 删除第 2 集并打包含 `.arcreel/trash/` 的 `project-trash-v22.zip`。
   - 核验用例：[test_v040_golden_project_fixtures.py](../../integration/server/services/project/test_v040_golden_project_fixtures.py)。单独运行：`uv run python -m pytest tests/integration/server/services/project/test_v040_golden_project_fixtures.py`。
3. **复现方式**：
   - 使用 `git archive 199a2831a | tar -x -C /tmp/arcreel-v0.40.0` 导出干净的 `v0.40.0` 源码树并在其中执行 `uv sync --no-dev`；
   - 在隔离临时目录中设置 `PYTHON_DOTENV_DISABLED=1`、`ARCREEL_SKIP_LEGACY_LOG_MIGRATION=1`、`ARCREEL_DATA_DIR=<tmp>` 与 `DATABASE_URL=sqlite+aiosqlite:///<tmp>/arcreel.db`，按上述步骤调用 `v0.40.0` 的 `init_db()`、`DbSessionStore`、`ProjectManager`、`VersionManager`、`register_current_artifact`、`ProjectArchiveService.export_project`、`delete_asset`、`delete_episode` 即可复现（因导出信封与版本文件名包含时间戳，重新生成时 ZIP 摘要会随之变化）。

## `v0.37.0-tts.zip`

`v0.37.0-tts.zip` 由 ArcReel `v0.37.0` 标签（提交 `afdb2091af79c154f87c3a1683bfb5d2ddd75493`）下的 `ProjectArchiveService.export_project` 生成，用于验证旧项目升级。测试直接读取已提交的 ZIP 文件，可离线运行。

## 生成与核验

1. 检出 `v0.37.0` 标签源码，将 [schema 20 项目快照](../v20-tts-exports.zip)原样解压至空数据根目录下的 `projects/tts/`。输入 ZIP 的 SHA-256 为 `cd935bbd6257daa021b36c1821f7eae2507bd99fce8a1db9381d2e07266a5850`。
2. 在该版本源码下初始化 `ProjectManager(data_root)`，调用 `ProjectArchiveService(manager).export_project("tts", scope="full")` 并保存导出的 ZIP。归档信封记录 `format_version=2` 和 `scope="full"`，包内项目的 `schema_version=20`。信封会写入导出时间，因此重复导出时整包摘要会变化。
3. 导出包内含两条分镜、两段视频和两段旁白配音。比对输入快照与导出包，11 个 PNG、MP4、WAV 文件（含历史版本）的相对路径和字节完全一致：第一段旁白配音的两个历史版本内容不同，当前音频取第 2 版；分镜 PNG 存放可区分字段归属的测试字节。旧版导出器在导出时会规整脚本数据，完整导出包不包含输入快照中的 `renders/` 目录。
4. [升级回归用例](../../integration/server/services/project/test_legacy_media_preservation.py)校验整包 SHA-256 摘要，从原包读取媒体期望字节后直接经归档入口导入，依次验证逐文件字节、旁白配音版本与产物时效，以及二次迁移后的状态稳定。单独运行：`uv run python -m pytest -k test_released_v037_full_archive_upgrades tests/integration/server/services/project/test_legacy_media_preservation.py`。

## 其他旧项目样本

| 样本 | 来源与用途 |
| --- | --- |
| `v15-tts.zip`、`v20-tts-exports.zip` | 提交 `73f1a958d` 纳入的项目目录树快照，均不含归档信封。前者采用 `v0.31.0` 的音频与转场结构及现行字幕计时规则，后者由 `v0.37.0` 渲染生成。 |
| `perf_before/` | 提交 `847b7e18d` 建立的重构前行为基线（按该基线提交溯源）：`legacy-v1.zip` 为 schema 1 项目目录树，`workflow-v2.zip` 为 schema 21 工作流基线，`current.zip` 与 `full.zip` 为 schema 21 导出归档。 |
| `tests/legacy_project_shapes.py` | 用当前代码按指定旧 schema 构造项目样本，支持只运行部分迁移步、调整文件绑定或制造路径冲突。属性测试基于这些构造器、冻结的 schema 1 项目目录树及旧导出包中的脚本派生测试项目，在每个生成样例中独立重建项目目录与项目 SQLite 历史数据库。 |
