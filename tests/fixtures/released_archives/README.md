# 旧发行版黄金样本与导出包

本目录固化来自真实历史发行标签的脱敏升级样本，全部测试离线运行、直接读取已提交样本，禁止手工伪造数据库或项目 JSON。

## `v0.40.0/`（1.0.0 兼容基线黄金样本）

`v0.40.0/` 目录下的 5 个样本均在独立临时目录中由 ArcReel `v0.40.0` 标签（提交 `199a2831a976dd4f3d98f0ecb459f532adbfb6ae`，Alembic head `e9a1c3f4d812`，项目 schema `22`）的真实运行时代码与依赖环境生成，不含任何真实密钥、邮箱或本机路径；媒体文件均为可由 `ffprobe` 解码的极小合法文件（2×2 PNG、8 kHz PCM WAV、64×64 H.264 MP4）。

### 样本清单与摘要

| 文件 | 大小 | SHA-256 | 覆盖入口与用途 |
| --- | --- | --- | --- |
| `v0.40.0/arcreel.db` | 164,864 B | `5bc3804d9c16f41b7ba6ba1bc3a276363a156afe63999bc38bc10870cc6c8772` | 真实 `v0.40.0` SQLite 数据库（Alembic `e9a1c3f4d812`），验证 `alembic -c alembic.ini upgrade head` CLI 与 `init_db()` 双入口升级通过 1.0.0 后迁移 |
| `v0.40.0/arcreel_postgres.sql` | 79,329 B | `c714b65281ca7c9f4852f1d9eeb24c3802a94c5d0877963b3ea530a8cade3fcc` | 真实 `v0.40.0` PostgreSQL 16 建库并经 `pg_dump --no-owner --no-privileges --inserts` 导出的可加载 SQL 基线（含 `e9a1c3f4d812` 完整 DDL、等价脱敏业务行与 `setval` 序列高水位），在 `postgres-compat` CI 与本地 PG 下验证相同双入口无损升级 |
| `v0.40.0/project-dir-v22.zip` | 74,657 B | `003ebc8d4da8d919d1cf978a4760d616b9d3d90451401e5b4a3c029af9df6e8d` | 完整 `v0.40.0`（schema 22）项目目录树快照（含 `.arcreel_profile_manifest.json` 所列全部 23 个 `.claude/` 与 `CLAUDE.md` 文件，无归档信封），验证 `run_project_migrations()` 启动扫描加载与幂等迁移 |
| `v0.40.0/export-full-v22.zip` | 16,025 B | `53d0b61bdeece108b7ef745234f272845a3d2ea5fddb7487b1b54fd410d0b7bf` | `v0.40.0` `ProjectArchiveService.export_project("golden-v040", scope="full")` 标准导出包（`format_version=2`，`schema_version=22`），验证 ZIP 导入入口与全部历史版本文件字节保留 |
| `v0.40.0/project-trash-v22.zip` | 83,911 B | `23d73e24a466ea296a6db2338bc89b64d2f3a670fd09a47093e81d3f307a7ee1` | 经 `v0.40.0` `ProjectManager.delete_asset` 与 `delete_episode` 删除角色 `Chen` 及第 2 集后的项目目录快照（含 `.arcreel/trash/` 结构快照与完整 `.claude/` profile），验证回收站恢复入口 |

### 构造内容与校验要点

