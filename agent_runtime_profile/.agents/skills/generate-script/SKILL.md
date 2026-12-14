---
name: generate-script
description: 从一句灵感起稿、管理本集原文与整本分集规划，以及按本集原文生成、续写、重做或局部修订正式脚本。当用户要从灵感构思故事或广告简报、导入或切分原文、生成或修改镜头脚本与视觉提示词时使用。
---

# 脚本创作与原文管理

先用 `mcp__arcreel__get_pending_items` 与 `mcp__arcreel__get_project_content` 核对当前创作类型、生成方式与待处理镜头。写稿无需配置视频模型；不同创作类型与生成方式的脚本结构、发声归属与提示词写法见[内容与生成方式参考](references/content-and-modes.md)。

## 一句灵感起稿

由作者先发送灵感消息并掌控每一步确认，确认前不得写入本集原文：

- **剧情与旁白（普通灵感）**：一次只问一个聚焦问题，帮作者收敛主角、冲突、节奏与结局；随后给出清晰的分段大纲请作者确认。大纲本身不作为原文保存。作者确认大纲后，将正文写成小说体，先调 `mcp__arcreel__get_episode_source` 读取目标集的 `revision`，再调 `mcp__arcreel__edit_source_text` 以 `source_kind="novel"` 写入本集原文，之后沿标准原文流程推进写稿。
- **广告灵感**：项目只有唯一第 1 集。逐个提问明确目标受众、核心卖点与行动号召，再给出广告方案请作者确认。确认后只把广告简报写入第 1 集的本集原文（先调 `mcp__arcreel__get_episode_source` 取得 `revision`，再调 `mcp__arcreel__edit_source_text` 保留 `source_kind="novel"`），不得扩写为多集小说；涉及商品时用 `mcp__arcreel__patch_project` 登记商品资产并提示作者上传商品原图。

## 原文导入、修改与分集规划

- **导入与修改原文**：整本导入用 `mcp__arcreel__upload_source`（`role="whole_source"`），单集导入用 `role="episode"`；按原稿形式选择 `source_kind`（小说 `novel` 或剧本 `screenplay`），与创作类型无关。修改已有分集原文前先调 `mcp__arcreel__get_episode_source` 取得本集 `revision`，再调 `mcp__arcreel__edit_source_text` 整段改写或局部替换；遇到写入冲突先保留拟稿，重读核对差异后再提交。
- **续切整本原文（剧情与旁白）**：调用 `mcp__arcreel__plan_episodes` 从当前切分进度继续往后切，将作者的分集要求传入 `instructions`，逐批核对标题、钩子与首尾内容，达到约定范围或 `source_exhausted` 为真时停止。已切出的分集各自独立，调整单集时只改该集原文。

## 按本集原文生成、续写或重做脚本

- **生成与断点续写**：调用 `mcp__arcreel__write_script`（传 `episode_id`），由服务端文本模型直接读取本集原文并增量写入镜头，避免将长原文灌入对话上下文。若本集原文中途变动，保留已写入镜头并请作者核对变动。
- **确认后重做整集**：作者明确要求替换现有脚本时，先调 `mcp__arcreel__get_episode_script` 核对当前内容与修订号，说明旧镜头及相关媒体将移入项目回收站；获确认后调用 `mcp__arcreel__redo_script` 提交 `episode_id` 与刚读到的 `base_revision`。

## 建空稿与局部返工

- 本集尚无正式脚本时，调用 `mcp__arcreel__manage_episode`（`action="start_blank_script"`）建立空白正式脚本。
- 局部改稿先调 `mcp__arcreel__get_episode_script` 取得当前脚本内容与 `revision`，再用一次 `mcp__arcreel__patch_episode_script` 传入 `base_revision` 与 `operations` 原子提交。保留作者未要求修改的台词、引用与手写视觉提示词。
- 镜号在本集内保持稳定，移动不改号、插入取下一个镜号。台词超长、引用缺失或原文摘录尚未关联仅作编辑期提示，按作者意图拆镜、调整时长或补全资产；版本冲突时重读最新脚本并重算操作，不盲目覆盖。
