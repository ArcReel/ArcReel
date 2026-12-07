# 生成结果契约

所有生成工具返回按 ID 分账的结构化结果，一律读结构化字段，不解析面向人的散文文本决定重试或下一步。

远程 MCP 宿主调用长任务工具返回 `generation_batch` 时，保存 `batch_id`，按每次返回的 `poll_after_seconds` 调用 `mcp__arcreel__get_generation_batch`，直到 `done: true` 再读取终态 `generation_result`；内嵌 ArcReel Agent 由宿主自动等到终态。

## 目标选择语义

| 传参方式 | 语义 |
| --- | --- |
| 传非空 ID 列表（`target.ids` / `segment_ids` / `scene_ids` / `names` / `edits[].id`） | 显式点名目标；视频生成须另传 `force: true` 才重做已有成片，其余生成工具点名即强制重做 |
| 省略 ID 参数 | 仅补缺（missing-only）：只为缺失产物入队，复用已有 `current` 与 `stale` 产物 |
| 传空数组 `[]` | 非法：不代表「全部」，请求会被拒绝；补缺时必须省略该字段 |

`generate_videos(target={"scope": "episode", ...})` 是整集补缺入口，从不强制重做已有成片；点名重做使用 `scene` 或 `selected` scope 并传非空 `ids` 与 `force: true`。

**已过期但仍可用的产物（`stale`）默认复用、不自动重生**——它可正常预览、剪辑与导出，仅在用户明确要求时点名重做。状态不可读（`blocked`）的产物报为独立缺口，绝不当作缺失重新生成。

## 逐 ID 分账

```text
requested = succeeded ∪ failed ∪ blocked   （三者互斥）
skipped                                     （复用既有产物，不在 requested 内）
```

- `succeeded`：已生成并落盘。
- `failed`：已入队执行失败（可能已计费），或入队未成（`task_state == "not_queued"`，未建任务、未计费）。
- `blocked`：未进入队列（不计费），如缺依赖、参数非法、产物状态不可读。

批量入队中途中断时，**已创建的任务不会被撤销**，继续正常执行与出片；未轮到的目标以入队中断问题码记为 `failed`，下次补缺正好只补这批。不要重跑整批，避免重复计费。

每个 `failed` / `blocked` 项都携带稳定 `problem.code`、闭集 `problem.action`（如 `retry`、`retry_artifact_download`、`fix_input`、`generate_dependency`、`replan_unit`、`configure_provider`、`confirm_request_duration`、`wait_for_task`）以及 `unit_id`、`artifact_key`、`artifact_path`。**一律按 `problem.code` 与 `problem.action` 路由后续动作**；其中 `retry_artifact_download` 必须走 `mcp__arcreel__retry_task_download` 接续取件，严禁重发生成任务。

宫格按**分镜 ID** 记账：同组分镜共享一张宫格联合图，其入队与结果投影到覆盖的每个分镜；成功分镜的 `artifact_path` 为 `grids/<grid_id>.png`，未切分宫格同时列在 `grid_ids_awaiting_split`，须待用户审阅同意后再调用 `mcp__arcreel__split_grids` 落格为分镜图。

## 四条独立状态轴

汇报进度或回答「做完了没有」时，四条轴**分开陈述，不得互相翻译**：

1. **工作流步骤状态**（`plan.steps[].state`）
2. **队列任务状态**（`task_state` / `steps[].tasks[].status`）
3. **供应商提交检查点**（`provider_checkpoint.submitted`）
4. **产物时效状态**（`artifact_status`：`current` / `stale` / `missing` / `blocked`）

关键不变量：
- 任务成功 ≠ 产物匹配当前依据（依据已改则产物为 `stale`）。
- 产物缺失 ≠ 任务失败（可能 `blocked` 未入队、未计费）。
- `provider_checkpoint.submitted == true` 表示供应商侧已提交并可能已计费；`task_state == "interrupted"` 表示尚无供应商终态裁决，盲目重发会重复计费，按 `problem.action` 等待原任务结论或接续取件。
- 产物落盘失败时该 ID 记为 `failed`，已有付费产物原样保留。

供应商审核拒绝输入图片（`provider_input_image_rejected` / `provider_input_image_rejected_at`）或入库异常的处理规则见[项目数据与运营操作](project-operations.md#供应商素材库)。
