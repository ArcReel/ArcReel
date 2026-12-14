---
name: generate-storyboard
description: 为镜头制作分镜图（单张或宫格联合图与切分落格）、配置尾帧、生成或重做分镜图生视频与参考生视频，以及处理中断批次与审图检查点。当用户要出分镜图、用宫格批量出图、选尾帧、生成或补齐视频、查看参考图上限或仅交付分镜图时使用。
---

# 分镜画面与视频生成

## 工作流程

根据作者目标和 `mcp__arcreel__get_pending_items` 的当前结果选择动作。有新分镜图写入时，按「审核检查点：审图」交作者确认。只补视频时，直接检查目标镜头的视频输入。处理后再查清单，按剩余缺口决定是否继续。

脚本结构与生成方式差异见[内容与生成方式参考](../generate-script/references/content-and-modes.md)，逐 ID 结果与中断处理见[生成结果解读](references/generation-results.md)。

## 能力与参考图上限核对

- **分镜图（`storyboard`）**：提交前调 `mcp__arcreel__get_model_capabilities`（`media_type="image"`）核对参考图上限，必要时用 `mcp__arcreel__get_prompt_preview` 查看逐字提示词与参考图计数。超限时减少出场资产、设置 `segment_break=true` 断开上一分镜图延续、拆镜或换用上限更高的图像模型。
- **参考生视频（`reference_video`）**：没有分镜图步骤，直接核对正文 `@[名称]` 引用的设定图或原图是否齐备、单一发声归属是否合法，以及参考图数与时长档位是否符合 `mcp__arcreel__get_model_capabilities`（`media_type="video"`）。
- **只出分镜图 / 未配置视频模型**：未配置视频模型不影响分镜图与预演交付；若作者请求生成视频而当前未配置视频模型，说明需在设置中配置视频模型，不阻断其他分镜工作。

## 分镜图与尾帧

- **单张出图**：调用 `mcp__arcreel__generate_storyboards`（省略 `segment_ids` 只补缺失，`stale` 分镜图默认复用；点名指定镜号对应 ID 时重画）或统一入口 `mcp__arcreel__submit_generation`。服务端按固定顺序自动装配商品参考、资产设定图与上一分镜图，并将 `@[名称]` 解析为对应参考图编号；参考图集合由出场引用字段决定。
- **尾帧管理**：调用 `mcp__arcreel__manage_end_frame` 从项目内已有图片选择或移除尾帧（参考生视频不支持；从本机上传新尾帧留给 Web）。挂尾帧后核对 `end_frame_unit_durations.with_end_frame`，越界时调整镜头时长或移除尾帧。
- **版本回滚**：调用 `mcp__arcreel__list_resource_versions` 与 `mcp__arcreel__restore_resource_version`（`resource_type="storyboard"` / `"grid"` / `"video"`）随时切回历史版本。

## 宫格联合图与切分落格

剧情或旁白项目采用分镜图生视频时，构图和光线需要连贯的镜头适合放在同一张联合图中。切换场景或人物造型时，检查分组边界。

- **预览新分组**。用 `mcp__arcreel__generate_grid`（`list_only=true`）查看实际分组，对照 `mcp__arcreel__get_model_capabilities`（`media_type="grid"`）检查格数与参考图数量。需要出图时用 `mcp__arcreel__generate_grid` 生成联合图。
- **检查已有联合图**。用 `mcp__arcreel__list_grids` 查找对应镜头和切分状态。局部构图不合适时，用 `mcp__arcreel__regenerate_grid` 重画选中的联合图。
- **切分落格**。请作者对照镜号检查画面顺序、跨格串图和主体裁切。作者明确同意切分后，用 `mcp__arcreel__split_grids` 将各格写入对应镜头。

## 审核检查点：审图

分镜图写入后（宫格在切分落格之后），先看图再交作者确认，细则见[审图细则](../generate-assets/references/image-review.md)。

1. **审阅**：内嵌宿主按相邻顺序、每组至多 20 张并行调用 `delegate_task(role="review")` 派发只读审图子会话（附[审图细则](../generate-assets/references/image-review.md)、图片类型 `storyboard`、脚本路径如 `scripts/episode_1.json`、本组镜头 ID 与作者关注点）；外部 MCP 宿主直接按细则调用 `mcp__arcreel__inspect_images`。
2. **交给用户**：汇总结论，称呼镜头用镜号而非内部 ID。有建议重画、编辑或存疑的镜头时，请作者一次勾选处理清单（内嵌宿主用 `AskUserQuestion` 的 `multiSelect: true`）。用户确认前不重新生成，也不编辑。
3. **执行**：按勾选执行编辑、重画或版本回滚，完成后可对新版本复审验收。作者追问少数几张分镜图时，直接调用 `mcp__arcreel__inspect_images` 查看回答，不必派发子 Agent。

## 编辑 vs 重新生成

- **局部微调**（手部畸形、背景杂物、光线偏差，构图与角色一致满意）：调用 `mcp__arcreel__edit_images`（`resource_type="storyboard"`）。编辑不改写 `image_prompt`，后续重画不会保留局部改动。
- **推翻构图、修正角色关系或修改 `image_prompt`**：先调 `mcp__arcreel__patch_episode_script` 修改提示词，再调 `mcp__arcreel__generate_storyboards` 点名重画。

## 视频生成与中断续跑

- **预检与提交**：`mcp__arcreel__preview_video_generation` 返回逐镜去向、预计费用与跨档确认映射 `confirmed_request_durations`；参考生视频出现跨档时长变化时，向作者说明涉及镜头、编排时长、申请档位与费用，获确认后原样带回 `confirmed_request_durations` 调用 `mcp__arcreel__submit_video_generation`。视频生成不依赖旁白 TTS 配置。
- **部分镜头受阻**：列出受阻镜头和原因。若还有可生成的镜头，说明这些镜头的预计费用，请作者选择先生成这部分，或修好受阻镜头后一起提交。点名强制重做仅在作者要求时用 `scope: "scene"` 或 `"selected"` 配合 `force: true`。
- **中断批次续跑**：先调 `mcp__arcreel__get_generation_batch` 与 `mcp__arcreel__list_active_tasks` 核对状态。已有在途任务不自动 `force` 重做；仅将 `problem.action == "retry"` 的镜头以 `scope: "selected"`、`force: false` 补发；`retry_artifact_download` 必须走 `mcp__arcreel__retry_task_download` 接续取件；`wait_for_task` 继续等待；`fix_input` 先修正脚本。