1. **数据库样本（`v0.40.0/arcreel.db` 与 `v0.40.0/arcreel_postgres.sql`）**：
   - 在 `v0.40.0` 源码下通过 `init_db()` 建库至 `e9a1c3f4d812`，写入脱敏业务行（SQLite 经 `PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE; PRAGMA page_size=1024; VACUUM;` 压实；PostgreSQL 经 `pg_dump --no-owner --no-privileges --inserts` 导出并剥离 psql 元命令），并验证经 7 个 `v0.40.0` 后迁移（`f9c4e2a1b803` → `a8d3f2c9e104` → `c3e5f8a2b194` → `c3e8f1a4b902` → `d4f2a8c7e301` → `e5f3b9a8c412` → `f6a4c2d9e523`）升级至当前 head `f6a4c2d9e523` 的无损结果：
     - `provider_credential`：`ark-agent-plan`（id=1，升级后 `billing_mode='subscription'`）、`gemini-aistudio`（id=2）与 `ark`（id=3，升级后 `billing_mode='metered'`）；通过插入并删除 4 条临时凭证将 PostgreSQL 序列推进至 7，并写入 `asset_library_account` + `asset_library_binding(credential_type='builtin', credential_id=7)` 验证 `e5f3b9a8c412` 保留自增高水位（新插入 `id >= 8`）。
     - `custom_provider` / `custom_provider_model` / `provider_config`：原库含 1 条自定义供应商及模型记录，验证 `e5f3b9a8c412` 补齐 `billing_mode='metered'` 且模型行完整保留；随后 `f6a4c2d9e523` 将 2 条 `v0.40.0` 遗留 API-Key Agent 凭证无损并入 `custom_provider`（`discovery_format='anthropic'`、`billing_mode='metered'`，保留各自 `display_name`/`base_url`/`api_key`）、`custom_provider_model`（`endpoint='anthropic-messages'`，保留默认模型绑定）与 `provider_config`（为非 `1.0` 倍率凭证写入 `price_multiplier='0.5'`），并验证 `custom_provider` 序列高水位（新插入 `id >= 4`）。
     - `agent_anthropic_credentials` + `system_setting`：原库保留 id=1（active）、id=2（inactive，`multiplier=0.5`），创建并删除 id=3，写入 `agent_default_credential_id='1'`；配合 `api_calls` 中的 `provider='agent-5'` 验证 `a8d3f2c9e104` 与 `d4f2a8c7e301` 迁入 `agent_connections` 并删除旧表，再经 `f6a4c2d9e523` 将两条 `api_key` 连接统一迁出并瘦身 `agent_connections`（移除 `protocol`/`api_key`/`base_url`/`tier_bindings` 等旧列、默认新行 `auth_mode='oauth'`/`billing_mode='subscription'`/`preset_id=NULL`、维持序列高水位使新插入 `id >= 6`），同时在 `system_setting` 写入统一默认项（`agent_default_source_kind='provider'`、`agent_default_provider_id`、`agent_default_wire_protocol='anthropic'`、`agent_default_engine_kind='claude_code'`、`agent_default_model='claude-sonnet-4-6'`）并移除 `agent_default_credential_id`、`agent_default_connection_id` 与旧 Anthropic 设置键。
     - `agent_sessions` + `DbSessionStore`（`agent_session_entries` / `agent_session_summaries`）+ `agent_session_event_log`：`sdk-v040-backfill`（含主线与 `subagents/agent-sub-1` 子代理转录、事件日志为空，验证标题与事件日志回填）及 `sdk-v040-logged`（已有事件日志，验证既有日志 payload 原样保留），经 `a8d3f2c9e104` 与 `f6a4c2d9e523` 升级后均保留为 `engine_kind='legacy_sdk'`、`archived_readonly=True`、`migration_status='migrated_readonly'`、`source_kind='direct'`（具备统一来源扩展列且保持 `NULL`），并删除旧镜像表。
     - `api_calls`：全部通过真实 `v0.40.0` `UsageRepository` 写入——`record_agent_turn` 写入 `agent-1`（`claude-sonnet-4-6`，`0.0087 USD`）与 `agent-5`（`claude-haiku-4-5`，`0.001 USD`）两条 `call_type='text'`、`purpose='assistant_session'`、`status='success'` 行；`start_call` + `finish_call` 写入 `ark-agent-plan`（`doubao-seedream-5.5`，`E1S1`，`0.0 CNY`）与 `gemini-aistudio`（`gemini-3.1-flash-image`，`E2S1`，`0.067 USD`）两条 `call_type='image'`、`status='success'` 行。导出前在 `v0.40.0` 内断言 `UsageRepository.has_media_calls("golden-v040") is True` 且 `get_actual_costs_by_segment("golden-v040")` 返回预期正数成本；升级后验证 `f6a4c2d9e523` 新增 `billing_snapshot_json`/`provider_display_name` 列并为 `agent-1` 历史记录回填 `provider_display_name='Fixture Primary Claude'`，同时通过 `UsageRepository` 核验读路径与逐行无损对比。
     - `batches` / `tasks` / `batch_tasks`：1 条已完成分镜批次、任务与关联行，验证 `f9c4e2a1b803` 补齐 `submission_state='submitted'` 及新建 `agent_wakeup_deliveries` 表；同时验证 `c3e5f8a2b194`（`mcp_servers`）与 `c3e8f1a4b902`（`agent_memory_search_docs`）建表与索引。
   - 核验用例：[test_v040_golden_db_upgrade.py](../../integration/lib/db/migrations/test_v040_golden_db_upgrade.py)。
     - SQLite 运行：`uv run python -m pytest -v tests/integration/lib/db/migrations/test_v040_golden_db_upgrade.py`
     - PostgreSQL 运行：`DATABASE_URL=postgresql+asyncpg://arcreel:arcreel@localhost:5432/postgres uv run python -m pytest -v -m "uses_db and not sqlite_only" tests/integration/lib/db/migrations/test_v040_golden_db_upgrade.py`
