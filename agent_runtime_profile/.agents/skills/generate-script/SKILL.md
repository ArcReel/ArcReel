---
name: generate-script
description: 创建空白正式脚本、逐条编写及修订正文、引用、时长与提示词。适用于旁白、剧情与广告项目。
user-invocable: false
---

# 编写正式脚本

用 `mcp__arcreel__get_project_content` 核对集 ID、创作类型与生成模式。读取用户要求、原文或广告创作简报，按[内容与生成模式参考](../video-workflow/references/generation-modes.md) 选择条目结构。写作与建空稿无需视频模型。

- 本集尚无正式脚本时，用 `mcp__arcreel__manage_episode({"action": "start_blank_script", "episode_id": N})` 创建空稿。已有正式脚本时直接读取。
- 用 `mcp__arcreel__get_episode_script` 传入 `script` 纯文件名（如 `episode_1.json`），取得当前内容、条目 ID 与 `revision`。
- 调用 `mcp__arcreel__patch_episode_script`，传入同一 `script`、刚读取的 `base_revision` 与 `operations`。用 `insert` 增写，用 `update` 的点号路径局部修改。保留用户未要求更改的正文、引用与手写提示词。
- 操作失败时按 `problems` 定位并修正。版本冲突时重读正式稿，核对并发改动后重新组织操作。提交后按回执报告修改范围与需重新生成的条目。
