---
name: generate-script
description: 按本集原文生成、续写或重做正式脚本，也可建空稿或局部修订正文、引用、时长与提示词。
user-invocable: false
---

# 编写正式脚本

用 `mcp__arcreel__get_project_content` 核对集 ID、创作类型与生成方式。写稿无需视频模型。广告的简报就是第 1 集原文。

## 按本集原文写稿

- 生成、补缺或中断后续写时，调用 `mcp__arcreel__write_script`，只传 `episode_id`。文本模型直接读取本集原文，无需把长文带入对话。
- 用户明确要替换整集时，先用 `mcp__arcreel__get_episode_script` 核对当前稿。说明首镜写成后旧镜头和媒体会移入回收站，确认后用 `mcp__arcreel__redo_script` 传入 `episode_id` 和刚读到的修订号 `base_revision`。拒绝覆盖时保留原稿。
- 两种操作都返回生成批次。按批次终态报告结果。若本集原文已变，保留已写部分，请用户核对变动。

## 建空稿或局部返工

按[内容与生成方式参考](../video-workflow/references/generation-modes.md) 选择条目结构。

- 本集尚无正式脚本时，用 `mcp__arcreel__manage_episode({"action": "start_blank_script", "episode_id": N})` 创建空稿。已有正式脚本时直接读取。
- 用 `mcp__arcreel__get_episode_script` 传入 `script` 纯文件名（如 `episode_1.json`），取得当前内容、条目 ID 与 `revision`。
- 调用 `mcp__arcreel__patch_episode_script`，传入同一 `script`、刚读取的 `base_revision` 与 `operations`。用 `insert` 增写，用 `update` 的点号路径局部修改。保留用户未要求更改的正文、引用与手写提示词。
- 操作失败时按 `problems` 定位并修正。版本冲突时重读正式稿，核对并发改动后重新组织操作。提交后按回执报告修改范围与需重新生成的条目。
