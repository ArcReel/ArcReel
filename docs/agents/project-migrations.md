# 项目结构迁移

新增项目结构迁移，或调整[产物补录规划器](../../lib/artifacts/artifact_planner.py)时读本文。迁移入口与版本顺序见 [runner](../../lib/project/project_migrations/runner.py)，运行期版本历史激活见 [history_activation.py](../../lib/project/history_activation.py)，用户可见的兼容基线、备份、报告和重试行为见[部署指南](../../website/docs/ops/deployment.md#project-schema-migrations)与[1.0.0 升级迁移指南](../../website/docs/guide/upgrade-1.0.md#compatibility-baseline)。

## 兼容基线（`v0.40.0` / schema `v22`）

- 最低支持的项目结构版本固定为 `MIN_SUPPORTED_PROJECT_SCHEMA_VERSION = 22`（对应 ArcReel `v0.40.0`，定义于 [project_schema.py](../../lib/project/project_schema.py)）。
- 历史 `v0 → v21` 项目迁移步已随 1.0.0 兼容基线裁剪移除。遇到 `schema_version < 22`（含缺少 `schema_version`）、高于当前版本（`> CURRENT_PROJECT_SCHEMA_VERSION`）或 `schema_version` 损坏的项目目录与离线 ZIP 归档时，必须在**修改磁盘上任何文件之前**拒绝：
  - 启动扫描（含编码检测、Agent 配置同步与过期备份清理）与 `migrate_project_dir` 均不改写磁盘；`migrate_project_dir` 抛出 `UnsupportedProjectSchemaError`；`migrate_project_with_verdict` 记录日志并返回只读阻断裁决，不向项目目录写入 `.migration_failure.json` 或任何备份文件。
  - ZIP 归档导入（[project_archive.py](../../server/services/project/project_archive.py)）在解包到临时目录前即校验归档内存在唯一常规 `project.json` 对象及其 `schema_version`，低于 22 时返回本地化 400 错误（`arch_project_schema_too_old`），引导用户先通过 `v0.40.0` 升级后再导入 `1.0.0`。
- 逻辑 `versions/versions.json` → `versions/history.sqlite3` 的运行期激活不属于历史迁移：启动扫描与回收站恢复通过 [history_activation.py](../../lib/project/history_activation.py)（`activate_current_history`、`current_history_needs_activation`，以及承接 `v0.40.0` 遗留 `.history-v20.pending.json` 收尾的 `finish_history_upgrade`）完成激活；ZIP 归档导入则在暂存区内通过 `SQLiteHistory.create(SQLiteHistory.read_exchange(...))` 直接重建 `versions/history.sqlite3`。

## 扩展 1.0 的单跳迁移

[唯一的 v22 → v23 迁移](../../lib/project/project_migrations/v22_to_v23.py)按正式脚本与分镜图依据、本集原文、广告、宫格、剪辑时间线、BGM 登记的顺序执行，最后清理规划。各领域在对应的 `prepare_*` 中读取 `upgrade.original` 和 `upgrade.root` 下的 v22 原件，返回无参数的写入函数。所有领域取证完毕后才执行写入函数。没有需要转换的内容时返回 `None`。

写入函数修改 `upgrade.project`，将调整和跳过条目分别追加到 `upgrade.adjusted` 和 `upgrade.skipped`。领域文件用 `atomic_write_json` 或 `atomic_write_bytes` 写入，移动或删除前用 `track_write` 登记涉及的路径。runner 在项目写入日志保护下合并报告并提交版本。不要在领域代码里改写 `project.json`、提交报告或增加注册项。新增样本见[单跳升级样本](../../tests/fixtures/released_archives/README.md#单跳升级样本)。

早期开发版 v23 也可能登记了含前镜的分镜图依据。启动和导入时，缺少 `storyboard_basis_version` 的分镜项目复用正式脚本迁移，按旧输入复算成功后才更新登记。已有 `storyboard_basis_version = 2` 的项目只补齐分镜图的正式文件和选中快照，不重新计算前镜依据。只复制能核实集号、镜号和图片内容的旧图，保留原件并同步脚本和已有登记的路径。新项目和升级后的项目写入 `storyboard_basis_version = 3`，避免后续编辑触发重复迁移。

## 新增发行版迁移步

1. 核对当前 `CURRENT_PROJECT_SCHEMA_VERSION` 与最近 `v*` 发版 tag 中的值。每个发行版最多新增一步迁移，已有未发版的迁移步时合并进去，并在 [runner.py](../../lib/project/project_migrations/runner.py) 的 `MIGRATORS` 字典按起点版本登记。
2. 版本化备份统一使用 [backups.py](../../lib/project/project_migrations/backups.py)，跨目录暂存交换使用 [staged_swap.py](../../lib/project/project_migrations/staged_swap.py)。存在内容冲突时，以保留副本保存被替下的文件，并把路径写入迁移报告。
3. 用[迁移集成测试](../../tests/integration/lib/project/project_migrations/)验证新迁移步的完整执行、幂等性与失败回滚，并用真实 `v0.40.0` 黄金样本测试（[test_v040_golden_project_fixtures.py](../../tests/integration/server/services/project/test_v040_golden_project_fixtures.py)）核验启动扫描、完整 ZIP 导入、回收站恢复三条入口下的媒体字节、历史版本与 `ProjectSummaryService` 读模型一致。
4. 同步维护[旧发行版黄金样本](../../tests/fixtures/released_archives/README.md)，确保 `uv run python scripts/nightly_invariants.py archives` 全部执行且零跳过。
5. 用户可见的迁移行为变化时，同步更新[部署指南](../../website/docs/ops/deployment.md#project-schema-migrations)、[1.0.0 升级迁移指南](../../website/docs/guide/upgrade-1.0.md)及对应译文。

## 运行期与补录约定

- 保持媒体归属和字节。可读字段迁移后仍指向同一内容，悬空字段继续保持不可读；原地迁移与 ZIP 导入不得静默丢弃历史版本或覆盖用户文件。
- 首次激活走 [activate_artifact_target_state](../../lib/artifacts/artifact_activation.py) 的只读预检，随后落盘。修改依据输入时分别规划改前和改后的目标态，只改写原先时新且登记有变化的条目。规划放宽时，只补录改前没有目标、改后有目标且清单中没有登记的条目。相关决策见 [ADR 0012](../adr/0012-artifact-selection-and-currency.md)、[ADR 0025](../adr/0025-project-upgrade-boundary.md)。
- 生成输入缺口仅拦截生成。产物依据仍基于可用输入构造，缺失部分标为 `absent`，输入完整时保留原摘要。
- 迁移报告的「已调整」收规整记录与保留副本，「未能带入」收标注 `unreadable` 或 `legacy_audio_basis` 的跳过。报告未完成时在重试中继续补齐，完成后才对用户可见。实现与类型见[迁移报告](../../lib/project/project_migration_report.py)。
- 保持项目的最近活动时间：迁移改写项目和剧本内容时保留原有的 `metadata.updated_at`，迁移路径不经过活动记账。
