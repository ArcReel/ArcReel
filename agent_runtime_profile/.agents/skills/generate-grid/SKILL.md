---
name: generate-grid
description: 查询多宫格能力与联合图清单、生成或重绘宫格联合图、回滚宫格版本并在用户同意后切分落格。当用户要求开启或使用宫格分镜、查看或重绘某张宫格联合图、切分宫格时使用。
---

# 生成与管理宫格分镜图

为 `generation_mode="storyboard"` 的旁白/解说或剧情演绎项目生成链式过渡帧多宫格联合图，按 `segment_break` 自动分组并切分落格为各分镜的起始分镜图（广告/短片项目不开放宫格装配）。

## 两段式流程（禁止自动切分）

1. `generate_grid` / `regenerate_grid` 只生成联合图并记为 `grid` 版本，不写入任何分镜图。
2. 请用户审阅联合图（可重绘指定联合图、经 `restore_resource_version` 回滚旧版或在 Web 替换），**获用户明确同意切分后**再调用 `mcp__arcreel__split_grids` 切分落格；切分会覆写该宫格覆盖的全部分镜图，旧分镜图保留在版本历史中。

## 前置条件与能力查询

- 项目须为 `storyboard` 且 `grid_storyboard=true`；可通过 `mcp__arcreel__patch_project({"settings": {"grid_storyboard": true}})` 开关（切换不影响已有分镜图，按新方式重画须显式带 ID）。
- 提交前调用 `mcp__arcreel__get_model_capabilities({"media_type": "grid", "episode": 1, "script": "episode_1.json"})` 与 `{"media_type": "image"}`，核对 `large_grid_allowed`、`max_cell_count`、`image.i2i.max_reference_images` 与各分组 `reference_inputs`；超限时减少该组出场资产、拆分组或换用上限更高的模型。

## 工具调用

| 操作 | 工具 |
| --- | --- |
| 查询宫格能力与分组参考图统计 | `mcp__arcreel__get_model_capabilities({"media_type": "grid", "episode": 1, "script": "episode_1.json"})` |
| 查询已有宫格联合图明细 | `mcp__arcreel__list_grids({"episode": 1, "script": "episode_1.json"})`（可传 `grid_id` 查单张） |
| 预览分组规划与宫格状态 | `mcp__arcreel__generate_grid({"script": "episode_1.json", "list_only": true})` |
| 整集补缺生成联合图 | `mcp__arcreel__generate_grid({"script": "episode_1.json"})`（省略 `scene_ids`） |
| 重做指定分镜所在宫格 | `mcp__arcreel__generate_grid({"script": "episode_1.json", "scene_ids": ["E1S01", "E1S02"]})` |
| 重绘单张已有宫格联合图 | `mcp__arcreel__regenerate_grid({"grid_id": "grid_a1b2c3d4e5f6"})` |
| 用户同意后切分落格 | `mcp__arcreel__split_grids({"grid_ids": ["grid_a1b2c3d4e5f6"]})` |
| 查看与回滚宫格联合图版本 | `mcp__arcreel__list_resource_versions`、`mcp__arcreel__restore_resource_version`（`resource_type: "grid"`，恢复会复位 `split_at`） |

## 准入与结果读法

- 省略 `scene_ids` 仅补缺：已齐备分组复用、待切分联合图不重画、在途宫格沿用原任务，不重复计费；传 `scene_ids` 或调 `regenerate_grid` 会产生新的生图费用，须由用户明确要求。
- 除单组参考图超限（`image_reference_images_exceeded`，仅阻断该组）外，其余缺口实行整批准入：健康分镜带 `generation_batch_admission_withheld`，在途宫格带 `generation_active_task_conflict`（`wait_for_task`），修齐缺口后重交。
- 结果按**分镜 ID** 记账，`grid_ids_awaiting_split` 列出待切分联合图，详见[生成结果契约](../video-workflow/references/generation-results.md)。切分落格写入分镜图后，按[生成分镜图](../generate-storyboard/SKILL.md#审核检查点审图)走审图检查点。
