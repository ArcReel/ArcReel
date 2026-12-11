---
name: generate-narration-audio
description: 查询音频能力与可用音色、配置项目 TTS、生成或重合成旁白配音、回滚配音版本，以及按两步完成角色声音样例生成与采用。当用户要求配音、选音色、生成角色音色样例或恢复中断配音批次时使用。
---

# 旁白配音与角色声音样例

## 1. 查询音色与配置项目 TTS

改配音模型或音色前，先调 `mcp__arcreel__get_model_capabilities({"media_type": "audio"})` 查看当前可用 `provider_id`、`model`、`capabilities`、`voices` 及项目现行旁白 TTS 设置，避免盲填无效音色。

需要调整项目配音配置时，经 `mcp__arcreel__patch_project({"settings": {...}})` 修改：

- `narration_delivery`：`"use_tts"`（TTS 配音）或 `"post_production"`（后期配音）；切换保留原配音参数。
- `audio_backend`：传入 `"provider/model"` 建立项目覆盖（切换模型会采用首个建议音色并清空语速；无建议音色时同次传入非空 `narration_voice`）；单独传 `audio_backend: null` 恢复跟随全局。
- 已有覆盖可单独修改 `narration_voice` 或 `narration_speed`（`null` 表示默认语速）。设置变动仅影响后续合成，已合成音频需用户要求时再点名重合成。

## 2. 旁白配音工具调用

从剧本条目的旁白正文合成语音，写回 `generated_assets.narration_audio`（覆盖分镜图生视频 `novel_text` 与参考生视频无归属旁白；只依赖剧本，与视频生成互不阻断）。

| 操作 | 工具 |
| --- | --- |
| 全集补齐缺失配音（默认，复用已有） | `mcp__arcreel__generate_narration_audio({"script": "episode_1.json"})` |
| 点名重合成指定条目（改音色/语速/文案后） | `mcp__arcreel__generate_narration_audio({"script": "episode_1.json", "segment_ids": ["E1S01", "E1S05"]})` |
| 查看与回滚旁白配音历史版本 | `mcp__arcreel__list_resource_versions`、`mcp__arcreel__restore_resource_version`（`resource_type: "narration_audio"`） |

- `segment_ids` 使用当前剧本条目 ID（参考生视频传 `unit_id`）；省略只补缺，`stale` 配音会复用，重合成必须显式传 `segment_ids`。
- TTS 项目在首轮自动剪辑前补齐缺失配音（选择 TTS 即已授权，无需另行确认）；`stale` 配音仅在用户要求时重合成；新配音完成后请用户在 Web 端试听确认（音频播放属 Web 感官能力）。
- 收到 `generation_batch` 按 `poll_after_seconds` 调 `mcp__arcreel__get_generation_batch` 至 `done: true`；中断后先查原批次与 `mcp__arcreel__list_active_tasks`，原任务结束后再补缺。

## 3. 两步角色声音样例（严格独立确认）

为角色生成原生参考音频样例必须走两步，严禁自动采用：

1. **第 1 步（生成候选，付费）**：调用 `mcp__arcreel__generate_character_voice_sample` 提交候选试听任务，返回 `task_id`（`confirmed=false`），不会写入角色 `reference_audio` 或修改 `project.json`。
2. **用户试听认可后第 2 步（正式采用）**：待用户在 Web 端试听候选并明确确认采用后，调用 `mcp__arcreel__confirm_character_voice_sample({"character_name": ..., "task_id": ...})` 将该已成功候选正式落盘为角色参考音频。

需要视频生成使用角色参考音频时，经 `mcp__arcreel__patch_project({"settings": {"character_voice_binding": "reference_audio"}})` 开启。

## 4. 错误处理

- 单条目失败不影响同批其余条目，按每项 `problem.code` 与 `problem.action` 决定重试或修正（见[生成结果契约](../video-workflow/references/generation-results.md)）。
- 遇到 `narration_delivery_post_production` 时，告知用户当前为后期配音且不影响视频生成；若用户确认启用应用内 TTS，先经 `patch_project({"settings": {"narration_delivery": "use_tts"}})` 切换后再生成。
- 遇到 `narration_tts_*` 配置问题时，先用 `get_model_capabilities({"media_type": "audio"})` 查有效模型与音色，经用户确认后用 `patch_project` 补齐再重试（继续做视频不依赖 TTS）。
