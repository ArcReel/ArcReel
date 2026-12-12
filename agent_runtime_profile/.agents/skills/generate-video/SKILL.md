---
name: generate-video
description: 为分镜或自包含视频单元生成、预检报价、重做、版本回滚、接续失败下载或排障视频任务。当用户要求生成/重做视频、预览视频提示词、查看视频费用或处理中断的视频批次时使用。
---

# 生成视频

按项目 `generation_mode` × `content_mode` 自动分派视频生成并校验剧本骨架（骨架失配时停止入队，按当前生成模式重做剧本）：

| 生成模式 × 创作类型 | 剧本骨架 | 输出目录 |
| --- | --- | --- |
| `reference_video` × 全部 | `video_units[]` | `reference_videos/{unit_id}.mp4` |
| `storyboard` × narration / drama / ad | `segments[]` / `scenes[]` / `shots[]` | `videos/scene_{id}.mp4` |

比例、时长与参考图上限由项目配置、剧本与 `mcp__arcreel__get_model_capabilities({"media_type": "video"})` 决定，不在调用参数中硬编码。

## 工具调用

| 操作 | 工具 |
| --- | --- |
| 整集补缺（默认，复用已有成片） | `mcp__arcreel__submit_video_generation({"script": "episode_1.json", "target": {"scope": "episode", "episode_id": 1}})` |
| 单项 / 批量自选补缺 | `mcp__arcreel__submit_video_generation({"script": "episode_1.json", "target": {"scope": "selected", "ids": ["E1S01", "E1S05"]}})`（单项 `scope: "scene"`） |
| 全部待处理 | `mcp__arcreel__submit_video_generation({"script": "episode_1.json", "target": {"scope": "all"}})` |
| 预检报价与档位变化（不入队） | `mcp__arcreel__preview_video_generation`，传入与提交相同的目标和 `force` |
| 点名强制重做（必然计费） | `scope` 取 `scene` / `selected` 并加 `"force": true` |
| 预览单镜/单元最终提示词 | `mcp__arcreel__get_prompt_preview({"target_type": "script_item", "target_id": "E1S01", "script": "episode_1.json"})` |
| 切换 / 查看历史版本 | `mcp__arcreel__list_resource_versions`、`mcp__arcreel__restore_resource_version`（`resource_type: "video"`，立即生效不收费） |
| 接续失败下载（严禁重建生成） | `mcp__arcreel__retry_task_download({"task_id": "<task_id>"})` |
| 活跃任务、取消排队与项目费用 | `mcp__arcreel__list_active_tasks`、`mcp__arcreel__cancel_task`、`mcp__arcreel__cancel_generation_batch`、`mcp__arcreel__get_project_cost` |

- `target.episode_id` 取集 ID（与 `episode_{集 ID}.json` 一致，取自计划 `target.episode`），不是播出序号。
- 远程 MCP 宿主返回 `generation_batch` 后按 `poll_after_seconds` 调用 `mcp__arcreel__get_generation_batch` 至 `done: true`；内嵌会话在批次完成后自动唤醒。
- 已有在途任务时不自动 `force` 重做；等待并读取其 batch 结果，避免对刚完成的目标再次付费提交。
- 批次中断后先查 durable batch：只把 `problem.action == "retry"` 的 ID 用 `scope: "selected"`、`force: false` 重发；`retry_artifact_download` 走 `retry_task_download`；`wait_for_task` 继续等待；`fix_input` 先改剧本。

## 整批准入判定与档位确认

- 视频整批请求**全有或全无**：`admitted` 时整批入队，`blocked` 或 `confirmation_required` 时一个任务都不入队（参考生视频参考图超限 `video_reference_images_exceeded` 单独标 `blocked`，其余目标仍按全有或全无判定）。
- 参考生视频编排时长投影到与申请档位不同时返回 `reference_duration_confirmation_required`：逐档位告知用户涉及单元、编排时长、申请时长与费用，获确认后把 `confirmed_request_durations`（如 `{"E1U1": 8}`）带回原目标集合整批重发。用 `preview_video_generation` 预检后，调用 `submit_video_generation` 时原样带上预检返回的 `confirmed_request_durations`。
- 被连带挡下的单元带 `generation_batch_admission_withheld` 与 `blocked_unit_ids`——如实说明因果，修完被拒单元后整批重来，**不要拆批先跑通过的那一半**。
- 视频请求与旁白交付方式无关，不依赖 TTS 配置，参数中不传 `narration_delivery`。

## 生成前检查与结果汇报

- **分镜图生视频**：目标分镜已有可用分镜图（含尾帧时长合规）。
- **参考生视频**：正文非空、编排时长合法、单一发声归属、未标 `needs_replan`；正文 `@[名称]` 按首次出现顺序解析参考图（有资产图用资产图，无图回退原图），参考图数不得超过 `video.max_reference_images`。
- 按[生成结果契约](../video-workflow/references/generation-results.md)汇报逐 ID 结果（`succeeded` / `failed` / `blocked` / `skipped`）与四条独立状态轴；`stale` 成片仍可用，重做会再次产生费用。