2. **项目样本（`project-dir-v22.zip`、`export-full-v22.zip`、`project-trash-v22.zip`）**：
   - 在 `v0.40.0` 源码下以 `ProjectManager` 创建旁白项目 `golden-v040`（2 位角色 `Lin`/`Chen`、1 个场景 `Harbor`、2 集脚本及源文），经 `VersionManager` 写入历史版本（含 `audio/E1S1` 的 v1/v2 双版本和 `videos/E1S1` 上传版本），经 `register_current_artifact` 注册 8 条正式产物清单，压实 `versions/history.sqlite3` 后打包完整目录快照（保留 `.claude/` 等全部 profile 文件，仅排除 `*.lock` 与 SQLite sidecar）；随后调用 `ProjectArchiveService.export_project("golden-v040", scope="full")` 生成 `export-full-v22.zip`；最后调用 `ProjectManager.delete_asset` 删除角色 `Chen`、`delete_episode` 删除第 2 集并打包含 `.arcreel/trash/` 的 `project-trash-v22.zip`。
   - 核验用例：[test_v040_golden_project_fixtures.py](../../integration/server/services/project/test_v040_golden_project_fixtures.py)。单独运行：`uv run python -m pytest -v tests/integration/server/services/project/test_v040_golden_project_fixtures.py`。
3. **可执行复现步骤**：
   - 仓库提供独立生成脚本 [generate_v040_fixtures.py](generate_v040_fixtures.py)（导出干净 `v0.40.0` 源码树并连同可选本地 PostgreSQL 16 容器一次生成全部 5 个样本，内置 `UsageRepository`、`ffprobe` 与 `.arcreel_profile_manifest.json` 完整性校验）。
   - 前置工具：`PATH` 中需提供 `ffprobe` 及支持 `libx264` 编码器的 `ffmpeg`（随包 FFmpeg 不提供 `ffprobe`）。

   ```bash
   REPO_ROOT="$(pwd)"
   mkdir -p /tmp/arcreel-v0.40.0
   git archive 199a2831a | tar -x -C /tmp/arcreel-v0.40.0
   (cd /tmp/arcreel-v0.40.0 && uv sync --no-dev --frozen)

   # 启动一次性 PostgreSQL 16 容器用于生成 arcreel_postgres.sql
   docker run -d --rm --name arcreel-v040-pg16 \
     -e POSTGRES_USER=arcreel -e POSTGRES_PASSWORD=arcreel -e POSTGRES_DB=arcreel_v040 \
     -p 127.0.0.1:55432:5432 postgres:16
   until docker exec arcreel-v040-pg16 pg_isready -U arcreel -d arcreel_v040; do sleep 0.5; done

   (cd /tmp/arcreel-v0.40.0 && PYTHON_DOTENV_DISABLED=1 ARCREEL_SKIP_LEGACY_LOG_MIGRATION=1 \
     uv run --no-dev python "$REPO_ROOT/tests/fixtures/released_archives/generate_v040_fixtures.py" \
       --output-dir "$REPO_ROOT/tests/fixtures/released_archives/v0.40.0" \
       --postgres-url "postgresql+asyncpg://arcreel:arcreel@127.0.0.1:55432/arcreel_v040" \
       --pg-dump-docker-container arcreel-v040-pg16 \
       --pg-user arcreel --pg-db arcreel_v040)

   # 停止容器前先复用同一 PostgreSQL 16 实例验证新生成的 SQL 样本
   DATABASE_URL="postgresql+asyncpg://arcreel:arcreel@127.0.0.1:55432/arcreel_v040" \
     uv run python -m pytest -v -m "uses_db and not sqlite_only" \
     tests/integration/lib/db/migrations/test_v040_golden_db_upgrade.py

   docker stop arcreel-v040-pg16
   rm -rf /tmp/arcreel-v0.40.0
   ```

   - 重新生成后因数据库时间戳、导出信封与版本文件名含生成时间，需同步更新本文件与两个测试文件中的 SHA-256 摘要，并运行：
     - `uv run python -m pytest -v tests/integration/lib/db/migrations/test_v040_golden_db_upgrade.py tests/integration/server/services/project/test_v040_golden_project_fixtures.py`
     - `uv run python scripts/nightly_invariants.py archives`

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
