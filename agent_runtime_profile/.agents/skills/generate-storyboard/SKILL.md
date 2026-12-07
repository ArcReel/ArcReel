---
name: generate-storyboard
description: 为分镜生成、预览、局部编辑、配置尾帧或回滚分镜图。当用户说「生成分镜」「预览分镜提示词」「选尾帧」「重画或修改某些分镜图」或剧本有分镜缺少分镜图时使用。
---

# 生成分镜图

通过生成队列创建与维护单张分镜图，自动装配角色/场景/道具/商品资产图与上一分镜图以保持画面连续性。生成模式规格见[内容与生成模式参考](../video-workflow/references/generation-modes.md)。

## 生成前能力与参考图上限核对

提交前调用 `mcp__arcreel__get_model_capabilities({"media_type": "image"})` 读取 `image.i2i.max_reference_images`（`null` 表示未收录，`0` 表示不接受）。调用 `mcp__arcreel__get_prompt_preview({"target_type": "script_item", "target_id": "E1S05", "script": "episode_1.json"})` 查看最终逐字提示词、`prompts.storyboard_image.reference_count` 与 `previous_storyboard`。超限时减少出场资产、把当前分镜设为 `segment_break=true`（断开上一分镜图参考）、拆分分镜或经 `mcp__arcreel__patch_project` 换用上限更高的图像模型。

## 工具调用

| 操作 | 工具 |
| --- | --- |
| 补齐全部缺失分镜图 | `mcp__arcreel__generate_storyboards({"script": "episode_1.json"})` |
| 点名重画指定分镜 | `mcp__arcreel__generate_storyboards({"script": "episode_1.json", "segment_ids": ["E1S03", "E1S05"]})` |
| 预览最终提示词与参考图计数 | `mcp__arcreel__get_prompt_preview({"target_type": "script_item", "target_id": "E1S05", "script": "episode_1.json"})` |
| 为分镜选择或移除尾帧 | `mcp__arcreel__manage_end_frame({"action": "select", ...})` / `{"action": "remove", ...}` |
| 局部编辑已有分镜图 | `mcp__arcreel__edit_images({"resource_type": "storyboard", "script_file": "episode_1.json", "edits": [...]})` |
| 查看与回滚分镜图版本 | `mcp__arcreel__list_resource_versions`、`mcp__arcreel__restore_resource_version`（`resource_type: "storyboard"`） |

- `segment_ids` 兼容 `segment_id` / `scene_id` / `shot_id`；省略时只补缺失，`stale` 分镜图复用。
- **尾帧约束**：`manage_end_frame(action="select")` 从项目内已有图片创建 PNG 快照作为尾帧（参考生视频不支持）；挂尾帧后按 `get_model_capabilities(media_type="video")` 的 `end_frame_unit_durations.with_end_frame` 核对分镜时长，越界时改时长或 `action="remove"` 移除尾帧（移入回收站）。从本机上传新尾帧图片仍由 Web 端完成。

## 工作流程

1. **核对依赖与上限** — 确认出场资产图齐备且参考图数未超限，必要时用 `get_prompt_preview` 预览。
2. **入队生成** — 调 `mcp__arcreel__generate_storyboards`，服务端按相邻分镜自动串联依赖。
3. **审核检查点** — 按「审核检查点：审图」审阅新写入的分镜图，将结论交用户确认后再决定批准、编辑、重画或回滚旧版。

## 审核检查点：审图

分镜图写入后（宫格项目在切分落格之后），先看图再交用户确认，详见[审图细则](../generate-assets/references/image-review.md)。

1. **审阅**：内嵌宿主由主 Agent 为本轮生成成功的分镜按相邻顺序、每组至多 20 张并行调用 `delegate_task(role="review")` 派发只读审图子会话（附[审图细则](../generate-assets/references/image-review.md)、写明图片类型 `storyboard`、剧本路径如 `scripts/episode_1.json`、本组分镜 ID 与用户关注点）；外部 MCP 宿主直接按[审图细则](../generate-assets/references/image-review.md)调用 `mcp__arcreel__inspect_images` 审阅。
2. **交给用户**：汇总结论，称呼分镜用本集位置（如「分镜 5」）而非内部 ID。有建议重做、编辑或存疑的分镜时，请用户确认处理清单（内嵌宿主用 `AskUserQuestion` 的 `multiSelect: true` 一次勾选）。用户确认前不重新生成，也不编辑。
3. **执行**：按用户勾选走下节「编辑 vs 重新生成」或用 `restore_resource_version` 回滚，完成后可对新版本再审一次验收。

用户追问某几张分镜图时，直接用 `mcp__arcreel__inspect_images` 看图回答，不必派发子智能体。

## 审核检查点：编辑 vs 重新生成

- **局部微调**（手部畸形、背景杂物、光线偏差，构图与角色一致满意）→ `mcp__arcreel__edit_images({"resource_type": "storyboard", "script_file": "episode_1.json", "edits": [{"id": "E1S05", "instruction": "去掉背景里多余的路人"}]})`。编辑不修改 `image_prompt`，后续重新生成不会保留局部改动。
- **推翻构图、修正角色关系或修改 `image_prompt`** → 先 `mcp__arcreel__patch_episode_script` 改 `image_prompt`，再调 `mcp__arcreel__generate_storyboards` 点名重画。

## 角色一致性与参考图编号

服务端按固定顺序自动装配参考图（商品参考 → 角色/场景/道具资产图 → 上一分镜图，当 `segment_break=true` 时跳过上一分镜图），并在提示词中将 `@[登记名]`（衍生 `@[角色/衍生]`）替换为对应「图N」。参考图集合仅由条目引用字段决定，`@[]` 不会额外带图；遇到 `patch_episode_script` / `generate_episode_script` 返回的未登记引用警告时先补登记或补引用字段。

## 错误处理

按每项返回的 `problem.code` 与 `problem.action` 处理（详见[生成结果契约](../video-workflow/references/generation-results.md)）；单镜失败不影响同批其余分镜。
