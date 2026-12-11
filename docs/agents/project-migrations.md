# 项目结构迁移

新增项目结构迁移，或调整[产物补录规划器](../../lib/artifacts/artifact_planner.py)时读本文。迁移入口与版本顺序见 [runner](../../lib/project/project_migrations/runner.py)，运行期版本历史激活见 [history_activation.py](../../lib/project/history_activation.py)，用户可见的兼容基线、备份、报告和重试行为见[部署指南](../../website/docs/ops/deployment.md#project-schema-migrations)与[1.0.0 升级迁移指南](../../website/docs/guide/upgrade-1.0.md#compatibility-baseline)。

## 兼容基线（`v0.40.0` / schema `v22`）

- 最低支持的项目结构版本固定为 `MIN_SUPPORTED_PROJECT_SCHEMA_VERSION = 22`（对应 ArcReel `v0.40.0`，定义于 [project_schema.py](../../lib/project/project_schema.py)）。
- 历史 `v0 → v21` 项目迁移步已随 1.0.0 兼容基线裁剪移除。遇到 `schema_version < 22`（含缺少 `schema_version`）、高于当前版本（`> CURRENT_PROJECT_SCHEMA_VERSION`）或 `schema_version` 损坏的项目目录与离线 ZIP 归档时，必须在**修改磁盘上任何文件之前**拒绝：
  - 启动扫描（含编码检测、Agent 配置同步与过期备份清理）与 `migrate_project_dir` 均不改写磁盘；`migrate_project_dir` 抛出 `UnsupportedProjectSchemaError`；`migrate_project_with_verdict` 记录日志并返回只读阻断裁决，不向项目目录写入 `.migration_failure.json` 或任何备份文件。
  - ZIP 归档导入（[project_archive.py](../../server/services/project/project_archive.py)）在解包到临时目录前即校验归档内存在唯一常规 `project.json` 对象及其 `schema_version`，低于 22 时返回本地化 400 错误（`arch_project_schema_too_old`），引导用户先通过 `v0.40.0` 升级后再导入 `1.0.0`。
- 逻辑 `versions/versions.json` → `versions/history.sqlite3` 的运行期激活不属于历史迁移：启动扫描与回收站恢复通过 [history_activation.py](../../lib/project/history_activation.py)（`activate_current_history`、`current_history_needs_activation`，以及承接 `v0.40.0` 遗留 `.history-v20.pending.json` 收尾的 `finish_history_upgrade`）完成激活；ZIP 归档导入则在暂存区内通过 `SQLiteHistory.create(SQLiteHistory.read_exchange(...))` 直接重建 `versions/history.sqlite3`。

## 新增迁移步（`v22 → v23` 及以后）

1. 核对当前 `CURRENT_PROJECT_SCHEMA_VERSION` 与最近 `v*` 发版 tag 中的值。每个发行版最多新增一步迁移，已有未发版的迁移步时合并进去，并在 [runner.py](../../lib/project/project_migrations/runner.py) 的 `MIGRATORS` 字典按起点版本登记。
2. 版本化备份统一使用 [backups.py](../../lib/project/project_migrations/backups.py)，跨目录暂存交换使用 [staged_swap.py](../../lib/project/project_migrations/staged_swap.py)。存在内容冲突时，以保留副本保存被替下的文件，并把路径写入迁移报告。
3. 用[迁移集成测试](../../tests/integration/lib/project/project_migrations/)验证新迁移步的完整执行、幂等性与失败回滚，并用真实 `v0.40.0` 黄金样本测试（[test_v040_golden_project_fixtures.py](../../tests/integration/server/services/project/test_v040_golden_project_fixtures.py)）核验启动扫描、完整 ZIP 导入、回收站恢复三条入口下的媒体字节、历史版本与 `WorkflowStateService` 读模型一致。
4. 同步维护[旧发行版黄金样本](../../tests/fixtures/released_archives/README.md)，确保 `uv run python scripts/nightly_invariants.py archives` 全部执行且零跳过。
5. 用户可见的迁移行为变化时，同步更新[部署指南](../../website/docs/ops/deployment.md#project-schema-migrations)、[1.0.0 升级迁移指南](../../website/docs/guide/upgrade-1.0.md)及对应译文。

## 运行期与补录约定

- 保持媒体归属和字节。可读字段迁移后仍指向同一内容，悬空字段继续保持不可读；原地迁移与 ZIP 导入不得静默丢弃历史版本或覆盖用户文件。
- 首次激活走 [activate_artifact_target_state](../../lib/artifacts/artifact_activation.py) 的只读预检，随后落盘。修改依据输入时分别规划改前和改后的目标态，只改写原先时新且登记有变化的条目。规划放宽时，只补录改前没有目标、改后有目标且清单中没有登记的条目。相关决策见 [ADR 0062](../adr/0062-artifact-lifecycle-and-currency.md) 和 [ADR 0098](../adr/0098-backfill-keeps-existing-content-gaps-only-gate-generation.md)。
- 生成输入缺口仅拦截生成。产物依据仍基于可用输入构造，缺失部分标为 `absent`，输入完整时保留原摘要。
- 迁移报告的「已调整」收规整记录与保留副本，「未能带入」收标注 `unreadable` 或 `legacy_audio_basis` 的跳过。原因记录通过 `ArtifactBackfillOutcome` 返回给 runner。报告未完成时在重试中继续补齐，完成后才对用户可见。实现与类型见[迁移报告](../../lib/project/project_migration_report.py)。
- 保持项目的最近活动时间：迁移改写项目和剧本内容时保留原有的 `metadata.updated_at`，迁移路径不经过活动记账。
