# 生成结果解读与中断续跑

所有生成工具均返回按目标 ID 分账的结构化结果。始终依据结构化字段判断下一步，不从面向人的摘要文本推测是否需要重试。

外部 MCP 宿主收到 `generation_batch` 时，保存 `batch_id`，按每次返回的 `poll_after_seconds` 轮询 `mcp__arcreel__get_generation_batch` 至 `done: true` 再读取终态 `generation_result`；内嵌 ArcReel Agent 由服务端自动唤醒交付终态。

## 目标选择语义

- **省略 ID 参数**：只补缺失（复用已有 `current` 与 `stale` 产物）。不要传空数组 `[]`。
- **显式传非空 ID 列表**：点名处理指定目标；视频生成需另传 `force: true` 才重做已有视频，`submit_video_generation` 的 `episode` 范围仅补缺失。
- **产物时效**：`stale` 表示生成依据已变更，但已有产物仍可正常预览、剪辑与导出，默认复用，仅在作者要求时点名重做。`blocked` 表示依赖不足或状态不可读，不得当作缺失重发。

## 逐 ID 分账与问题路由

- `requested` 拆分为互斥的 `succeeded`、`failed`、`blocked`；复用已有产物的目标归入 `skipped`。
- 批量入队中途中断时，已建任务不会被撤销。切勿重跑整批，应按每项 `problem.code` 与 `problem.action` 分别处理：
  - `retry`：仅对该批目标补发（视频使用 `scope: "selected"` 与 `force: false`）。
  - `retry_artifact_download`：调用 `mcp__arcreel__retry_task_download` 接续取件，严禁重发付费生成。
  - `wait_for_task`：等待既有在途任务结束。
  - `fix_input` / `generate_dependency` / `replan_unit` / `configure_provider` / `confirm_request_duration`：先按原因补齐输入、依赖或确认档位后再提交。
- 宫格按镜头 ID 记账，待切分联合图列在 `grid_ids_awaiting_split`，须待作者审阅同意后再调 `mcp__arcreel__split_grids`。

## 状态区分

汇报进度或回答「做完了没有」时，分开陈述三条事实，不互相混为一谈：

1. **任务状态**（`task_state` / `list_active_tasks`）
2. **供应商提交检查点**（`provider_checkpoint.submitted`：为真说明上游已受理，中断态 `interrupted` 尚无终态裁决，盲目重发会重复计费）
3. **产物时效**（`artifact_status`：`current` / `stale` / `missing` / `blocked`；任务成功不等于依据未变，产物缺失也不等于任务失败）

供应商审核拒绝输入图片或供应商素材库异常的处置见[项目运营与素材库](../../manage-project/references/project-operations.md#供应商素材库)。
